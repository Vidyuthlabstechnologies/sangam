"""Shared request limits.

In-process counters are wrong once more than one replica is running: each
process has its own window, so the configured limit is multiplied by the
replica count. When REDIS_URL is set, every replica increments the same
fixed window in Redis.

If Redis is configured but unreachable, the check fails open and logs.
A rate-limit store must not become an outage. Tests leave REDIS_URL empty
and exercise the Redis path with a fake client.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import Any, Optional, Protocol

from sqlalchemy import case, delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.rate_counter import RateCounter

logger = logging.getLogger("sangam.ratelimit")


class CounterClient(Protocol):
    async def incr(self, key: str) -> int: ...

    async def expire(self, key: str, seconds: int) -> object: ...

    async def ping(self) -> bool: ...


class MemoryWindow:
    """Fixed-window counters held in this process.

    Expired windows are swept so the table cannot grow without bound: keys
    include the request path, and a client sending endless distinct paths
    would otherwise grow it until the instance ran out of memory.
    """

    SWEEP_EVERY_SECONDS = 30.0
    MAX_KEYS = 200_000

    def __init__(self) -> None:
        self._buckets: dict[str, tuple[float, int]] = {}
        self._last_sweep = time.monotonic()
        self._longest_window = 60

    def _sweep(self, now: float) -> None:
        horizon = self._longest_window
        self._buckets = {k: v for k, v in self._buckets.items() if now - v[0] <= horizon}
        if len(self._buckets) > self.MAX_KEYS:
            # Still over after dropping expired windows: a flood of distinct
            # keys. Start over rather than run out of memory; limits fail open
            # for at most one window.
            logger.warning("In-process rate limit table full; resetting")
            self._buckets.clear()
        self._last_sweep = now

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        self._longest_window = max(self._longest_window, window_seconds)
        if now - self._last_sweep > self.SWEEP_EVERY_SECONDS or len(self._buckets) > self.MAX_KEYS:
            self._sweep(now)
        window_start, count = self._buckets.get(key, (now, 0))
        if now - window_start > window_seconds:
            window_start = now
            count = 0
        if count >= limit:
            return False
        self._buckets[key] = (window_start, count + 1)
        return True


class RateLimiter:
    def __init__(self, redis: Optional[CounterClient] = None, memory: Optional[MemoryWindow] = None):
        self.redis = redis
        self.memory = memory or MemoryWindow()

    async def allow(self, key: str, limit: int, window_seconds: int = 60) -> bool:
        if self.redis is None:
            return self.memory.allow(key, limit, window_seconds)
        try:
            window_id = int(time.time()) // window_seconds
            redis_key = f"sangam:rl:{window_id}:{key}"
            count = int(await self.redis.incr(redis_key))
            if count == 1:
                await self.redis.expire(redis_key, window_seconds + 1)
            return count <= limit
        except Exception:
            # Do not log `key`: it contains the client address and the path.
            logger.warning("Redis rate limit unavailable; failing open")
            return True


_memory = MemoryWindow()
_redis_client: Any = None
_redis_url_loaded: Optional[str] = None


async def get_redis() -> Any:
    """Lazy shared client. Empty REDIS_URL keeps the process on memory."""
    global _redis_client, _redis_url_loaded
    url = (settings.redis_url or "").strip()
    if not url:
        return None
    if _redis_client is not None and _redis_url_loaded == url:
        return _redis_client
    from redis.asyncio import Redis

    _redis_client = Redis.from_url(
        url,
        socket_connect_timeout=0.5,
        socket_timeout=0.5,
        decode_responses=True,
    )
    _redis_url_loaded = url
    return _redis_client


async def request_limiter() -> RateLimiter:
    return RateLimiter(redis=await get_redis(), memory=_memory)


async def shared_allow(session: AsyncSession, key: str, limit: int, window_seconds: int) -> bool:
    """A limit that holds across instances and restarts, counted in the database.

    For the few hourly limits that stop someone being rung or a paid check being
    opened over and over. Commits. Too slow for the per-request limits above.
    """
    window_id = int(time.time()) // window_seconds
    # Keyed, because a plain hash of a phone number can be reversed by trying them all.
    key_hash = hmac.new(settings.jwt_secret.encode(), key.encode(), hashlib.sha256).hexdigest()
    ends = (window_id + 1) * window_seconds
    values = {"key_hash": key_hash, "window_id": window_id, "expires_at": ends, "count": 1}
    same_window = RateCounter.window_id == window_id
    update = {"count": case((same_window, RateCounter.count + 1), else_=1), "window_id": window_id, "expires_at": ends}
    stmt: Any
    if session.get_bind().dialect.name == "postgresql":
        stmt = pg_insert(RateCounter).values(**values).on_conflict_do_update(index_elements=["key_hash"], set_=update)
    else:
        stmt = sqlite_insert(RateCounter).values(**values).on_conflict_do_update(
            index_elements=["key_hash"], set_=update
        )
    count = (await session.execute(stmt.returning(RateCounter.count))).scalar_one()
    await session.commit()
    return int(count) <= limit


async def purge_expired_counters(session: AsyncSession) -> None:
    """Delete counters whose window has passed. Commits."""
    await session.execute(delete(RateCounter).where(RateCounter.expires_at <= int(time.time())))
    await session.commit()
