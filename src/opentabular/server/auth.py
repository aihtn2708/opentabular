"""Sign-in checks: verified passwords remembered for a while, failing addresses slowed down."""
from __future__ import annotations

import hashlib
import hmac
import os
import threading
import time

from opentabular.security import verify_password


class SignInGuard:
    """Remembers good sign-ins for a while, so the slow password hash runs
    once per person rather than once per request, and slows down addresses
    that keep failing."""

    TTL = 600  # seconds a verified password is remembered
    WINDOW, MAX_FAILURES, BLOCK = 300, 10, 300

    def __init__(self) -> None:
        self._key = os.urandom(32)
        self._good: dict[bytes, float] = {}
        self._failures: dict[str, list[float]] = {}
        self._blocked: dict[str, float] = {}
        self._lock = threading.Lock()

    def _token(self, name: str, secret: str, stored: str) -> bytes:
        return hmac.new(self._key, f"{name}\0{secret}\0{stored}".encode(), hashlib.sha256).digest()

    def verify(self, name: str, secret: str, stored: str) -> bool:
        token, now = self._token(name, secret, stored), time.monotonic()
        with self._lock:
            if self._good.get(token, 0) > now:
                return True
        if not verify_password(secret, stored):
            return False
        with self._lock:
            if len(self._good) > 10_000:
                self._good.clear()
            self._good[token] = now + self.TTL
        return True

    def blocked(self, address: str) -> bool:
        with self._lock:
            until = self._blocked.get(address)
            if until and until > time.monotonic():
                return True
            self._blocked.pop(address, None)
            return False

    def failed(self, address: str) -> None:
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._failures.get(address, []) if t > now - self.WINDOW] + [now]
            self._failures[address] = recent
            if len(recent) >= self.MAX_FAILURES:
                self._blocked[address] = now + self.BLOCK
                self._failures.pop(address, None)
            if len(self._failures) > 10_000:
                self._failures.clear()
