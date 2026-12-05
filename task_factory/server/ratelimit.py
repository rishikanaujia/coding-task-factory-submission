"""Limit repeated failed sign-ins (docs/TDD.md, 8.1).

Failures are counted per email and address in a fixed window. Once the limit
is reached, further attempts are refused until the window ends, whether or not
the password is right, so a correct guess made during a lock-out tells an
attacker nothing.

The counter lives in Redis so that every API process shares it. If Redis
cannot be reached, sign-in is refused: this is a guard, and a guard that
cannot check fails closed.
"""

from __future__ import annotations

import hashlib
import time
from typing import Protocol

import redis


class LimiterUnavailable(Exception):
    """The counter could not be read or written."""


class AttemptLimiter(Protocol):
    def blocked(self, key: str) -> bool:
        """Whether attempts for `key` are currently refused."""
        ...

    def record_failure(self, key: str) -> None: ...

    def reset(self, key: str) -> None:
        """Forget failures for `key`, after a successful sign-in."""
        ...


def attempt_key(email: str, address: str) -> str:
    """One counter per email and address.

    Per email alone, anyone could lock a user out by failing on purpose; per
    address alone, one attacker could try many accounts. Hashed, so email
    addresses are not readable in Redis.
    """
    digest = hashlib.sha256(f"{email.lower()}|{address}".encode()).hexdigest()
    return f"signin:{digest}"


class RedisLimiter:
    def __init__(self, client: redis.Redis, max_failures: int, window_s: int) -> None:
        self._client = client
        self._max = max_failures
        self._window_s = window_s

    def blocked(self, key: str) -> bool:
        try:
            count = self._client.get(key)
        except redis.RedisError as exc:
            raise LimiterUnavailable(str(exc)) from exc
        return count is not None and int(count) >= self._max

    def record_failure(self, key: str) -> None:
        try:
            pipe = self._client.pipeline()
            pipe.incr(key)
            # nx: the window starts at the first failure and is not extended
            # by later ones, so a lock-out always ends.
            pipe.expire(key, self._window_s, nx=True)
            pipe.execute()
        except redis.RedisError as exc:
            raise LimiterUnavailable(str(exc)) from exc

    def reset(self, key: str) -> None:
        try:
            self._client.delete(key)
        except redis.RedisError as exc:
            raise LimiterUnavailable(str(exc)) from exc


class MemoryLimiter:
    """The same rules in memory, for tests and single-process development."""

    def __init__(self, max_failures: int, window_s: int) -> None:
        self._max = max_failures
        self._window_s = window_s
        # key -> (failures, when the window ends)
        self._counts: dict[str, tuple[int, float]] = {}
        self.now = time.monotonic

    def _live(self, key: str) -> tuple[int, float] | None:
        entry = self._counts.get(key)
        if entry and entry[1] <= self.now():
            del self._counts[key]
            return None
        return entry

    def blocked(self, key: str) -> bool:
        entry = self._live(key)
        return entry is not None and entry[0] >= self._max

    def record_failure(self, key: str) -> None:
        entry = self._live(key)
        if entry is None:
            self._counts[key] = (1, self.now() + self._window_s)
        else:
            self._counts[key] = (entry[0] + 1, entry[1])

    def reset(self, key: str) -> None:
        self._counts.pop(key, None)
