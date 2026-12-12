"""
Groq API key pool: round-robin rotation with automatic failover.

Reads GROQ_API_KEY (single key) and GROQ_API_KEYS (comma-separated pool).
When a pool is configured, each call to next_key() advances to the next
key in the list.  If a key hits a daily quota error, mark_exhausted()
removes it from rotation until the TTL expires (default: Groq's daily
reset, ~24 h).  When every key in the pool is exhausted, next_key()
raises GroqPoolExhaustedError.

Usage:
    from app.groq_key_pool import groq_pool
    key = groq_pool.next_key()                 # round-robin
    groq_pool.mark_exhausted(key)               # on daily-quota 429
    groq_pool.mark_rate_limited(key, wait_s=60) # on per-minute 429

The pool is a module-level singleton; thread-safe via a lock.
"""

from __future__ import annotations

import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

# How long before an exhausted key is retried (Groq resets daily).
DEFAULT_EXHAUSTED_TTL = 24 * 60 * 60  # 24 hours
# Per-minute rate limits clear quickly.
DEFAULT_RATE_LIMIT_TTL = 90  # seconds


class GroqPoolExhaustedError(RuntimeError):
    """Every key in the pool has hit its daily quota."""


class GroqKeyPool:
    """Thread-safe round-robin key pool with per-key cooldowns."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: list[str] = []
        self._index: int = 0
        # key → monotonic time when it becomes available again
        self._cooldowns: dict[str, float] = {}
        self._loaded = False

    # ── Lazy init ──────────────────────────────────────────────────────

    def _ensure_loaded(self) -> None:
        """Keep keys in sync with current environment variables."""
        keys: list[str] = []
        pool_var = os.getenv("GROQ_API_KEYS", "")
        if pool_var:
            keys = [k.strip() for k in pool_var.split(",") if k.strip()]
        single = os.getenv("GROQ_API_KEY", "")
        if single and single not in keys:
            keys.insert(0, single)
        if keys != self._keys:
            self._keys = keys
            self._index = 0
            if len(keys) > 1 and not self._loaded:
                logger.info("Groq key pool initialised with %d keys", len(keys))
        self._loaded = True

    def reload(self) -> None:
        """Force re-reading the env and clear cooldowns."""
        with self._lock:
            self._loaded = False
            self._cooldowns.clear()
            self._index = 0
            self._ensure_loaded()

    # ── Public API ─────────────────────────────────────────────────────

    @property
    def size(self) -> int:
        with self._lock:
            self._ensure_loaded()
            return len(self._keys)

    @property
    def available(self) -> int:
        """Number of keys not currently cooling down."""
        with self._lock:
            self._ensure_loaded()
            now = time.monotonic()
            return sum(1 for k in self._keys if self._cooldowns.get(k, 0) <= now)

    def has_keys(self) -> bool:
        with self._lock:
            self._ensure_loaded()
            return bool(self._keys)

    def next_key(self) -> str:
        """Return the next available key, round-robin.

        Skips keys that are cooling down.  Raises GroqPoolExhaustedError
        if every key is on cooldown.
        """
        with self._lock:
            self._ensure_loaded()
            if not self._keys:
                raise GroqPoolExhaustedError(
                    "No Groq API keys configured: set GROQ_API_KEY or GROQ_API_KEYS"
                )
            now = time.monotonic()
            n = len(self._keys)
            # Try every key once, starting from current index
            for _ in range(n):
                key = self._keys[self._index % n]
                self._index = (self._index + 1) % n
                if self._cooldowns.get(key, 0) <= now:
                    return key
            # All keys cooling down — raise
            raise GroqPoolExhaustedError(
                f"All {n} Groq API key(s) are on cooldown (daily quota exhausted). "
                "Add more keys to GROQ_API_KEYS or wait for quotas to reset."
            )

    def mark_exhausted(self, key: str, ttl: float = DEFAULT_EXHAUSTED_TTL) -> None:
        """Mark a key as daily-quota-exhausted for *ttl* seconds."""
        with self._lock:
            self._ensure_loaded()
            self._cooldowns[key] = time.monotonic() + ttl
            remaining = sum(
                1 for k in self._keys
                if self._cooldowns.get(k, 0) <= time.monotonic()
            )
            logger.warning(
                "Groq key ...%s exhausted (daily quota); "
                "%d of %d keys still available",
                key[-6:], remaining, len(self._keys),
            )

    def mark_rate_limited(self, key: str, wait_s: float = DEFAULT_RATE_LIMIT_TTL) -> None:
        """Mark a key as rate-limited for a short cooldown."""
        with self._lock:
            self._ensure_loaded()
            self._cooldowns[key] = time.monotonic() + wait_s
            logger.info(
                "Groq key ...%s rate-limited; cooling down %.0fs",
                key[-6:], wait_s,
            )

    def clear_cooldowns(self) -> None:
        """Reset all cooldowns (for tests)."""
        with self._lock:
            self._cooldowns.clear()


# Module-level singleton
groq_pool = GroqKeyPool()
