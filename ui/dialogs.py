"""Accept/reject dialog, PIN input, and toast notifications."""

import os
import platform
import subprocess
import threading
import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

from core.chunk_manager import IncomingTransfer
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


class IncomingTransferDialog(ctk.CTkToplevel):
    """
    Modal dialog asking the user to accept or reject an incoming transfer.
    If pin_required=True, shows a PIN entry field.
    Calls on_decision(accepted: bool, pin: str) from the UI thread.
    """

    def __init__(self,
                 parent: ctk.CTk,
                 transfer: IncomingTransfer,
                 pin_required: bool,
                 on_decision: Callable[[bool, str], None]) -> None:
        super().__init__(parent)
        self._transfer = transfer
        self._pin_required = pin_required
        self._on_decision = on_decision

        self.title("Incoming File")
        self.resizable(False, False)
        self.grab_set()
        self.lift()
        self.focus_force()
        self.attributes("-topmost", True)

        self._build_ui()
        self._center()

    def _build_ui(self) -> None:
        pad = {"padx": 20, "pady": 10}

        ctk.CTkLabel(
            self,
            text="Incoming Transfer",
            font=ctk.CTkFont(size=18, weight="bold"),
        ).pack(**pad)

        info = (
            f"{self._transfer.sender_name} wants to send you:\n\n"
            f"  {self._transfer.original_filename}\n"
            f"  {_fmt_size(self._transfer.total_size)}"
        )
        ctk.CTkLabel(self, text=info, justify="left").pack(**pad)

        if self._pin_required:
            ctk.CTkLabel(self, text="Enter PIN displayed on sender's screen:").pack(
                padx=20, pady=(10, 0)
            )
            self._pin_var = tk.StringVar()
            self._pin_entry = ctk.CTkEntry(
                self,
                textvariable=self._pin_var,
                placeholder_text="6-digit PIN",
                width=160,
            )
            self._pin_entry.pack(padx=20, pady=(0, 10))

        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(padx=20, pady=10, fill="x")

        ctk.CTkButton(
            btn_frame,
            text="Accept",
            fg_color="#2a9d8f",
            hover_color="#21867a",
            command=self._accept,
        ).pack(side="left", expand=True, fill="x", padx=(0, 5))

        ctk.CTkButton(
            btn_frame,
            text="Decline",
            fg_color="#e63946",
            hover_color="#c1121f",
            command=self._decline,
        ).pack(side="left", expand=True, fill="x", padx=(5, 0))

    def _accept(self) -> None:
        pin = ""
        if self._pin_required:
            pin = self._pin_var.get().strip()
            if len(pin) == 0:
                self._show_pin_error("Please enter the PIN.")
                return
        try:
            self._on_decision(True, pin)
        except Exception as exc:
            log.warning("Accept callback error: %s", exc)
        self.destroy()

    def _decline(self) -> None:
        try:
            self._on_decision(False, "")
        except Exception as exc:
            log.warning("Decline callback error: %s", exc)
        self.destroy()

    def _show_pin_error(self, msg: str) -> None:
        ctk.CTkLabel(self, text=msg, text_color="red").pack(pady=(0, 5))

    def _center(self) -> None:
        self.update_idletasks()
        w = self.winfo_reqwidth()
        h = self.winfo_reqheight()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = (sw - w) // 2
        y = (sh - h) // 2
        self.geometry(f"+{x}+{y}")


