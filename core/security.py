"""PIN generation, hashing, verification, and filename sanitization."""

import hashlib
import os
import random
import time

from config import PIN_DIGITS, PIN_EXPIRY
from utils.logger import get_logger

log = get_logger(__name__)


# ── PIN ───────────────────────────────────────────────────────────────────────

def generate_pin() -> str:
    """Return a random zero-padded PIN_DIGITS-digit string."""
    max_val = 10 ** PIN_DIGITS
    return str(random.SystemRandom().randrange(0, max_val)).zfill(PIN_DIGITS)


def hash_pin(pin: str, salt: str) -> str:
    """SHA-256(salt + pin) → hex digest."""
    raw = (salt + pin).encode()
    return hashlib.sha256(raw).hexdigest()


def generate_salt() -> str:
    return os.urandom(16).hex()


class PinChallenge:
    """One-time PIN challenge with expiry."""

    def __init__(self) -> None:
        self.pin: str = generate_pin()
        self.salt: str = generate_salt()
        self.expected_hash: str = hash_pin(self.pin, self.salt)
        self._created_at: float = time.time()

    def is_expired(self) -> bool:
        return (time.time() - self._created_at) > PIN_EXPIRY

    def verify(self, pin_hash: str) -> bool:
        if self.is_expired():
            log.warning("PIN challenge expired")
            return False
        ok = pin_hash == self.expected_hash
        if not ok:
            log.warning("PIN verification failed")
        return ok

    def verify_plain(self, pin: str) -> bool:
        return self.verify(hash_pin(pin, self.salt))


# ── Transfer ID validation ────────────────────────────────────────────────────

import re
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


def is_valid_transfer_id(tid: str) -> bool:
    return bool(_UUID_RE.match(tid))
