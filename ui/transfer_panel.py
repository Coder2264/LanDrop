"""Right panel: active transfers + history."""

import time
import tkinter as tk
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Callable, Optional

import customtkinter as ctk

from utils.logger import get_logger

log = get_logger(__name__)

_MB = 1024 * 1024
_GB = 1024 * _MB


def _fmt_size(n: int) -> str:
    if n >= _GB:
        return f"{n / _GB:.2f} GB"
    if n >= _MB:
        return f"{n / _MB:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def _fmt_speed(mbps: float) -> str:
    if mbps >= 1000:
        return f"{mbps / 1000:.1f} GB/s"
    return f"{mbps:.1f} MB/s"


def _fmt_eta(seconds: float) -> str:
    if seconds <= 0:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


class Direction(Enum):
    SEND = auto()
    RECEIVE = auto()


@dataclass
class TransferRecord:
    transfer_id: str
    filename: str
    total_size: int
    direction: Direction
    state: str = "Waiting"
    progress: float = 0.0    # 0.0 – 1.0
    speed_mbps: float = 0.0
    eta_seconds: float = 0.0
    error: str = ""
    started_at: float = field(default_factory=time.time)


class TransferRow(ctk.CTkFrame):
    """Single row showing one active or recent transfer."""

    def __init__(self, parent: ctk.CTkScrollableFrame,
                 record: TransferRecord,
                 on_cancel: Callable[[str], None]) -> None:
        super().__init__(parent, corner_radius=8)
        self._record = record
        self._on_cancel = on_cancel
        self._build()

    def _build(self) -> None:
        direction_icon = "↑" if self._record.direction == Direction.SEND else "↓"
        direction_color = "#e76f51" if self._record.direction == Direction.SEND else "#2a9d8f"

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=8, pady=(8, 0))

        ctk.CTkLabel(
            top,
            text=direction_icon,
            font=ctk.CTkFont(size=18, weight="bold"),
            text_color=direction_color,
            width=24,
        ).pack(side="left")

        self._name_lbl = ctk.CTkLabel(
            top,
            text=self._record.filename,
            font=ctk.CTkFont(size=12, weight="bold"),
            anchor="w",
        )
        self._name_lbl.pack(side="left", padx=(6, 0), fill="x", expand=True)

        self._size_lbl = ctk.CTkLabel(
            top,
            text=_fmt_size(self._record.total_size),
            font=ctk.CTkFont(size=11),
            text_color="gray",
            width=70,
        )
        self._size_lbl.pack(side="left")

        # Cancel button (shown only when not done/failed)
        self._cancel_btn = ctk.CTkButton(
            top,
            text="✕",
            width=28,
            height=24,
            fg_color="#e63946",
            hover_color="#c1121f",
            command=lambda: self._on_cancel(self._record.transfer_id),
        )
        self._cancel_btn.pack(side="right", padx=(6, 0))

        # Progress bar
        self._pbar = ctk.CTkProgressBar(self)
        self._pbar.set(self._record.progress)
        self._pbar.pack(fill="x", padx=8, pady=(4, 0))

        # Status / speed / ETA row
        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(fill="x", padx=8, pady=(2, 8))

        self._status_lbl = ctk.CTkLabel(
            bottom,
            text=self._record.state,
            font=ctk.CTkFont(size=11),
            anchor="w",
        )
        self._status_lbl.pack(side="left")

        self._speed_lbl = ctk.CTkLabel(
            bottom,
            text="",
            font=ctk.CTkFont(size=11),
            text_color="gray",
        )
        self._speed_lbl.pack(side="right")

    def update_record(self, record: TransferRecord) -> None:
        self._record = record
        self._pbar.set(record.progress)
        self._status_lbl.configure(text=record.state)
        if record.speed_mbps > 0:
            speed_text = (
                f"{_fmt_speed(record.speed_mbps)} · "
                f"ETA {_fmt_eta(record.eta_seconds)}"
            )
            self._speed_lbl.configure(text=speed_text)
        else:
            self._speed_lbl.configure(text="")

        is_done = record.state in ("Done", "Failed", "Cancelled")
        if is_done:
            self._cancel_btn.configure(state="disabled", fg_color="gray40")
            if record.state == "Done":
                self._status_lbl.configure(text_color="#2a9d8f")
            elif record.state == "Failed":
                self._status_lbl.configure(text_color="#e63946",
                                            text=f"Failed: {record.error or 'unknown error'}")


