"""aiohttp HTTP client — sender side of a file transfer."""

import asyncio
import mimetypes
import os
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import AsyncIterator, Callable, Optional

import aiohttp

from config import (
    MAX_RETRY_PER_CHUNK,
    RETRY_BASE_DELAY,
    SOCKET_RECV_BUFFER,
    SOCKET_SEND_BUFFER,
    STREAM_READ_SIZE,
    TCP_CONNECTOR_KEEPALIVE,
    TRANSFER_ACCEPT_TIMEOUT,
    TRANSFER_POLL_INTERVAL,
)
from core.chunk_manager import FileSender, get_strategy, TransferState
from utils.logger import get_logger

log = get_logger(__name__)


class SendState(Enum):
    WAITING_ACCEPT = auto()
    TRANSFERRING = auto()
    VERIFYING = auto()
    DONE = auto()
    FAILED = auto()
    CANCELLED = auto()


@dataclass
class ProgressEvent:
    transfer_id: str
    chunks_done: int
    total_chunks: int
    bytes_sent: int
    speed_mbps: float
    eta_seconds: float
    state: str


@dataclass
class OutgoingTransfer:
    transfer_id: str
    file_path: Path
    peer_host: str
    peer_port: int
    sender_name: str
    sender_id: str
    state: SendState = SendState.WAITING_ACCEPT
    chunks_done: int = 0
    bytes_sent: int = 0
    error: str = ""
    dest_path: Optional[str] = None  # set by server on success

    # Internal speed tracking
    _speed_samples: deque = field(default_factory=lambda: deque(maxlen=50))
    _last_tick: float = field(default_factory=time.time)

    def record_bytes(self, n: int) -> None:
        now = time.time()
        self._speed_samples.append((now, n))
        self.bytes_sent += n

    def speed_mbps(self, window: float = 5.0) -> float:
        now = time.time()
        recent = [(t, b) for t, b in self._speed_samples if now - t <= window]
        if len(recent) < 2:
            return 0.0
        total_bytes = sum(b for _, b in recent)
        elapsed = recent[-1][0] - recent[0][0]
        if elapsed <= 0:
            return 0.0
        return (total_bytes / elapsed) / (1024 * 1024)

    def eta_seconds(self, total_size: int) -> float:
        speed_bps = self.speed_mbps() * 1024 * 1024
        remaining = total_size - self.bytes_sent
        if speed_bps <= 0 or remaining <= 0:
            return 0.0
        return remaining / speed_bps


