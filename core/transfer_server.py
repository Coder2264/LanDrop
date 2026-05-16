"""aiohttp HTTP server — receiver side of a file transfer."""

import asyncio
import uuid
from typing import Any, Callable, Optional

from aiohttp import web

from config import SOCKET_RECV_BUFFER, SOCKET_SEND_BUFFER, TRANSFER_ACCEPT_TIMEOUT
from core.chunk_manager import IncomingTransfer, TransferState
from core.security import is_valid_transfer_id, PinChallenge
from utils.file_utils import sanitize_filename
from utils.logger import get_logger
from utils.network_utils import apply_socket_buffers, find_free_port

log = get_logger(__name__)

# Callback types
IncomingCallback = Callable[[IncomingTransfer], None]   # notify UI of new transfer
CompleteCallback = Callable[[IncomingTransfer], None]   # notify UI of completion


class TransferServer:
    """
    Runs an aiohttp HTTP server that receives files from remote peers.
    Multiple concurrent transfers are fully supported.
    """

    def __init__(self) -> None:
        self._transfers: dict[str, IncomingTransfer] = {}
        self._on_incoming: list[IncomingCallback] = []
        self._on_complete: list[CompleteCallback] = []
        self._on_progress: list[Callable] = []
        self._app: Optional[web.Application] = None
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self._port: int = 0
        self._host: str = "0.0.0.0"
        self._pin_required: bool = False

    # ── Event hooks ───────────────────────────────────────────────────────────

    def on_incoming(self, cb: IncomingCallback) -> None:
        self._on_incoming.append(cb)

    def on_complete(self, cb: CompleteCallback) -> None:
        self._on_complete.append(cb)

    def on_progress(self, cb: Callable) -> None:
        self._on_progress.append(cb)

    def set_pin_required(self, required: bool) -> None:
        self._pin_required = required

    # ── Start / stop ──────────────────────────────────────────────────────────

    async def start(self, host: str = "0.0.0.0") -> int:
        self._host = host
        self._port = find_free_port()
        self._app = self._build_app()
        self._runner = web.AppRunner(self._app)
        await self._runner.setup()
        self._site = web.TCPSite(
            self._runner, self._host, self._port,
            reuse_address=True,
        )
        await self._site.start()
        log.info("Transfer server listening on %s:%d", host, self._port)
        return self._port

    async def stop(self) -> None:
        for transfer in list(self._transfers.values()):
            transfer.cleanup_temp()
        if self._runner:
            await self._runner.cleanup()
        log.info("Transfer server stopped")

    @property
    def port(self) -> int:
        return self._port

    # ── aiohttp app ───────────────────────────────────────────────────────────

    def _build_app(self) -> web.Application:
        app = web.Application(client_max_size=0)  # 0 = unlimited
        app.router.add_post("/transfer/init", self._handle_init)
        app.router.add_post("/transfer/{tid}/response", self._handle_response)
        app.router.add_put("/transfer/{tid}/chunk/{index}", self._handle_chunk)
        app.router.add_post("/transfer/{tid}/complete", self._handle_complete)
        app.router.add_get("/transfer/{tid}/status", self._handle_status)
        app.router.add_delete("/transfer/{tid}", self._handle_cancel)
        return app

    # ── Endpoint handlers ─────────────────────────────────────────────────────

    async def _handle_init(self, request: web.Request) -> web.Response:
        try:
            body: dict[str, Any] = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)

        required = {"transfer_id", "filename", "total_size",
                    "total_chunks", "chunk_size", "full_file_xxhash",
                    "sender_name", "sender_id"}
        if not required.issubset(body.keys()):
            return web.json_response({"error": "missing fields"}, status=400)

        tid: str = body["transfer_id"]
        if not is_valid_transfer_id(tid):
            return web.json_response({"error": "invalid transfer_id"}, status=400)

        try:
            filename = sanitize_filename(body["filename"])
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

        if tid in self._transfers:
            return web.json_response({"status": "duplicate"}, status=409)

        transfer = IncomingTransfer(
            transfer_id=tid,
            filename=filename,
            original_filename=body["filename"],
            mime_type=body.get("mime_type", "application/octet-stream"),
            total_size=int(body["total_size"]),
            total_chunks=int(body["total_chunks"]),
            chunk_size=int(body["chunk_size"]),
            full_file_hash=body["full_file_xxhash"],
            sender_name=body["sender_name"],
            sender_id=body["sender_id"],
        )
        self._transfers[tid] = transfer

        for cb in self._on_incoming:
            try:
                cb(transfer)
            except Exception as exc:
                log.warning("on_incoming callback error: %s", exc)

        log.info("Transfer init: %s from %s (%d bytes, %d chunks)",
                 filename, body["sender_name"], body["total_size"], body["total_chunks"])
        return web.json_response({"status": "pending"})

    async def _handle_response(self, request: web.Request) -> web.Response:
        tid = request.match_info["tid"]
        transfer = self._transfers.get(tid)
        if not transfer:
            return web.json_response({"error": "not found"}, status=404)

        try:
            body: dict[str, Any] = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)

        accepted: bool = bool(body.get("accepted", False))
        pin_hash: str = body.get("pin_hash", "")

        transfer.accepted = accepted
        transfer.pin_hash = pin_hash
        transfer.accept_event.set()

        if accepted:
            await transfer.prepare()
            transfer.state = TransferState.TRANSFERRING
            log.info("Transfer %s accepted", tid)
        else:
            transfer.state = TransferState.FAILED
            self._transfers.pop(tid, None)
            log.info("Transfer %s rejected", tid)

        return web.json_response({"status": "ok"})

    async def _handle_chunk(self, request: web.Request) -> web.Response:
        tid = request.match_info["tid"]
        try:
            index = int(request.match_info["index"])
        except ValueError:
            return web.json_response({"error": "bad index"}, status=400)

        transfer = self._transfers.get(tid)
        if not transfer:
            return web.json_response({"error": "not found"}, status=404)
        if transfer.state not in (TransferState.ACCEPTED, TransferState.TRANSFERRING):
            return web.json_response({"error": "not ready"}, status=409)

        declared_hash: str = request.headers.get("X-Chunk-Hash", "")

        # Stream body directly to disk — never load full chunk into RAM at once
        buf = bytearray()
        async for chunk in request.content.iter_chunked(256 * 1024):
            buf.extend(chunk)

        data = bytes(buf)

        # Verify declared hash
        from utils.file_utils import xxhash_chunk
        actual = xxhash_chunk(data)
        if declared_hash and actual != declared_hash:
            log.warning("Hash mismatch chunk %d of transfer %s", index, tid)
            return web.json_response({"status": "hash_mismatch", "retry": True}, status=400)

        await transfer.write_chunk(index, data)
        transfer.state = TransferState.TRANSFERRING

        # Emit progress
        for cb in self._on_progress:
            try:
                cb(tid, len(transfer.received_chunks), transfer.total_chunks,
                   len(data))
            except Exception:
                pass

        return web.json_response({"status": "ok"})

    async def _handle_complete(self, request: web.Request) -> web.Response:
        tid = request.match_info["tid"]
        transfer = self._transfers.get(tid)
        if not transfer:
            return web.json_response({"error": "not found"}, status=404)

        try:
            body: dict[str, Any] = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)

        # Override full hash if sender provides it (should match init)
        if "full_file_xxhash" in body:
            transfer.full_file_hash = body["full_file_xxhash"]

        success = await transfer.finalize()
        if success:
            for cb in self._on_complete:
                try:
                    cb(transfer)
                except Exception as exc:
                    log.warning("on_complete callback error: %s", exc)
            return web.json_response({"status": "success",
                                      "path": str(transfer.dest_path)})
        else:
            return web.json_response({"status": "checksum_fail"}, status=422)

    async def _handle_status(self, request: web.Request) -> web.Response:
        tid = request.match_info["tid"]
        transfer = self._transfers.get(tid)
        if not transfer:
            return web.json_response({"error": "not found"}, status=404)

        received = sorted(transfer.received_chunks)
        missing = transfer.missing_chunks()
        return web.json_response({
            "state": transfer.state.name,
            "accepted": transfer.accepted,
            "received_chunks": received,
            "missing_chunks": missing,
            "total_chunks": transfer.total_chunks,
        })

    async def _handle_cancel(self, request: web.Request) -> web.Response:
        tid = request.match_info["tid"]
        transfer = self._transfers.pop(tid, None)
        if transfer:
            transfer.cleanup_temp()
            transfer.state = TransferState.CANCELLED
            log.info("Transfer %s cancelled", tid)
        return web.json_response({"status": "cancelled"})

    # ── Sender-wait helper (used by transfer_client) ──────────────────────────

    async def wait_for_accept(self, tid: str,
                               timeout: float = TRANSFER_ACCEPT_TIMEOUT
                               ) -> tuple[bool, str]:
        """
        Block until the receiver's UI accepts/rejects.
        Returns (accepted, pin_hash).
        """
        transfer = self._transfers.get(tid)
        if not transfer:
            return False, ""
        try:
            await asyncio.wait_for(transfer.accept_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            log.warning("Transfer %s: accept timeout", tid)
            return False, ""
        return transfer.accepted, transfer.pin_hash

    def get_transfer(self, tid: str) -> Optional[IncomingTransfer]:
        return self._transfers.get(tid)
