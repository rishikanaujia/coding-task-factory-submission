"""Tests for the failed-sign-in counter, in memory and in a real Redis.

The Redis tests run when `TEST_REDIS_URL` is set (`make check` sets it). In CI
a missing Redis is a failure, not a skip.
"""

from __future__ import annotations

import os
import uuid

import pytest
import redis

from task_factory.server.ratelimit import (
    LimiterUnavailable,
    MemoryLimiter,
    RedisLimiter,
    attempt_key,
)


@pytest.fixture
def client() -> redis.Redis:
    url = os.environ.get("TEST_REDIS_URL", "").strip()
    if not url:
        if os.environ.get("CI"):
            pytest.fail("TEST_REDIS_URL is not set in CI")
        pytest.skip("TEST_REDIS_URL is not set; run `make check`")
    return redis.Redis.from_url(url, socket_timeout=2)


@pytest.fixture
def key() -> str:
    """A fresh key per test, so tests do not see each other's counts."""
    return f"signin:test:{uuid.uuid4()}"


def test_redis_blocks_at_the_limit_and_not_before(client, key):
    """Two failures of a limit of three are allowed; the third blocks."""
    limiter = RedisLimiter(client, max_failures=3, window_s=60)

    limiter.record_failure(key)
    limiter.record_failure(key)
    assert limiter.blocked(key) is False
    limiter.record_failure(key)

    assert limiter.blocked(key) is True


def test_the_redis_window_starts_at_the_first_failure_and_is_not_extended(client, key):
    """A lock-out must always end. If every failure restarted the window, an
    attacker could keep an account locked for ever by failing once a minute.
    """
    limiter = RedisLimiter(client, max_failures=3, window_s=60)

    limiter.record_failure(key)
    client.expire(key, 20)
    limiter.record_failure(key)

    assert 0 < client.ttl(key) <= 20


def test_redis_reset_forgets_the_failures(client, key):
    """A successful sign-in clears the count."""
    limiter = RedisLimiter(client, max_failures=1, window_s=60)
    limiter.record_failure(key)

    limiter.reset(key)

    assert limiter.blocked(key) is False
    assert client.exists(key) == 0


def test_an_unreachable_redis_is_an_error_not_an_open_door():
    """Fail closed: the limiter raises, and the sign-in route turns that into
    a refusal. Nothing is listening on this port.
    """
    dead = redis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2)
    limiter = RedisLimiter(dead, max_failures=5, window_s=60)

    for call in (limiter.blocked, limiter.record_failure, limiter.reset):
        with pytest.raises(LimiterUnavailable):
            call("signin:x")


def test_the_key_is_per_email_and_address_and_hides_the_email():
    """Same email typed differently is one key; another address is another
    key; and the email is not readable in Redis.
    """
    one = attempt_key("Ada@Example.com", "10.0.0.1")

    assert one == attempt_key("ada@example.com", "10.0.0.1")
    assert one != attempt_key("ada@example.com", "10.0.0.2")
    assert one != attempt_key("bob@example.com", "10.0.0.1")
    assert "ada" not in one and one.startswith("signin:")


def test_the_in_memory_limiter_follows_the_same_rules():
    """Used by the other tests in place of Redis, so it must behave alike."""
    limiter = MemoryLimiter(max_failures=2, window_s=60)
    clock = [0.0]
    limiter.now = lambda: clock[0]

    limiter.record_failure("k")
    assert limiter.blocked("k") is False
    limiter.record_failure("k")
    assert limiter.blocked("k") is True
    clock[0] = 59
    limiter.record_failure("k")
    assert limiter.blocked("k") is True
    clock[0] = 61

    assert limiter.blocked("k") is False
