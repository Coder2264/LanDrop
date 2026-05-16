"""Structured logging to both console and rotating file."""

import logging
import logging.handlers
import os
import sys
from typing import Optional

from config import LOG_FILE, LOG_MAX_BYTES, LOG_BACKUP_COUNT

_LOG_FORMAT = "%(asctime)s [%(levelname)-8s] %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_root_configured = False


def setup_logging(level: int = logging.DEBUG) -> None:
    global _root_configured
    if _root_configured:
        return

    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)

    root = logging.getLogger()
    root.setLevel(level)

    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    # Console handler — INFO and above only to keep terminal clean
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(formatter)
    root.addHandler(console)

    # Rotating file handler — full DEBUG
    try:
        fh = logging.handlers.RotatingFileHandler(
            LOG_FILE,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(formatter)
        root.addHandler(fh)
    except OSError as exc:
        root.warning("Could not open log file %s: %s", LOG_FILE, exc)

    # Silence noisy third-party loggers
    logging.getLogger("zeroconf").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)

    _root_configured = True


def get_logger(name: Optional[str] = None) -> logging.Logger:
    """Return a logger, setting up root logging on first call."""
    setup_logging()
    return logging.getLogger(name or "landrop")
