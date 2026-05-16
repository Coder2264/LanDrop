"""Network interface detection and port management."""

import socket
import ipaddress
from typing import Optional

import psutil

from utils.logger import get_logger

log = get_logger(__name__)


def get_local_ip() -> str:
    """
    Return the best LAN IPv4 address for this machine.

    Strategy:
    1. Enumerate non-loopback, non-link-local psutil interfaces.
    2. Prefer interfaces whose name starts with common LAN prefixes
       (en, eth, wlan, wi-fi, wlp, eno).
    3. Fall back to a UDP connect trick if psutil finds nothing useful.
    """
    candidates: list[tuple[int, str]] = []  # (priority, ip)

    LAN_PREFIXES = ("en", "eth", "wlan", "wi-fi", "wlp", "eno", "wl")

    for iface_name, addrs in psutil.net_if_addrs().items():
        iface_lower = iface_name.lower()
        is_preferred = any(iface_lower.startswith(p) for p in LAN_PREFIXES)

        for addr in addrs:
            if addr.family != socket.AF_INET:
                continue
            try:
                ip = ipaddress.IPv4Address(addr.address)
            except ValueError:
                continue

            if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
                continue

            # Check interface is actually UP
            stats = psutil.net_if_stats().get(iface_name)
            if stats and not stats.isup:
                continue

            priority = 0 if is_preferred else 1
            candidates.append((priority, addr.address))
            log.debug("Candidate interface %s → %s (priority %d)",
                      iface_name, addr.address, priority)

    if candidates:
        candidates.sort(key=lambda t: t[0])
        chosen = candidates[0][1]
        log.info("Selected local IP: %s", chosen)
        return chosen

    # Fallback: UDP trick (doesn't actually send any data)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            chosen = s.getsockname()[0]
        log.info("Fallback local IP via UDP trick: %s", chosen)
        return chosen
    except OSError:
        log.warning("Could not determine local IP, falling back to 127.0.0.1")
        return "127.0.0.1"


def find_free_port(host: str = "0.0.0.0", start: int = 49152) -> int:
    """Bind to port 0 and return the OS-assigned ephemeral port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, 0))
        port = s.getsockname()[1]
    log.debug("Allocated free port: %d", port)
    return port


def apply_socket_buffers(sock: socket.socket,
                         send_buf: int,
                         recv_buf: int) -> None:
    """Apply SO_SNDBUF / SO_RCVBUF to a raw socket."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, send_buf)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, recv_buf)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError as exc:
        log.debug("Could not set socket options: %s", exc)
