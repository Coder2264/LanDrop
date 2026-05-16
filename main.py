"""
LanDrop — entry point.

Architecture:
  • asyncio event loop runs in a background daemon thread.
  • CustomTkinter (Tk) runs in the main thread.
  • Cross-thread calls use asyncio.run_coroutine_threadsafe() (async→main)
    and root.after() (async→UI).
"""

import asyncio
import json
import os
import platform
import socket
import sys
import threading
import uuid

# ── Path fix so imports work from project root ────────────────────────────────
sys.path.insert(0, os.path.dirname(__file__))

from config import CONFIG_FILE, DOWNLOAD_DIR, TEMP_DIR
from core.discovery import DiscoveryService
from core.peer_registry import PeerRegistry
from core.security import PinChallenge
from core.transfer_client import TransferClient
from core.transfer_server import TransferServer
from ui.app import LanDropApp
from utils.logger import get_logger, setup_logging

setup_logging()
log = get_logger(__name__)


# ── Config persistence ────────────────────────────────────────────────────────

def _default_device_name() -> str:
    hostname = socket.gethostname().split(".")[0]
    os_label = {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux"}.get(
        platform.system(), platform.system()
    )
    return f"{hostname} ({os_label})"


def load_config() -> dict:
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE) as f:
                return json.load(f)
        except Exception as exc:
            log.warning("Could not load config: %s", exc)

    cfg = {
        "device_id": str(uuid.uuid4()),
        "device_name": _default_device_name(),
        "download_dir": DOWNLOAD_DIR,
        "pin_required": False,
        "theme": "System",
    }
    save_config(cfg)
    return cfg


def save_config(cfg: dict) -> None:
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    try:
        with open(CONFIG_FILE, "w") as f:
            json.dump(cfg, f, indent=2)
    except Exception as exc:
        log.warning("Could not save config: %s", exc)


# ── Async main (runs in background thread) ────────────────────────────────────

async def async_main(loop: asyncio.AbstractEventLoop,
                     cfg: dict,
                     app: LanDropApp) -> None:
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    os.makedirs(TEMP_DIR, exist_ok=True)

    registry = PeerRegistry()
    server = TransferServer()
    server.set_pin_required(cfg.get("pin_required", False))

    port = await server.start()
    log.info("Transfer server on port %d", port)

    client = TransferClient(
        sender_name=cfg["device_name"],
        sender_id=cfg["device_id"],
    )

    discovery = DiscoveryService(
        registry=registry,
        device_id=cfg["device_id"],
        device_name=cfg["device_name"],
        port=port,
    )
    await discovery.start()

    # Inject services into the UI (safe — app is already running in main thread)
    app.after(0, lambda: app.bind_services(registry, discovery, server, client))

    # Keep running until cancelled
    try:
        while True:
            await asyncio.sleep(1)
    except asyncio.CancelledError:
        pass
    finally:
        log.info("Shutting down …")
        await discovery.stop()
        await server.stop()
        log.info("Shutdown complete")


def _run_async_loop(loop: asyncio.AbstractEventLoop,
                    cfg: dict,
                    app: LanDropApp) -> None:
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(async_main(loop, cfg, app))
    except Exception as exc:
        log.error("Async loop error: %s", exc)
    finally:
        loop.close()


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    cfg = load_config()

    # Pick event loop policy
    if platform.system() != "Windows":
        try:
            import uvloop
            loop = uvloop.new_event_loop()
            log.info("Using uvloop")
        except ImportError:
            loop = asyncio.new_event_loop()
            log.info("uvloop not available, using default asyncio loop")
    else:
        loop = asyncio.new_event_loop()
        log.info("Using default asyncio loop (Windows)")

    # Build UI first (must be in main thread)
    app = LanDropApp(loop=loop, config=cfg, save_config=save_config)

    # Start asyncio in background thread
    bg = threading.Thread(
        target=_run_async_loop,
        args=(loop, cfg, app),
        daemon=True,
        name="asyncio-loop",
    )
    bg.start()

    log.info("LanDrop started. Device: %s  ID: %s",
             cfg["device_name"], cfg["device_id"])

    # Tkinter main loop — blocks until window closes
    try:
        app.mainloop()
    finally:
        # Signal asyncio loop to stop
        loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(
                _shutdown_tasks(loop), loop=loop
            )
        )
        bg.join(timeout=5)
        log.info("LanDrop exited cleanly")


async def _shutdown_tasks(loop: asyncio.AbstractEventLoop) -> None:
    tasks = [t for t in asyncio.all_tasks(loop) if not t.done()]
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    main()
