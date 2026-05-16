# LanDrop

A production-grade peer-to-peer file sharing app for local networks (LAN, hotspot, ad-hoc Wi-Fi).  
No internet required. No central server. Fully decentralized.

---

## Features

- **Zero-config discovery** via mDNS (Zeroconf) — peers appear automatically within seconds
- **Chunked parallel transfers** — large files split into chunks and sent over multiple parallel streams
- **Resume on failure** — only missing chunks are re-sent after a connection drop
- **Full file integrity** — xxhash64 per chunk + full-file hash before finalization
- **mmap zero-copy I/O** — files are never fully loaded into RAM, even at multi-GB sizes
- **Optional PIN security** — sender displays a 6-digit PIN; receiver must type it to accept
- **Modern UI** — CustomTkinter dark/light/system theme, live progress bars, transfer history

---

## Requirements

- Python 3.11+ (tested on Python 3.14)
- Works on macOS, Linux, Windows

---

## Installation

```bash
# 1. Clone / download this repo
cd LanDrop

# 2. Create and activate the virtual environment
python3 -m venv .venv
source .venv/bin/activate        # macOS / Linux
# .venv\Scripts\activate         # Windows

# 3. Install dependencies
pip install -r requirements.txt
```

---

## Running

```bash
# From the LanDrop directory, with venv active:
python main.py
```

Launch on any two machines on the same network and they will discover each other within ~3 seconds.

---

## Sending a File

1. In the **left panel**, click a discovered device to select it (green dot = online).
2. Click **+ Send File** in the right panel.
3. Pick any file from the file dialog.
4. The receiver sees a dialog: **Accept** or **Decline**.
5. If PIN mode is enabled (Settings → Require PIN), the sender sees a 6-digit PIN that the receiver must type.

---

## Receiving a File

Files land in `~/Downloads/LanDrop/` automatically.  
Click the toast notification to open the folder.

---

## Settings

Click **⚙** (top right):

| Setting | Default |
|---|---|
| Device name | `hostname (OS)` |
| Download folder | `~/Downloads/LanDrop` |
| Require PIN | Off |
| Theme | System |

---

## Architecture

```
main.py
  ├── asyncio event loop  (background thread)
  │     ├── DiscoveryService   — mDNS advertise + browse (zeroconf)
  │     ├── TransferServer     — aiohttp HTTP server (receiver)
  │     └── TransferClient     — aiohttp HTTP client (sender)
  └── CustomTkinter UI  (main thread)
        ├── PeerPanel          — live device list
        ├── TransferPanel      — progress bars, history
        └── Dialogs            — accept/reject, PIN, toasts
```

### Transfer protocol

```
Sender                          Receiver
  │                                │
  │── POST /transfer/init ────────►│  (filename, size, chunk count, full hash)
  │◄── { status: "pending" } ──────│
  │                                │  [UI dialog: Accept / Decline]
  │── GET  /transfer/{id}/status ─►│  (poll until accepted)
  │◄── { state: "ACCEPTED" } ──────│
  │                                │
  │── PUT  /transfer/{id}/chunk/N ►│  (parallel, sliding window)
  │◄── { status: "ok" } ───────────│
  │          … × total_chunks …   │
  │                                │
  │── POST /transfer/{id}/complete►│  (full file xxhash)
  │◄── { status: "success" } ──────│
```

### Chunk sizing

| File size | Chunk size | Parallel streams |
|---|---|---|
| < 1 MB | 1 MB | 1 |
| 1 MB – 100 MB | 1 MB | 4 |
| 100 MB – 1 GB | 4 MB | 8 |
| > 1 GB | 8 MB | 12 |

---

## Testing

### Quick smoke test (two terminals on the same machine)

```bash
# Terminal 1
python main.py

# Terminal 2
python main.py
```

Both instances should discover each other in the peer list.

### File integrity test

```bash
# Generate test files
dd if=/dev/urandom of=/tmp/test_50mb.bin bs=1M count=50
dd if=/dev/urandom of=/tmp/test_500mb.bin bs=1M count=500

# Send from one instance, check ~/Downloads/LanDrop/ on receiver
# Then verify:
xxh64sum /tmp/test_50mb.bin
xxh64sum ~/Downloads/LanDrop/test_50mb.bin
# Hashes must match
```

---

## Configuration

All tunable constants are in `config.py`:

- `CHUNK_SIZES` — chunk sizes and parallelism per file-size tier
- `MDNS_REBROADCAST_INTERVAL` — how often to re-announce on mDNS (default 30s)
- `PEER_TIMEOUT` — seconds before a silent peer is removed (default 90s)
- `TRANSFER_ACCEPT_TIMEOUT` — seconds sender waits for accept (default 120s)
- `MAX_RETRY_PER_CHUNK` — per-chunk retry limit (default 3)
- `SOCKET_SEND_BUFFER` / `SOCKET_RECV_BUFFER` — TCP buffer sizes (default 4 MB)

---

## Logs

Logs are written to `~/.landrop/landrop.log` (rotating, 10 MB × 3 backups).  
Console shows INFO+; log file captures DEBUG.