class PinDisplayDialog(ctk.CTkToplevel):
    """Shows the sender's PIN so the receiver can type it."""

    def __init__(self, parent: ctk.CTk, pin: str) -> None:
        super().__init__(parent)
        self.title("Transfer PIN")
        self.resizable(False, False)
        self.grab_set()
        self.attributes("-topmost", True)
        self._pin = pin
        self._build_ui()
        self._center()

    def _build_ui(self) -> None:
        ctk.CTkLabel(
            self,
            text="Show this PIN to the receiver:",
            font=ctk.CTkFont(size=14),
        ).pack(padx=30, pady=(20, 10))

        ctk.CTkLabel(
            self,
            text=self._pin,
            font=ctk.CTkFont(size=48, weight="bold"),
            text_color="#2a9d8f",
        ).pack(padx=30, pady=10)

        ctk.CTkLabel(
            self,
            text="PIN expires in 2 minutes",
            font=ctk.CTkFont(size=11),
            text_color="gray",
        ).pack(padx=30, pady=(0, 10))

        ctk.CTkButton(
            self, text="Close", command=self.destroy
        ).pack(padx=30, pady=(0, 20))

    def _center(self) -> None:
        self.update_idletasks()
        w = self.winfo_reqwidth()
        h = self.winfo_reqheight()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        self.geometry(f"+{(sw - w) // 2}+{(sh - h) // 2}")


class Toast:
    """
    Non-blocking toast notification that auto-dismisses after `duration` ms.
    Displayed in the bottom-right corner of the root window.
    """

    def __init__(self, parent: ctk.CTk, message: str,
                 duration_ms: int = 4000,
                 on_click: Optional[Callable] = None) -> None:
        self._parent = parent
        self._message = message
        self._duration = duration_ms
        self._on_click = on_click
        parent.after(0, self._show)

    def _show(self) -> None:
        try:
            top = ctk.CTkToplevel(self._parent)
            top.overrideredirect(True)
            top.attributes("-topmost", True)
            top.configure(fg_color="#264653")

            label = ctk.CTkLabel(
                top,
                text=self._message,
                wraplength=280,
                justify="left",
                text_color="white",
                font=ctk.CTkFont(size=12),
            )
            label.pack(padx=16, pady=12)

            if self._on_click:
                label.bind("<Button-1>", lambda _: self._on_click())
                top.bind("<Button-1>", lambda _: self._on_click())

            top.update_idletasks()
            w = top.winfo_reqwidth()
            h = top.winfo_reqheight()
            sw = top.winfo_screenwidth()
            sh = top.winfo_screenheight()
            top.geometry(f"+{sw - w - 20}+{sh - h - 60}")

            top.after(self._duration, top.destroy)
        except Exception as exc:
            log.debug("Toast error: %s", exc)


def show_incoming_dialog(parent: ctk.CTk, transfer: IncomingTransfer,
                          pin_required: bool,
                          on_decision: Callable[[bool, str], None]) -> None:
    """Thread-safe wrapper — always called on main thread via root.after()."""
    IncomingTransferDialog(parent, transfer, pin_required, on_decision)


def show_complete_toast(parent: ctk.CTk, transfer: IncomingTransfer) -> None:
    dest = str(transfer.dest_path) if transfer.dest_path else ""
    folder = os.path.dirname(dest) if dest else ""

    def open_folder() -> None:
        if not folder:
            return
        if platform.system() == "Darwin":
            subprocess.Popen(["open", folder])
        elif platform.system() == "Windows":
            subprocess.Popen(["explorer", folder])
        else:
            subprocess.Popen(["xdg-open", folder])

    msg = f"Received: {transfer.original_filename}\nClick to open folder."
    Toast(parent, msg, on_click=open_folder)


