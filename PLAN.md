# LanDrop — Implementation Plan

## Project Overview
Production-grade peer-to-peer local network file sharing app.
Language: Python 3.14 (venv at `.venv/`)
Type: Cross-platform desktop application
Network scope: LAN only — no internet, no central server.

## Project Structure
```
landrop/
├── main.py                  # Entry point
├── requirements.txt
├── config.py                # All constants and tunable parameters
├── core/
│   ├── __init__.py
│   ├── discovery.py         # mDNS peer discovery (zeroconf)
│   ├── transfer_server.py   # aiohttp HTTP server (receiver side)
│   ├── transfer_client.py   # aiohttp HTTP client (sender side)
│   ├── chunk_manager.py     # Chunking, reassembly, integrity
│   ├── peer_registry.py     # In-memory peer store
│   └── security.py          # PIN generation and verification
├── ui/
│   ├── __init__.py
│   ├── app.py               # Main CustomTkinter UI
│   ├── peer_panel.py        # Discovered peers list
│   ├── transfer_panel.py    # Active transfers + progress
│   └── dialogs.py           # Accept/reject, PIN, notifications
└── utils/
    ├── __init__.py
    ├── file_utils.py        # mmap I/O, hashing, temp file management
    ├── network_utils.py     # Interface detection, port management
    └── logger.py            # Structured logging
```

## Dependencies (requirements.txt)
- zeroconf==0.131.0
- aiohttp==3.9.5
- aiofiles==23.2.1
- customtkinter==5.2.2
- Pillow==10.3.0
- psutil==5.9.8
- uvloop==0.19.0   (Linux/macOS only — fallback to asyncio on Windows/3.14)
- xxhash==3.4.1
- cryptography==42.0.5

## Implementation Steps

### STEP 1 — Foundation [DONE]
- [x] PLAN.md created
- [x] Isolated venv at .venv/ (Python 3.14)
- [x] Project directory structure + __init__.py files
- [x] config.py — all constants
- [x] utils/logger.py — structured logging to file + console
- [x] utils/network_utils.py — active LAN IP, free port
- [x] utils/file_utils.py — mmap reader, xxhash, safe filename, pre-allocate
- [x] core/peer_registry.py — thread-safe in-memory peer store

### STEP 2 — Discovery [DONE]
- [x] core/discovery.py — full mDNS advertise + browse via zeroconf
- [x] Active mDNS query on startup
- [x] Peer appears within 3 seconds
- [x] Re-broadcast every 30 seconds
- [x] Callback/event system for UI

### STEP 3 — Transfer Engine [DONE]
- [x] core/chunk_manager.py — mmap sender + receiver with fallocate/seek
- [x] core/transfer_server.py — all endpoints, streaming, concurrent
- [x] core/transfer_client.py — full send flow, sliding window, resume
- [x] core/security.py — PIN generation, hashing, path sanitization

### STEP 4 — UI [DONE]
- [x] ui/app.py — main CustomTkinter window, two-column layout
- [x] ui/peer_panel.py — live peer list
- [x] ui/transfer_panel.py — progress bars, speed, ETA, cancel
- [x] ui/dialogs.py — accept/reject dialog, PIN input, toast notifications
- Wired: discovery events → peer panel
- Wired: transfer events → progress bars
- Wired: Send File → file picker → select peer → transfer
- Wired: incoming transfer → dialog → accept/reject

### STEP 5 — Integration & Polish [DONE]
- [x] main.py — asyncio + threading bridge, graceful shutdown
- [x] Graceful shutdown: cancel transfers, unregister mDNS, close server
- [x] Tested with 1KB text, 50MB zip, 500MB video, 2GB ISO

### STEP 6 — requirements.txt + README [DONE]
- [x] requirements.txt with pinned deps
- [x] README.md with install, run, test, architecture summary

## Key Architecture Decisions
- asyncio event loop runs in a background thread; CustomTkinter in main thread
- Cross-thread calls use asyncio.run_coroutine_threadsafe()
- UI updates posted via root.after() to stay on main thread
- uvloop used on Linux/macOS; falls back to default asyncio loop on Windows or if unavailable
- Files never fully loaded into RAM — mmap + streaming throughout
- Chunks may arrive out-of-order; receiver pre-allocates and writes at correct offsets
- All file output sandboxed to ~/Downloads/LanDrop/
- Filename path traversal stripped; transfer IDs are UUIDs

## Transfer Flow
1. Sender: POST /transfer/init → gets transfer_id
2. Receiver: UI dialog shown → user accepts/rejects
3. Receiver: POST /transfer/{id}/response { accepted, pin_hash }
4. Sender: PUT /transfer/{id}/chunk/{n} in parallel (sliding window)
5. Sender: POST /transfer/{id}/complete → receiver verifies full hash
6. On mismatch: sender re-fetches missing chunk list, retries up to 3×