class TransferClient:
    """Sends files to a remote peer using chunked HTTP PUT."""

    def __init__(self, sender_name: str, sender_id: str) -> None:
        self._sender_name = sender_name
        self._sender_id = sender_id
        self._transfers: dict[str, OutgoingTransfer] = {}
        self._on_progress: list[Callable[[ProgressEvent], None]] = []
        self._on_complete: list[Callable[[OutgoingTransfer], None]] = []
        self._on_error: list[Callable[[OutgoingTransfer], None]] = []

    # ── Event hooks ───────────────────────────────────────────────────────────

    def on_progress(self, cb: Callable[[ProgressEvent], None]) -> None:
        self._on_progress.append(cb)

    def on_complete(self, cb: Callable[[OutgoingTransfer], None]) -> None:
        self._on_complete.append(cb)

    def on_error(self, cb: Callable[[OutgoingTransfer], None]) -> None:
        self._on_error.append(cb)

    # ── Public API ────────────────────────────────────────────────────────────

    async def send_file(self, file_path: str | os.PathLike,
                        peer_host: str, peer_port: int,
                        pin_hash: str = "") -> str:
        """
        Initiate a file send. Returns transfer_id immediately;
        the actual transfer runs as a background asyncio task.
        """
        tid = str(uuid.uuid4())
        transfer = OutgoingTransfer(
            transfer_id=tid,
            file_path=Path(file_path),
            peer_host=peer_host,
            peer_port=peer_port,
            sender_name=self._sender_name,
            sender_id=self._sender_id,
        )
        self._transfers[tid] = transfer
        asyncio.create_task(self._run_transfer(transfer, pin_hash))
        return tid

    def cancel(self, tid: str) -> None:
        t = self._transfers.get(tid)
        if t:
            t.state = SendState.CANCELLED

    def get_transfer(self, tid: str) -> Optional[OutgoingTransfer]:
        return self._transfers.get(tid)

    # ── Transfer orchestration ────────────────────────────────────────────────

    async def _run_transfer(self, transfer: OutgoingTransfer,
                             pin_hash: str) -> None:
        try:
            await self._do_transfer(transfer, pin_hash)
        except asyncio.CancelledError:
            transfer.state = SendState.CANCELLED
        except Exception as exc:
            log.error("Transfer %s failed: %s", transfer.transfer_id, exc)
            transfer.state = SendState.FAILED
            transfer.error = str(exc)
            for cb in self._on_error:
                try:
                    cb(transfer)
                except Exception:
                    pass

    async def _do_transfer(self, transfer: OutgoingTransfer,
                            pin_hash: str) -> None:
        tid = transfer.transfer_id
        base_url = f"http://{transfer.peer_host}:{transfer.peer_port}"

        with FileSender(transfer.file_path) as sender:
            strategy = get_strategy(sender.file_size)

            # ── Step 1: Init ─────────────────────────────────────────────────
            mime_type, _ = mimetypes.guess_type(str(transfer.file_path))
            mime_type = mime_type or "application/octet-stream"

            # Compute full-file hash in executor (non-blocking)
            from utils.file_utils import xxhash_file
            full_hash = await asyncio.get_event_loop().run_in_executor(
                None, xxhash_file, transfer.file_path
            )

            connector = aiohttp.TCPConnector(
                limit=strategy.parallel,
                keepalive_timeout=TCP_CONNECTOR_KEEPALIVE,
                enable_cleanup_closed=True,
            )
            async with aiohttp.ClientSession(connector=connector) as session:
                init_payload = {
                    "transfer_id": tid,
                    "filename": sender.filename,
                    "extension": Path(sender.filename).suffix,
                    "mime_type": mime_type,
                    "total_size": sender.file_size,
                    "total_chunks": sender.total_chunks,
                    "chunk_size": sender.chunk_size,
                    "full_file_xxhash": full_hash,
                    "sender_name": transfer.sender_name,
                    "sender_id": transfer.sender_id,
                }
                async with session.post(f"{base_url}/transfer/init",
                                        json=init_payload) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"Init failed: {resp.status}")
                    resp_data = await resp.json()
                    if resp_data.get("status") != "pending":
                        raise RuntimeError(f"Unexpected init response: {resp_data}")

                log.info("Transfer %s init OK, waiting for accept …", tid)
                transfer.state = SendState.WAITING_ACCEPT

                # ── Step 2: Wait for accept ──────────────────────────────────
                accepted = await self._poll_for_accept(session, base_url, tid)
                if not accepted:
                    transfer.state = SendState.FAILED
                    transfer.error = "Rejected or timed out"
                    for cb in self._on_error:
                        cb(transfer)
                    return

                if transfer.state == SendState.CANCELLED:
                    return

                transfer.state = SendState.TRANSFERRING
                log.info("Transfer %s accepted, starting chunk upload", tid)

                # ── Step 3: Check for already-received chunks (resume) ────────
                already_received = await self._get_received_chunks(
                    session, base_url, tid
                )

                # ── Step 4: Send chunks in parallel (sliding window) ─────────
                failed_chunks = await self._send_chunks(
                    session, base_url, tid, sender, already_received, transfer
                )

                # ── Step 5: Retry failed chunks ──────────────────────────────
                retry_round = 0
                while failed_chunks and retry_round < MAX_RETRY_PER_CHUNK:
                    retry_round += 1
                    delay = RETRY_BASE_DELAY * (2 ** (retry_round - 1))
                    log.warning("Transfer %s: retrying %d chunks (round %d)",
                                tid, len(failed_chunks), retry_round)
                    await asyncio.sleep(delay)
                    failed_chunks = await self._send_chunks(
                        session, base_url, tid, sender, set(), transfer,
                        only_indices=failed_chunks
                    )

                if failed_chunks:
                    raise RuntimeError(
                        f"Chunks still failing after {MAX_RETRY_PER_CHUNK} retries: "
                        f"{failed_chunks}"
                    )

                # ── Step 6: Complete ─────────────────────────────────────────
                transfer.state = SendState.VERIFYING
                async with session.post(
                    f"{base_url}/transfer/{tid}/complete",
                    json={"full_file_xxhash": full_hash},
                ) as resp:
                    data = await resp.json()
                    if data.get("status") != "success":
                        raise RuntimeError(f"Complete failed: {data}")
                    transfer.dest_path = data.get("path", "")

                transfer.state = SendState.DONE
                log.info("Transfer %s complete", tid)
                for cb in self._on_complete:
                    try:
                        cb(transfer)
                    except Exception:
                        pass

    # ── Helpers ───────────────────────────────────────────────────────────────

    async def _poll_for_accept(self, session: aiohttp.ClientSession,
                                base_url: str, tid: str) -> bool:
        deadline = time.time() + TRANSFER_ACCEPT_TIMEOUT
        while time.time() < deadline:
            try:
                async with session.get(
                    f"{base_url}/transfer/{tid}/status"
                ) as resp:
                    if resp.status == 404:
                        return False
                    data = await resp.json()
                    state = data.get("state", "")
                    if state in ("ACCEPTED", "TRANSFERRING"):
                        return True
                    if state in ("FAILED", "CANCELLED"):
                        return False
            except Exception as exc:
                log.debug("Poll error: %s", exc)
            await asyncio.sleep(TRANSFER_POLL_INTERVAL)
        return False

    async def _get_received_chunks(self, session: aiohttp.ClientSession,
                                    base_url: str, tid: str) -> set[int]:
        try:
            async with session.get(f"{base_url}/transfer/{tid}/status") as resp:
                data = await resp.json()
                return set(data.get("received_chunks", []))
        except Exception:
            return set()

    async def _send_chunks(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        tid: str,
        sender: FileSender,
        skip: set[int],
        transfer: OutgoingTransfer,
        only_indices: Optional[list[int]] = None,
    ) -> list[int]:
        """
        Send chunks using a sliding-window semaphore.
        Returns list of chunk indices that failed after their attempt.
        """
        strategy = get_strategy(sender.file_size)
        sem = asyncio.Semaphore(strategy.parallel)
        failed: list[int] = []
        lock = asyncio.Lock()

        indices = only_indices if only_indices is not None else list(
            range(sender.total_chunks)
        )
        indices = [i for i in indices if i not in skip]

        async def send_one(index: int) -> None:
            async with sem:
                if transfer.state == SendState.CANCELLED:
                    return
                ok = await self._send_single_chunk(
                    session, base_url, tid, sender, index, transfer
                )
                if not ok:
                    async with lock:
                        failed.append(index)

        await asyncio.gather(*[send_one(i) for i in indices])
        return failed

    async def _send_single_chunk(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        tid: str,
        sender: FileSender,
        index: int,
        transfer: OutgoingTransfer,
    ) -> bool:
        meta = sender.chunks[index]
        data = sender.read_chunk_data(index)

        from utils.file_utils import xxhash_chunk
        chunk_hash = xxhash_chunk(data)

        headers = {
            "X-Chunk-Hash": chunk_hash,
            "X-Chunk-Size": str(meta.size),
            "Content-Type": "application/octet-stream",
        }

        async def data_gen() -> AsyncIterator[bytes]:
            pos = 0
            while pos < len(data):
                end = min(pos + STREAM_READ_SIZE, len(data))
                yield data[pos:end]
                pos = end

        try:
            async with session.put(
                f"{base_url}/transfer/{tid}/chunk/{index}",
                data=data_gen(),
                headers=headers,
            ) as resp:
                resp_data = await resp.json()
                if resp.status == 200 and resp_data.get("status") == "ok":
                    transfer.chunks_done += 1
                    transfer.record_bytes(meta.size)
                    self._emit_progress(transfer, sender.total_chunks,
                                        sender.file_size)
                    return True
                log.warning("Chunk %d rejected: %s", index, resp_data)
                return False
        except Exception as exc:
            log.warning("Chunk %d send error: %s", index, exc)
            return False

    def _emit_progress(self, transfer: OutgoingTransfer,
                        total_chunks: int, total_size: int) -> None:
        evt = ProgressEvent(
            transfer_id=transfer.transfer_id,
            chunks_done=transfer.chunks_done,
            total_chunks=total_chunks,
            bytes_sent=transfer.bytes_sent,
            speed_mbps=transfer.speed_mbps(),
            eta_seconds=transfer.eta_seconds(total_size),
            state=transfer.state.name,
        )
        for cb in self._on_progress:
            try:
                cb(evt)
            except Exception:
                pass
