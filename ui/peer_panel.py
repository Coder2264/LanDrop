"""Left panel: live list of discovered peers."""

import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

from core.peer_registry import PeerInfo
from utils.logger import get_logger

log = get_logger(__name__)

_OS_ICONS = {
    "Windows": "🖥",
    "macOS": "🍎",
    "Linux": "🐧",
}


class PeerRow(ctk.CTkFrame):
    """Single row in the peer list."""

    def __init__(self, parent: ctk.CTkScrollableFrame,
                 peer: PeerInfo,
                 on_select: Callable[[PeerInfo], None]) -> None:
        super().__init__(parent, corner_radius=8)
        self._peer = peer
        self._on_select = on_select
        self._build()

    def _build(self) -> None:
        icon = _OS_ICONS.get(self._peer.os, "💻")
        name_text = f"{icon}  {self._peer.name}"

        name_lbl = ctk.CTkLabel(
            self, text=name_text, anchor="w",
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        name_lbl.pack(side="left", padx=(10, 0), pady=8, fill="x", expand=True)

        # Green online dot
        dot = ctk.CTkLabel(
            self, text="●", text_color="#2a9d8f",
            font=ctk.CTkFont(size=14),
            width=24,
        )
        dot.pack(side="right", padx=10)

        self.bind("<Button-1>", self._clicked)
        name_lbl.bind("<Button-1>", self._clicked)
        dot.bind("<Button-1>", self._clicked)
        self.configure(cursor="hand2")

    def _clicked(self, _event: tk.Event) -> None:
        self._on_select(self._peer)

    def highlight(self, on: bool) -> None:
        color = ("#d0f4f1", "#1a3b38") if on else ("transparent", "transparent")
        self.configure(fg_color=color)


class PeerPanel(ctk.CTkFrame):
    """
    Left panel showing all discovered peers.
    Call refresh(peers) to update the list from the UI thread.
    """

    def __init__(self, parent: ctk.CTk,
                 on_peer_selected: Callable[[PeerInfo], None],
                 on_refresh: Callable[[], None],
                 own_name: str) -> None:
        super().__init__(parent, corner_radius=0)
        self._on_peer_selected = on_peer_selected
        self._on_refresh = on_refresh
        self._own_name = own_name
        self._rows: dict[str, PeerRow] = {}
        self._selected_id: Optional[str] = None
        self._build()

    def _build(self) -> None:
        # Header
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(12, 4))

        ctk.CTkLabel(
            header,
            text="Devices on Network",
            font=ctk.CTkFont(size=15, weight="bold"),
        ).pack(side="left")

        ctk.CTkButton(
            header,
            text="⟳",
            width=32,
            height=28,
            font=ctk.CTkFont(size=16),
            fg_color="transparent",
            text_color=("gray30", "gray70"),
            hover_color=("gray85", "gray25"),
            command=self._on_refresh,
        ).pack(side="right")

        # Scrollable peer list
        self._list = ctk.CTkScrollableFrame(self, label_text="")
        self._list.pack(fill="both", expand=True, padx=8, pady=4)

        self._empty_label = ctk.CTkLabel(
            self._list,
            text="No devices found.\nMake sure LanDrop is running\non other devices.",
            text_color="gray",
            justify="center",
        )
        self._empty_label.pack(pady=40)

        # Own device label at bottom
        ctk.CTkFrame(self, height=1, fg_color=("gray80", "gray30")).pack(fill="x")
        ctk.CTkLabel(
            self,
            text=f"This device: {self._own_name}",
            font=ctk.CTkFont(size=11),
            text_color="gray",
        ).pack(padx=12, pady=8)

    # ── Public API ────────────────────────────────────────────────────────────

    def refresh(self, peers: list[PeerInfo]) -> None:
        """Rebuild peer rows from the current peer list."""
        current_ids = {p.id for p in peers}

        # Remove stale rows
        for pid in list(self._rows.keys()):
            if pid not in current_ids:
                self._rows[pid].destroy()
                del self._rows[pid]

        # Add / update rows
        for peer in peers:
            if peer.id in self._rows:
                continue  # row already exists; could update label but fine for now
            row = PeerRow(self._list, peer, self._handle_select)
            row.pack(fill="x", pady=2, padx=4)
            self._rows[peer.id] = row

        # Empty state
        if not self._rows:
            self._empty_label.pack(pady=40)
        else:
            self._empty_label.pack_forget()

    def update_own_name(self, name: str) -> None:
        self._own_name = name

    # ── Internal ──────────────────────────────────────────────────────────────

    def _handle_select(self, peer: PeerInfo) -> None:
        # Deselect previous
        if self._selected_id and self._selected_id in self._rows:
            self._rows[self._selected_id].highlight(False)

        self._selected_id = peer.id
        if peer.id in self._rows:
            self._rows[peer.id].highlight(True)

        self._on_peer_selected(peer)
