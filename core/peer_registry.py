"""Thread-safe in-memory peer store."""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from utils.logger import get_logger

log = get_logger(__name__)


@dataclass
class PeerInfo:
    id: str           # UUID
    name: str         # Human-readable label
    host: str         # Resolved IPv4 address
    port: int
    os: str
    version: str
    last_seen: float = field(default_factory=time.time)
    is_self: bool = False

    def update_seen(self) -> None:
        self.last_seen = time.time()


# Callback type: called with (peer_id, PeerInfo | None)
# PeerInfo=None means the peer was removed
PeerCallback = Callable[[str, Optional["PeerInfo"]], None]


class PeerRegistry:
    """
    Thread-safe, asyncio-aware peer registry.
    All mutations are protected by asyncio.Lock so they can be awaited
    safely from async code; synchronous callers must use the _sync_ helpers.
    """

    def __init__(self) -> None:
        self._peers: dict[str, PeerInfo] = {}
        self._lock = asyncio.Lock()
        self._callbacks: list[PeerCallback] = []

    # ── Callback registration ─────────────────────────────────────────────────

    def on_change(self, cb: PeerCallback) -> None:
        """Register a callback invoked on every add/remove."""
        self._callbacks.append(cb)

    def _notify(self, peer_id: str, info: Optional[PeerInfo]) -> None:
        for cb in self._callbacks:
            try:
                cb(peer_id, info)
            except Exception as exc:
                log.warning("Peer callback error: %s", exc)

    # ── Async mutations ───────────────────────────────────────────────────────

    async def add_peer(self, info: PeerInfo) -> None:
        async with self._lock:
            existing = self._peers.get(info.id)
            if existing:
                existing.host = info.host
                existing.port = info.port
                existing.name = info.name
                existing.os = info.os
                existing.version = info.version
                existing.update_seen()
                log.debug("Updated peer %s (%s)", info.name, info.id)
            else:
                self._peers[info.id] = info
                log.info("Peer added: %s @ %s:%d", info.name, info.host, info.port)
                self._notify(info.id, info)

    async def remove_peer(self, peer_id: str) -> None:
        async with self._lock:
            peer = self._peers.pop(peer_id, None)
            if peer:
                log.info("Peer removed: %s", peer.name)
                self._notify(peer_id, None)

    async def touch_peer(self, peer_id: str) -> None:
        """Update last_seen without triggering change callbacks."""
        async with self._lock:
            peer = self._peers.get(peer_id)
            if peer:
                peer.update_seen()

    # ── Sync mutations (call from non-async contexts) ─────────────────────────

    def add_peer_sync(self, loop: asyncio.AbstractEventLoop,
                      info: PeerInfo) -> None:
        asyncio.run_coroutine_threadsafe(self.add_peer(info), loop)

    def remove_peer_sync(self, loop: asyncio.AbstractEventLoop,
                         peer_id: str) -> None:
        asyncio.run_coroutine_threadsafe(self.remove_peer(peer_id), loop)

    # ── Queries (safe to call without lock — read-only snapshot) ─────────────

    def get_peers(self) -> list[PeerInfo]:
        return [p for p in self._peers.values() if not p.is_self]

    def get_peer(self, peer_id: str) -> Optional[PeerInfo]:
        return self._peers.get(peer_id)

    def count(self) -> int:
        return sum(1 for p in self._peers.values() if not p.is_self)

    # ── Stale-peer expiry ─────────────────────────────────────────────────────

    async def expire_stale(self, timeout: float) -> None:
        """Remove peers not seen within `timeout` seconds."""
        now = time.time()
        stale = [
            pid for pid, p in self._peers.items()
            if not p.is_self and (now - p.last_seen) > timeout
        ]
        for pid in stale:
            await self.remove_peer(pid)
