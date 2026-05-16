"""Main CustomTkinter application window — wires all UI components together."""

import asyncio
import json
import os
import platform
import socket
import tkinter as tk
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk

from config import DOWNLOAD_DIR, UI_REFRESH_INTERVAL_MS
from core.chunk_manager import IncomingTransfer, TransferState
from core.peer_registry import PeerInfo
from core.security import PinChallenge, hash_pin
from core.transfer_client import OutgoingTransfer, ProgressEvent, SendState
from ui.dialogs import (
    SettingsDialog,
    Toast,
    show_complete_toast,
    show_incoming_dialog,
)
from ui.peer_panel import PeerPanel
from ui.transfer_panel import Direction, TransferPanel, TransferRecord
from utils.logger import get_logger

log = get_logger(__name__)


class LanDropApp(ctk.CTk):
    """
    Root window.  All UI lives here.
    Asyncio runs in a background thread; we communicate back via root.after().
    """

    def __init__(self, loop: asyncio.AbstractEventLoop,
                 config: dict, save_config: Callable[[dict], None]) -> None:
        super().__init__()
        self._loop = loop
        self._config = config
        self._save_config = save_config

        # Late-bound services (set by main.py after construction)
        self._peer_registry = None
        self._discovery = None
        self._transfer_server = None
        self._transfer_client = None
        self._selected_peer: Optional[PeerInfo] = None
        self._active_pin_challenge: Optional[PinChallenge] = None

        self._apply_theme()
        self._build_window()
        self._build_ui()

        # Tick to poll for stale peer UI updates
        self.after(UI_REFRESH_INTERVAL_MS, self._tick)

    # ── Service injection ─────────────────────────────────────────────────────

    def bind_services(self, peer_registry, discovery, server, client) -> None:
        self._peer_registry = peer_registry
        self._discovery = discovery
        self._transfer_server = server
        self._transfer_client = client

        # Wire server events → UI
        server.on_incoming(self._on_incoming_transfer)
        server.on_complete(self._on_transfer_complete)
        server.on_progress(self._on_recv_progress)

        # Wire client events → UI
        client.on_progress(self._on_send_progress)
        client.on_complete(self._on_send_complete)
        client.on_error(self._on_send_error)

        # Wire peer registry → UI
        peer_registry.on_change(self._on_peer_change)

    # ── Window setup ──────────────────────────────────────────────────────────

    def _apply_theme(self) -> None:
        theme = self._config.get("theme", "System")
        ctk.set_appearance_mode(theme)
        ctk.set_default_color_theme("blue")

    def _build_window(self) -> None:
        self.title("LanDrop")
        self.geometry("900x620")
        self.minsize(700, 500)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        # Top bar with title and settings gear
        topbar = ctk.CTkFrame(self, height=48, corner_radius=0)
        topbar.pack(fill="x", side="top")
        topbar.pack_propagate(False)

        ctk.CTkLabel(
            topbar,
            text="LanDrop",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).pack(side="left", padx=16)

        ctk.CTkButton(
            topbar,
            text="⚙",
            width=36,
            height=36,
            font=ctk.CTkFont(size=18),
            fg_color="transparent",
            text_color=("gray30", "gray70"),
            hover_color=("gray85", "gray25"),
            command=self._open_settings,
        ).pack(side="right", padx=8)

        # Two-column main area
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1, minsize=220)
        main.columnconfigure(1, weight=2)
        main.rowconfigure(0, weight=1)

        own_name = self._config.get("device_name", socket.gethostname())
        self._peer_panel = PeerPanel(
            main,
            on_peer_selected=self._on_peer_selected,
            on_refresh=self._do_refresh,
            own_name=own_name,
        )
        self._peer_panel.grid(row=0, column=0, sticky="nsew", padx=(8, 4), pady=8)

        self._transfer_panel = TransferPanel(
            main,
            on_send_file=self._pick_and_send,
            on_cancel=self._cancel_transfer,
        )
        self._transfer_panel.grid(row=0, column=1, sticky="nsew", padx=(4, 8), pady=8)

    # ── Peer events ───────────────────────────────────────────────────────────

    def _on_peer_change(self, peer_id: str, peer_info: Optional[PeerInfo]) -> None:
        """Called from asyncio thread — schedule UI update on main thread."""
        self.after(0, self._refresh_peer_list)

    def _refresh_peer_list(self) -> None:
        if self._peer_registry:
            peers = self._peer_registry.get_peers()
            self._peer_panel.refresh(peers)

    def _on_peer_selected(self, peer: PeerInfo) -> None:
        self._selected_peer = peer
        log.debug("Selected peer: %s", peer.name)

    def _do_refresh(self) -> None:
        """Trigger an active mDNS scan from the UI."""
        async def _scan() -> None:
            if self._discovery:
                await self._discovery._active_scan()

        asyncio.run_coroutine_threadsafe(_scan(), self._loop)

    # ── Send flow ─────────────────────────────────────────────────────────────

    def _pick_and_send(self) -> None:
        if not self._selected_peer:
            Toast(self, "Select a device first.", duration_ms=2500)
            return
        peer = self._selected_peer
        path = filedialog.askopenfilename(title="Select file to send")
        if not path:
            return
        filename = os.path.basename(path)

        pin_hash = ""
        if self._config.get("pin_required", False):
            challenge = PinChallenge()
            self._active_pin_challenge = challenge
            from ui.dialogs import PinDisplayDialog
            PinDisplayDialog(self, challenge.pin)
            # We don't wait for receiver PIN input here — the server-side
            # verify happens when receiver responds with their pin_hash.
            pin_hash = challenge.expected_hash

        async def _send() -> None:
            tid = await self._transfer_client.send_file(
                file_path=path,
                peer_host=peer.host,
                peer_port=peer.port,
                pin_hash=pin_hash,
            )
            rec = TransferRecord(
                transfer_id=tid,
                filename=filename,
                total_size=os.path.getsize(path),
                direction=Direction.SEND,
                state="Waiting",
            )
            self.after(0, lambda: self._transfer_panel.add_transfer(rec))

        asyncio.run_coroutine_threadsafe(_send(), self._loop)

    # ── Send-side progress events (from asyncio thread) ───────────────────────

    def _on_send_progress(self, evt: ProgressEvent) -> None:
        pct = evt.chunks_done / max(evt.total_chunks, 1)
        self.after(0, lambda: self._transfer_panel.update_transfer(
            evt.transfer_id,
            progress=pct,
            speed_mbps=evt.speed_mbps,
            eta_seconds=evt.eta_seconds,
            state="Transferring",
        ))

    def _on_send_complete(self, transfer: OutgoingTransfer) -> None:
        self.after(0, lambda: self._transfer_panel.update_transfer(
            transfer.transfer_id,
            progress=1.0,
            state="Done",
            speed_mbps=0.0,
            eta_seconds=0.0,
        ))

    def _on_send_error(self, transfer: OutgoingTransfer) -> None:
        self.after(0, lambda: self._transfer_panel.update_transfer(
            transfer.transfer_id,
            state="Failed",
            error=transfer.error,
        ))

    # ── Receive-side events ───────────────────────────────────────────────────

    def _on_incoming_transfer(self, transfer: IncomingTransfer) -> None:
        """Called from aiohttp thread when a new transfer init arrives."""
        self.after(0, lambda: self._show_incoming_dialog(transfer))

    def _show_incoming_dialog(self, transfer: IncomingTransfer) -> None:
        pin_required = self._config.get("pin_required", False)

        def on_decision(accepted: bool, pin: str) -> None:
            pin_hash = ""
            if accepted and pin_required and pin:
                from core.security import generate_salt, hash_pin
                # Hash the PIN with the challenge salt if we had one;
                # for receiver-initiated PIN we just forward the plain hash
                pin_hash = hash_pin(pin, "")  # receiver hashes and sends back

            async def _respond() -> None:
                import aiohttp
                url = (f"http://127.0.0.1:{self._transfer_server.port}"
                       f"/transfer/{transfer.transfer_id}/response")
                async with aiohttp.ClientSession() as s:
                    await s.post(url, json={
                        "accepted": accepted,
                        "pin_hash": pin_hash,
                    })

            asyncio.run_coroutine_threadsafe(_respond(), self._loop)

            if accepted:
                rec = TransferRecord(
                    transfer_id=transfer.transfer_id,
                    filename=transfer.filename,
                    total_size=transfer.total_size,
                    direction=Direction.RECEIVE,
                    state="Waiting",
                )
                self._transfer_panel.add_transfer(rec)

        show_incoming_dialog(self, transfer, pin_required, on_decision)

    def _on_recv_progress(self, tid: str, chunks_done: int,
                           total_chunks: int, bytes_this_chunk: int) -> None:
        pct = chunks_done / max(total_chunks, 1)
        self.after(0, lambda: self._transfer_panel.update_transfer(
            tid,
            progress=pct,
            state="Receiving",
        ))

    def _on_transfer_complete(self, transfer: IncomingTransfer) -> None:
        self.after(0, lambda: self._handle_complete(transfer))

    def _handle_complete(self, transfer: IncomingTransfer) -> None:
        self._transfer_panel.update_transfer(
            transfer.transfer_id,
            progress=1.0,
            state="Done",
            speed_mbps=0.0,
            eta_seconds=0.0,
        )
        show_complete_toast(self, transfer)

    # ── Cancel ────────────────────────────────────────────────────────────────

    def _cancel_transfer(self, tid: str) -> None:
        if self._transfer_client:
            self._transfer_client.cancel(tid)

        async def _cancel_server() -> None:
            import aiohttp
            url = f"http://127.0.0.1:{self._transfer_server.port}/transfer/{tid}"
            try:
                async with aiohttp.ClientSession() as s:
                    await s.delete(url)
            except Exception:
                pass

        asyncio.run_coroutine_threadsafe(_cancel_server(), self._loop)
        self._transfer_panel.update_transfer(tid, state="Cancelled")

    # ── Settings ──────────────────────────────────────────────────────────────

    def _open_settings(self) -> None:
        def on_save(cfg: dict) -> None:
            self._config.update(cfg)
            self._save_config(cfg)
            ctk.set_appearance_mode(cfg.get("theme", "System"))
            if self._transfer_server:
                self._transfer_server.set_pin_required(cfg.get("pin_required", False))
            self._peer_panel.update_own_name(cfg.get("device_name", ""))

        SettingsDialog(self, self._config, on_save)

    # ── Periodic tick ─────────────────────────────────────────────────────────

    def _tick(self) -> None:
        self._refresh_peer_list()
        self.after(UI_REFRESH_INTERVAL_MS, self._tick)

    # ── Shutdown ──────────────────────────────────────────────────────────────

    def _on_close(self) -> None:
        log.info("Application closing …")
        self.destroy()
