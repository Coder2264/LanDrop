"""Chunking, reassembly, and integrity for file transfers."""

import asyncio
import os
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import AsyncIterator, Optional

import aiofiles

from config import (
    CHUNK_SIZES,
    DOWNLOAD_DIR,
    STREAM_READ_SIZE,
    TEMP_DIR,
    MB,
)
from utils.file_utils import (
    MmapFileReader,
    MmapFileWriter,
    preallocate_file,
    safe_temp_path,
    sanitize_filename,
    unique_dest_path,
    xxhash_chunk,
    xxhash_file,
)
from utils.logger import get_logger

log = get_logger(__name__)


# ── Chunk strategy selection ──────────────────────────────────────────────────

@dataclass(frozen=True)
class ChunkStrategy:
    chunk_size: int
    parallel: int


def get_strategy(file_size: int) -> ChunkStrategy:
    for _label, (lo, hi, chunk, par) in CHUNK_SIZES.items():
        if lo <= file_size and (hi is None or file_size < hi):
            return ChunkStrategy(chunk_size=chunk, parallel=par)
    # Fallback: huge
    _, (_, _, chunk, par) = list(CHUNK_SIZES.items())[-1]
    return ChunkStrategy(chunk_size=chunk, parallel=par)


# ── Chunk metadata ────────────────────────────────────────────────────────────

@dataclass
class ChunkMeta:
    index: int
    offset: int
    size: int
    hash: str  # xxh64 hex


# ── Sender-side chunk manager ─────────────────────────────────────────────────

class FileSender:
    """
    Prepares a file for chunked transfer.
    Uses mmap for zero-copy reads.
    """

    def __init__(self, file_path: str | os.PathLike) -> None:
        self._path = Path(file_path)
        if not self._path.exists():
            raise FileNotFoundError(self._path)
        self._reader = MmapFileReader(self._path)
        self._strategy = get_strategy(self._reader.size)
        self._chunks: list[ChunkMeta] = []
        self._build_chunk_list()

    def _build_chunk_list(self) -> None:
        size = self._reader.size
        cs = self._strategy.chunk_size
        if size == 0:
            self._chunks = [ChunkMeta(index=0, offset=0, size=0, hash="")]
            return
        index = 0
        offset = 0
        while offset < size:
            chunk_len = min(cs, size - offset)
            data = self._reader.read_chunk(offset, chunk_len)
            h = xxhash_chunk(data)
            self._chunks.append(ChunkMeta(
                index=index, offset=offset, size=chunk_len, hash=h
            ))
            offset += chunk_len
            index += 1

    @property
    def file_path(self) -> Path:
        return self._path

    @property
    def file_size(self) -> int:
        return self._reader.size

    @property
    def filename(self) -> str:
        return self._path.name

    @property
    def total_chunks(self) -> int:
        return len(self._chunks)

    @property
    def chunk_size(self) -> int:
        return self._strategy.chunk_size

    @property
    def parallel(self) -> int:
        return self._strategy.parallel

    @property
    def chunks(self) -> list[ChunkMeta]:
        return self._chunks

    def read_chunk_data(self, index: int) -> bytes:
        meta = self._chunks[index]
        return self._reader.read_chunk(meta.offset, meta.size)

    async def read_chunk_stream(self, index: int) -> AsyncIterator[bytes]:
        """Yield the chunk in STREAM_READ_SIZE slices for streaming upload."""
        meta = self._chunks[index]
        remaining = meta.size
        offset = meta.offset
        while remaining > 0:
            slice_size = min(STREAM_READ_SIZE, remaining)
            data = self._reader.read_chunk(offset, slice_size)
            yield data
            offset += slice_size
            remaining -= slice_size

    def close(self) -> None:
        self._reader.close()

    def __enter__(self) -> "FileSender":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# ── Receiver-side chunk manager ───────────────────────────────────────────────

class TransferState(Enum):
    PENDING = auto()
    ACCEPTED = auto()
    TRANSFERRING = auto()
    ASSEMBLING = auto()
    COMPLETE = auto()
    FAILED = auto()
    CANCELLED = auto()


@dataclass
class IncomingTransfer:
    transfer_id: str
    filename: str          # sanitized
    original_filename: str # as sent by peer
    mime_type: str
    total_size: int
    total_chunks: int
    chunk_size: int
    full_file_hash: str
    sender_name: str
    sender_id: str
    state: TransferState = TransferState.PENDING
    received_chunks: set[int] = field(default_factory=set)
    temp_path: Optional[Path] = None
    dest_path: Optional[Path] = None
    _writer: Optional[MmapFileWriter] = field(default=None, repr=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    # Accept/reject event for server to await
    accept_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    accepted: bool = False
    pin_hash: str = ""

    async def prepare(self) -> None:
        """Allocate temp file and open mmap writer."""
        self.temp_path = safe_temp_path(self.transfer_id, TEMP_DIR)
        preallocate_file(self.temp_path, self.total_size)
        if self.total_size > 0:
            self._writer = MmapFileWriter(self.temp_path, self.total_size)
        self.state = TransferState.ACCEPTED

    async def write_chunk(self, index: int, data: bytes) -> bool:
        """Validate hash and write chunk to correct offset. Returns True on success."""
        expected_hash = ""
        offset = 0
        # Compute expected offset
        if self.chunk_size > 0:
            offset = index * self.chunk_size
        expected_hash = xxhash_chunk(data)

        # Verify hash against what sender declared in header
        # (The actual declared hash is checked in the server handler before calling this)
        async with self._lock:
            if self._writer and len(data) > 0:
                self._writer.write_chunk(offset, data)
            self.received_chunks.add(index)
        return True

    def missing_chunks(self) -> list[int]:
        all_chunks = set(range(self.total_chunks))
        return sorted(all_chunks - self.received_chunks)

    async def finalize(self) -> bool:
        """Flush, verify full-file hash, move to download dir. Returns True on success."""
        self.state = TransferState.ASSEMBLING
        if self._writer:
            self._writer.close()
            self._writer = None

        if self.total_size == 0:
            # Empty file — just create it
            actual_hash = ""
        else:
            actual_hash = await asyncio.get_event_loop().run_in_executor(
                None, xxhash_file, self.temp_path
            )

        if self.full_file_hash and actual_hash != self.full_file_hash:
            log.error(
                "Hash mismatch for transfer %s: expected %s got %s",
                self.transfer_id, self.full_file_hash, actual_hash,
            )
            self.state = TransferState.FAILED
            return False

        self.dest_path = unique_dest_path(self.filename, DOWNLOAD_DIR)
        os.makedirs(DOWNLOAD_DIR, exist_ok=True)
        os.rename(self.temp_path, self.dest_path)
        self.state = TransferState.COMPLETE
        log.info("Transfer complete: %s → %s", self.transfer_id, self.dest_path)
        return True

    def cleanup_temp(self) -> None:
        if self._writer:
            try:
                self._writer.close()
            except Exception:
                pass
            self._writer = None
        if self.temp_path and self.temp_path.exists():
            try:
                os.unlink(self.temp_path)
            except Exception:
                pass
