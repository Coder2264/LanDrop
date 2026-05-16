"""mDNS peer discovery using Zeroconf."""

import asyncio
import json
import platform
import socket
import time
from typing import Optional

from zeroconf import ServiceBrowser, ServiceInfo, Zeroconf, ZeroconfServiceTypes
from zeroconf.asyncio import AsyncZeroconf

from config import (
    APP_VERSION,
    DISCOVERY_QUERY_TIMEOUT,
    MDNS_REBROADCAST_INTERVAL,
    PEER_TIMEOUT,
    SERVICE_TYPE,
)
from core.peer_registry import PeerInfo, PeerRegistry
from utils.logger import get_logger
from utils.network_utils import get_local_ip

log = get_logger(__name__)


def _build_service_name(device_id: str) -> str:
    return f"landrop-{device_id[:8]}.{SERVICE_TYPE}"


def _platform_label() -> str:
    system = platform.system()
    return {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux"}.get(system, system)


class DiscoveryListener:
    """Zeroconf ServiceBrowser listener — bridges sync callbacks into async."""

    def __init__(self, registry: PeerRegistry, self_id: str,
                 loop: asyncio.AbstractEventLoop) -> None:
        self._registry = registry
        self._self_id = self_id
        self._loop = loop

    # ── ServiceBrowser callbacks (called from zeroconf's thread) ─────────────

    def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        asyncio.run_coroutine_threadsafe(
            self._handle_add(zc, type_, name), self._loop
        )

    def update_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        self.add_service(zc, type_, name)

    def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        # Extract UUID from service name "landrop-XXXXXXXX._landrop._tcp.local."
        try:
            short = name.replace(f".{type_}", "").replace("landrop-", "")
            # Find peer whose id starts with short prefix
            peer = next(
                (p for p in self._registry.get_peers() if p.id.startswith(short)),
                None,
            )
            if peer:
                asyncio.run_coroutine_threadsafe(
                    self._registry.remove_peer(peer.id), self._loop
                )
        except Exception as exc:
            log.warning("Error in remove_service: %s", exc)

    # ── Async handler ─────────────────────────────────────────────────────────

    async def _handle_add(self, zc: Zeroconf, type_: str, name: str) -> None:
        try:
            info = ServiceInfo(type_, name)
            if not await asyncio.get_event_loop().run_in_executor(
                None, lambda: info.load_from_cache(zc)
            ):
                # Not in cache yet; request from network
                await asyncio.get_event_loop().run_in_executor(
                    None, lambda: info.request(zc, 3000)
                )

            if not info.addresses:
                log.debug("No addresses for %s, skipping", name)
                return

            host = socket.inet_ntoa(info.addresses[0])
            port = info.port
            props: dict[bytes, bytes] = info.properties or {}

            def _prop(key: str) -> str:
                val = props.get(key.encode())
                return val.decode() if isinstance(val, bytes) else (val or "")

            peer_id = _prop("id")
            device_name = _prop("name")
            os_label = _prop("os")
            version = _prop("version")

            if not peer_id or peer_id == self._self_id:
                return  # ignore self

            peer = PeerInfo(
                id=peer_id,
                name=device_name,
                host=host,
                port=port,
                os=os_label,
                version=version,
            )
            await self._registry.add_peer(peer)
        except Exception as exc:
            log.warning("Error resolving service %s: %s", name, exc)


class DiscoveryService:
    """
    Manages Zeroconf advertisement of this peer and browsing for others.
    Run in the background asyncio loop.
    """

    def __init__(self, registry: PeerRegistry, device_id: str,
                 device_name: str, port: int) -> None:
        self._registry = registry
        self._device_id = device_id
        self._device_name = device_name
        self._port = port
        self._local_ip = get_local_ip()
        self._zc: Optional[AsyncZeroconf] = None
        self._browser: Optional[ServiceBrowser] = None
        self._service_name = _build_service_name(device_id)
        self._service_info: Optional[ServiceInfo] = None
        self._rebroadcast_task: Optional[asyncio.Task] = None
        self._expire_task: Optional[asyncio.Task] = None

    # ── Public API ────────────────────────────────────────────────────────────

    async def start(self) -> None:
        self._zc = AsyncZeroconf(ip_version=4)

        self._service_info = self._build_info()
        await self._zc.async_register_service(self._service_info)
        log.info("mDNS: registered %s on %s:%d", self._service_name,
                 self._local_ip, self._port)

        loop = asyncio.get_event_loop()
        listener = DiscoveryListener(self._registry, self._device_id, loop)
        self._browser = ServiceBrowser(
            self._zc.zeroconf, SERVICE_TYPE, listener
        )

        # Active query to find already-running peers immediately
        await self._active_scan()

        self._rebroadcast_task = asyncio.create_task(self._rebroadcast_loop())
        self._expire_task = asyncio.create_task(self._expire_loop())

    async def stop(self) -> None:
        if self._rebroadcast_task:
            self._rebroadcast_task.cancel()
        if self._expire_task:
            self._expire_task.cancel()
        if self._zc:
            if self._service_info:
                try:
                    await self._zc.async_unregister_service(self._service_info)
                except Exception:
                    pass
            await self._zc.async_close()
        log.info("mDNS: discovery stopped")

    # ── Internal ──────────────────────────────────────────────────────────────

    def _build_info(self) -> ServiceInfo:
        os_label = _platform_label()
        display_name = f"{self._device_name} ({os_label})"
        properties = {
            "id": self._device_id,
            "name": display_name,
            "os": os_label,
            "version": APP_VERSION,
        }
        return ServiceInfo(
            type_=SERVICE_TYPE,
            name=self._service_name,
            addresses=[socket.inet_aton(self._local_ip)],
            port=self._port,
            properties=properties,
            server=f"{socket.gethostname()}.local.",
        )

    async def _active_scan(self) -> None:
        """Query mDNS immediately to find already-present peers."""
        log.debug("Starting active mDNS scan …")
        try:
            await asyncio.wait_for(
                asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: ZeroconfServiceTypes.find(
                        zc=self._zc.zeroconf, timeout=DISCOVERY_QUERY_TIMEOUT
                    ),
                ),
                timeout=DISCOVERY_QUERY_TIMEOUT + 1,
            )
        except asyncio.TimeoutError:
            pass
        except Exception as exc:
            log.debug("Active scan error: %s", exc)
        log.debug("Active mDNS scan complete")

    async def _rebroadcast_loop(self) -> None:
        while True:
            await asyncio.sleep(MDNS_REBROADCAST_INTERVAL)
            try:
                if self._zc and self._service_info:
                    await self._zc.async_update_service(self._service_info)
                    log.debug("mDNS: re-broadcast sent")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                log.warning("mDNS re-broadcast error: %s", exc)

    async def _expire_loop(self) -> None:
        while True:
            await asyncio.sleep(PEER_TIMEOUT / 2)
            try:
                await self._registry.expire_stale(PEER_TIMEOUT)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                log.warning("Peer expiry error: %s", exc)
