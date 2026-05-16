"""mmap I/O helpers, xxhash computation, safe filename, file pre-allocation."""

import mmap
import os
import re
import sys
import threading
from pathlib import Path
from typing import Iterator, Optional

import xxhash

from config import DOWNLOAD_DIR, STREAM_READ_SIZE
from utils.logger import get_logger

log = get_logger(__name__)


# ── Hashing ───────────────────────────────────────────────────────────────────

def xxhash_chunk(data: bytes) -> str:
    """Return hex xxh64 digest of a chunk."""
    return xxhash.xxh64(data).hexdigest()


def xxhash_file(path: str | os.PathLike) -> str:
    """Stream-hash a complete file without loading it into RAM."""
    h = xxhash.xxh64()
    with open(path, "rb") as f:
        while True:
            block = f.read(STREAM_READ_SIZE)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def xxhash_file_threaded(path: str | os.PathLike,
                          result_holder: list[str]) -> threading.Thread:
    """Start background thread to hash a file; stores result in result_holder[0]."""
    def _run() -> None:
        try:
            result_holder.append(xxhash_file(path))
        except Exception as exc:
            log.error("Background hash failed for %s: %s", path, exc)
            result_holder.append("")

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


# ── mmap reader (sender) ──────────────────────────────────────────────────────

class MmapFileReader:
    """
    Read-only mmap wrapper around a file.
    Use as context manager; call read_chunk(offset, size) to get bytes.
    """

    def __init__(self, path: str | os.PathLike) -> None:
        self._path = str(path)
        self._file = open(self._path, "rb")  # noqa: WPS515
        self._size = os.path.getsize(self._path)
        if self._size > 0:
            self._mm: Optional[mmap.mmap] = mmap.mmap(
                self._file.fileno(), 0, access=mmap.ACCESS_READ
            )
        else:
            self._mm = None

    def read_chunk(self, offset: int, size: int) -> bytes:
        if self._mm is None:
            return b""
        end = min(offset + size, self._size)
        return bytes(self._mm[offset:end])

    def iter_chunks(self, chunk_size: int) -> Iterator[tuple[int, bytes]]:
        """Yield (offset, data) for every chunk of the file."""
        offset = 0
        while offset < self._size:
            data = self.read_chunk(offset, chunk_size)
            yield offset, data
            offset += len(data)

    @property
    def size(self) -> int:
        return self._size

    def close(self) -> None:
        if self._mm:
            self._mm.close()
        self._file.close()

    def __enter__(self) -> "MmapFileReader":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# ── File pre-allocation (receiver) ────────────────────────────────────────────

def preallocate_file(path: str | os.PathLike, size: int) -> None:
    """
    Pre-allocate `size` bytes for a file so chunks can be written at any offset.
    Uses platform-appropriate method to avoid fragmentation.
    """
    path = str(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    if sys.platform == "linux":
        try:
            import ctypes
            libc = ctypes.CDLL("libc.so.6", use_errno=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
            try:
                ret = libc.posix_fallocate(fd, 0, size)
                if ret == 0:
                    log.debug("posix_fallocate: %s (%d bytes)", path, size)
                    return
                log.debug("posix_fallocate returned %d, falling back", ret)
            finally:
                os.close(fd)
        except Exception as exc:
            log.debug("posix_fallocate unavailable: %s", exc)

    # Fallback: seek + write a null byte to extend the file
    with open(path, "wb") as f:
        if size > 0:
            f.seek(size - 1)
            f.write(b"\x00")
    log.debug("Preallocated via seek: %s (%d bytes)", path, size)


# ── mmap writer (receiver) ────────────────────────────────────────────────────

class MmapFileWriter:
    """
    Write-access mmap over a pre-allocated file.
    Thread-safe per-chunk writes at arbitrary byte offsets.
    """

    def __init__(self, path: str | os.PathLike, size: int) -> None:
        self._path = str(path)
        self._size = size
        self._file = open(self._path, "r+b")
        if size > 0:
            self._mm: Optional[mmap.mmap] = mmap.mmap(
                self._file.fileno(), 0, access=mmap.ACCESS_WRITE
            )
        else:
            self._mm = None
        self._lock = threading.Lock()

    def write_chunk(self, offset: int, data: bytes) -> None:
        if self._mm is None:
            return
        with self._lock:
            self._mm[offset: offset + len(data)] = data

    def flush(self) -> None:
        if self._mm:
            self._mm.flush()

    def close(self) -> None:
        if self._mm:
            self._mm.flush()
            self._mm.close()
        self._file.close()

    def __enter__(self) -> "MmapFileWriter":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# ── Safe filename handling ─────────────────────────────────────────────────────

_UNSAFE_PATTERN = re.compile(r"[^\w\-. ]", re.UNICODE)


def sanitize_filename(name: str) -> str:
    """
    Strip any directory component from the filename, leaving only the bare name.
    Raises ValueError if the result would be empty (e.g. input was only slashes).
    Path traversal (../../etc/passwd) is neutralised by os.path.basename,
    which reduces it to just the final component ('passwd').
    The download directory guarantee is enforced separately in unique_dest_path.
    """
    base = os.path.basename(name)
    # Remove leftover '..' segments that basename didn't catch on Windows
    base = base.replace("..", "")
    base = base.lstrip(". ")
    if not base:
        raise ValueError(f"Unsafe or empty filename: {name!r}")
    return base


def unique_dest_path(filename: str, dest_dir: str = DOWNLOAD_DIR) -> Path:
    """
    Return a Path strictly inside dest_dir that doesn't already exist.
    Appends _(1), _(2), … before the extension if the name is taken.
    Raises ValueError if the resolved path would escape dest_dir.
    """
    os.makedirs(dest_dir, exist_ok=True)
    abs_dest = Path(dest_dir).resolve()
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    candidate = abs_dest / filename
    counter = 1
    while candidate.exists():
        candidate = abs_dest / f"{stem}_({counter}){suffix}"
        counter += 1
    # Hard safety check: resolved path must be inside dest_dir
    try:
        candidate.resolve().relative_to(abs_dest)
    except ValueError:
        raise ValueError(
            f"Filename {filename!r} would resolve outside download directory"
        )
    return candidate


def safe_temp_path(transfer_id: str, temp_dir: str) -> Path:
    """Return a temporary file path inside temp_dir for a given transfer."""
    os.makedirs(temp_dir, exist_ok=True)
    return Path(temp_dir) / f"{transfer_id}.tmp"