class TransferPanel(ctk.CTkFrame):
    """
    Right panel with 'Send File' button, active transfers list, and history.
    """

    def __init__(self, parent: ctk.CTk,
                 on_send_file: Callable[[], None],
                 on_cancel: Callable[[str], None]) -> None:
        super().__init__(parent, corner_radius=0)
        self._on_send_file = on_send_file
        self._on_cancel = on_cancel
        self._records: dict[str, TransferRecord] = {}
        self._rows: dict[str, TransferRow] = {}
        self._history: list[TransferRecord] = []
        self._build()

    def _build(self) -> None:
        # Header
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(12, 4))

        ctk.CTkLabel(
            header,
            text="Transfers",
            font=ctk.CTkFont(size=15, weight="bold"),
        ).pack(side="left")

        self._send_btn = ctk.CTkButton(
            header,
            text="+ Send File",
            fg_color="#2a9d8f",
            hover_color="#21867a",
            command=self._on_send_file,
        )
        self._send_btn.pack(side="right")

        # Active transfers scroll area
        ctk.CTkLabel(
            self, text="Active", font=ctk.CTkFont(size=12),
            text_color="gray", anchor="w",
        ).pack(fill="x", padx=12, pady=(8, 2))

        self._active_list = ctk.CTkScrollableFrame(self, height=320, label_text="")
        self._active_list.pack(fill="x", padx=8, pady=4)

        self._empty_active = ctk.CTkLabel(
            self._active_list, text="No active transfers.",
            text_color="gray",
        )
        self._empty_active.pack(pady=24)

        # History
        ctk.CTkFrame(self, height=1, fg_color=("gray80", "gray30")).pack(fill="x")
        ctk.CTkLabel(
            self, text="Recent", font=ctk.CTkFont(size=12),
            text_color="gray", anchor="w",
        ).pack(fill="x", padx=12, pady=(8, 2))

        self._history_list = ctk.CTkScrollableFrame(self, label_text="")
        self._history_list.pack(fill="both", expand=True, padx=8, pady=(4, 8))

    # ── Public API ────────────────────────────────────────────────────────────

    def add_transfer(self, record: TransferRecord) -> None:
        if record.transfer_id in self._records:
            return
        self._records[record.transfer_id] = record
        self._empty_active.pack_forget()
        row = TransferRow(self._active_list, record, self._on_cancel)
        row.pack(fill="x", pady=3, padx=4)
        self._rows[record.transfer_id] = row

    def update_transfer(self, transfer_id: str, **kwargs) -> None:
        record = self._records.get(transfer_id)
        if not record:
            return
        for k, v in kwargs.items():
            if hasattr(record, k):
                setattr(record, k, v)
        row = self._rows.get(transfer_id)
        if row:
            row.update_record(record)

        # Move completed transfers to history
        if record.state in ("Done", "Failed", "Cancelled"):
            self._move_to_history(transfer_id)

    def _move_to_history(self, transfer_id: str) -> None:
        record = self._records.pop(transfer_id, None)
        row = self._rows.pop(transfer_id, None)
        if row:
            row.destroy()
        if not self._records:
            self._empty_active.pack(pady=24)

        if record:
            self._history.insert(0, record)
            if len(self._history) > 20:
                self._history = self._history[:20]
            self._rebuild_history()

    def _rebuild_history(self) -> None:
        for widget in self._history_list.winfo_children():
            widget.destroy()
        for rec in self._history:
            row = TransferRow(self._history_list, rec, lambda _: None)
            row.update_record(rec)
            row.pack(fill="x", pady=3, padx=4)