class SettingsDialog(ctk.CTkToplevel):
    """Settings window — device name, download folder, PIN, theme."""

    def __init__(self, parent: ctk.CTk, config: dict,
                 on_save: Callable[[dict], None]) -> None:
        super().__init__(parent)
        self.title("Settings")
        self.resizable(False, False)
        self.grab_set()
        self.attributes("-topmost", True)
        self._cfg = dict(config)
        self._on_save = on_save
        self._build_ui()
        self._center()

    def _build_ui(self) -> None:
        pad = {"padx": 20, "pady": 8}

        ctk.CTkLabel(
            self, text="Settings",
            font=ctk.CTkFont(size=18, weight="bold"),
        ).pack(**pad)

        # Device name
        ctk.CTkLabel(self, text="Device name:").pack(padx=20, pady=(10, 0), anchor="w")
        self._name_var = tk.StringVar(value=self._cfg.get("device_name", ""))
        ctk.CTkEntry(self, textvariable=self._name_var, width=300).pack(padx=20, pady=(0, 8))

        # Download folder
        ctk.CTkLabel(self, text="Download folder:").pack(padx=20, pady=(8, 0), anchor="w")
        folder_frame = ctk.CTkFrame(self, fg_color="transparent")
        folder_frame.pack(padx=20, pady=(0, 8), fill="x")
        self._folder_var = tk.StringVar(value=self._cfg.get("download_dir", ""))
        ctk.CTkEntry(folder_frame, textvariable=self._folder_var, width=240).pack(
            side="left", expand=True, fill="x"
        )
        ctk.CTkButton(folder_frame, text="…", width=40,
                       command=self._pick_folder).pack(side="left", padx=(6, 0))

        # PIN toggle
        self._pin_var = tk.BooleanVar(value=self._cfg.get("pin_required", False))
        ctk.CTkCheckBox(self, text="Require PIN for transfers",
                         variable=self._pin_var).pack(padx=20, pady=8, anchor="w")

        # Theme
        ctk.CTkLabel(self, text="Theme:").pack(padx=20, pady=(8, 0), anchor="w")
        self._theme_var = tk.StringVar(value=self._cfg.get("theme", "System"))
        ctk.CTkOptionMenu(
            self,
            values=["Light", "Dark", "System"],
            variable=self._theme_var,
            command=lambda v: ctk.set_appearance_mode(v),
        ).pack(padx=20, pady=(0, 8), anchor="w")

        # Advanced — chunk sizes (collapsible)
        self._adv_visible = False
        self._adv_btn = ctk.CTkButton(
            self, text="▶ Advanced", command=self._toggle_advanced,
            fg_color="transparent", text_color=("gray40", "gray60"),
        )
        self._adv_btn.pack(padx=20, pady=(4, 0), anchor="w")
        self._adv_frame = ctk.CTkFrame(self)

        # Save / Cancel
        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(padx=20, pady=16, fill="x")
        ctk.CTkButton(btn_frame, text="Save", command=self._save).pack(
            side="left", expand=True, fill="x", padx=(0, 5)
        )
        ctk.CTkButton(btn_frame, text="Cancel", fg_color="gray40",
                       command=self.destroy).pack(
            side="left", expand=True, fill="x", padx=(5, 0)
        )

    def _pick_folder(self) -> None:
        from tkinter import filedialog
        path = filedialog.askdirectory(title="Select download folder")
        if path:
            self._folder_var.set(path)

    def _toggle_advanced(self) -> None:
        if self._adv_visible:
            self._adv_frame.pack_forget()
            self._adv_btn.configure(text="▶ Advanced")
        else:
            self._adv_frame.pack(padx=20, pady=4, fill="x")
            ctk.CTkLabel(self._adv_frame,
                          text="Chunk sizes are configured in config.py",
                          text_color="gray").pack(padx=10, pady=8)
            self._adv_btn.configure(text="▼ Advanced")
        self._adv_visible = not self._adv_visible

    def _save(self) -> None:
        self._cfg["device_name"] = self._name_var.get().strip()
        self._cfg["download_dir"] = self._folder_var.get().strip()
        self._cfg["pin_required"] = self._pin_var.get()
        self._cfg["theme"] = self._theme_var.get()
        try:
            self._on_save(self._cfg)
        except Exception as exc:
            log.warning("Settings save error: %s", exc)
        self.destroy()

    def _center(self) -> None:
        self.update_idletasks()
        w = self.winfo_reqwidth()
        h = self.winfo_reqheight()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        self.geometry(f"+{(sw - w) // 2}+{(sh - h) // 2}")
