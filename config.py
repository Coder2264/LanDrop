"""All tunable constants for LanDrop."""

import os

# ── Units ────────────────────────────────────────────────────────────────────
KB = 1024
MB = 1024 * KB
GB = 1024 * MB

# ── mDNS / Discovery ─────────────────────────────────────────────────────────
SERVICE_TYPE = "_landrop._tcp.local."
APP_VERSION = "1.0.0"
DEFAULT_PORT = 0  # 0 = pick random available port
MDNS_REBROADCAST_INTERVAL = 30  # seconds
PEER_TIMEOUT = 90  # seconds before removing stale peer
DISCOVERY_QUERY_TIMEOUT = 3  # seconds for active mDNS scan on startup

# ── Chunking strategy ────────────────────────────────────────────────────────
# (min_bytes, max_bytes_exclusive, chunk_bytes, parallel_streams)
# max_bytes_exclusive=None means unbounded
CHUNK_SIZES = {
    "small":  (0,        1 * MB,   1 * MB,  1),
    "medium": (1 * MB, 100 * MB,   1 * MB,  4),
    "large":  (100 * MB, 1 * GB,  4 * MB,  8),
    "huge":   (1 * GB,   None,    8 * MB, 12),
}

# ── Socket tuning ────────────────────────────────────────────────────────────
SOCKET_SEND_BUFFER = 4 * MB
SOCKET_RECV_BUFFER = 4 * MB
TCP_CONNECTOR_KEEPALIVE = 30  # seconds

# ── Transfer behaviour ───────────────────────────────────────────────────────
MAX_RETRY_PER_CHUNK = 3
RETRY_BASE_DELAY = 0.5  # seconds (doubles each retry)
TRANSFER_ACCEPT_TIMEOUT = 120  # seconds sender waits for accept/reject
TRANSFER_POLL_INTERVAL = 1.0  # seconds between status polls

# ── Security ─────────────────────────────────────────────────────────────────
PIN_EXPIRY = 120  # seconds
PIN_DIGITS = 6

# ── Paths ────────────────────────────────────────────────────────────────────
DOWNLOAD_DIR = os.path.expanduser("~/Downloads/LanDrop")
TEMP_DIR = os.path.expanduser("~/.landrop/temp")
CONFIG_FILE = os.path.expanduser("~/.landrop/config.json")
LOG_FILE = os.path.expanduser("~/.landrop/landrop.log")
LOG_MAX_BYTES = 10 * MB
LOG_BACKUP_COUNT = 3

# ── UI ───────────────────────────────────────────────────────────────────────
TRANSFER_HISTORY_LIMIT = 20
SPEED_ROLLING_WINDOW = 5  # seconds
UI_REFRESH_INTERVAL_MS = 500  # milliseconds between UI refresh ticks

# ── Streaming upload ─────────────────────────────────────────────────────────
STREAM_READ_SIZE = 256 * KB  # read chunk from mmap in these slices
