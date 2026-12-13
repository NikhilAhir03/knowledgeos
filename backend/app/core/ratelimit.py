"""Rate limits: a cap on how often one caller may do one thing.

Counting is per fixed window (for example "10 per minute"): cheap, atomic, and easy
to reason about. Its known weakness is the window edge, where a caller can spend one
window's allowance at its end and the next one's at its start. The limits here guard
against abuse and runaway clients, where that doesn't matter; it is not billing.
"""

from __future__ import annotations

import logging
import time
from functools import lru_cache
from typing import Protocol

from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.core.errors import RateLimitedError

logger = logging.getLogger("knowledgeos.ratelimit")


class RateLimiter(Protocol):
    async def hit(self, key: str, *, limit: int, window_seconds: int) -> int | None:
        """Count one use. Returns None if allowed, else seconds until the window resets."""
        ...


class NoLimiter:
    async def hit(self, key: str, *, limit: int, window_seconds: int) -> int | None:
        return None


class MemoryLimiter:
    """Counts in this process. Correct for one API process; each extra process would
    grant its own allowance, so use Redis when running several."""

    def __init__(self) -> None:
        self._windows: dict[str, tuple[int, int]] = {}  # key -> (window number, count)

    def reset(self) -> None:
        self._windows.clear()

    async def hit(self, key: str, *, limit: int, window_seconds: int) -> int | None:
        now = time.time()
        window = int(now // window_seconds)
        current, count = self._windows.get(key, (window, 0))
        count = count + 1 if current == window else 1
        self._windows[key] = (window, count)
        if count <= limit:
            return None
        return max(1, int((window + 1) * window_seconds - now))


# INCR and EXPIRE in one atomic step, so a crash between them can't leave a counter
# that never expires (which would lock the caller out forever).
_HIT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return {count, redis.call('TTL', KEYS[1])}
"""


class RedisLimiter:
    """Counts in Redis, so every API process shares one allowance."""

    def __init__(self, client: Redis) -> None:
        self._client = client
        self._hit = client.register_script(_HIT)

    async def hit(self, key: str, *, limit: int, window_seconds: int) -> int | None:
        try:
            count, ttl = await self._hit(keys=[f"ratelimit:{key}"], args=[window_seconds])
        except (RedisError, OSError) as exc:
            # Fail open: if Redis is down, serving people matters more than counting them.
            logger.warning("rate limiter unavailable, allowing request: %s", exc)
            return None
        return None if count <= limit else max(1, int(ttl))


@lru_cache
def get_limiter() -> RateLimiter:
    settings = get_settings()
    if settings.rate_limit_backend == "redis":
        return RedisLimiter(Redis.from_url(settings.redis_url, socket_timeout=0.5))
    return MemoryLimiter() if settings.rate_limit_backend == "memory" else NoLimiter()


def client_ip(request: Request) -> str:
    """The caller's address. X-Forwarded-For is believed only when configured to be,
    because anyone can send that header."""
    if get_settings().trust_forwarded_for:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def enforce(action: str, subject: str, *, limit: int, window_seconds: int) -> None:
    """Raise ``RateLimitedError`` if ``subject`` has done ``action`` too often."""
    retry_after = await get_limiter().hit(
        f"{action}:{subject}", limit=limit, window_seconds=window_seconds
    )
    if retry_after is not None:
        raise RateLimitedError(retry_after)
