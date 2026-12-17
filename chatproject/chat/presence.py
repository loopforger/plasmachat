"""Connection-counted user presence with TTL and Redis/in-memory auto-switching."""
import asyncio
import time
from typing import Iterable

from django.conf import settings

PRESENCE_TTL_SECONDS = 90
HEARTBEAT_CHECK_INTERVAL = 25
HEARTBEAT_TIMEOUT_SECONDS = 65


class InMemoryPresenceBackend:
    """Process-local connection counter for dev/tests when REDIS_URL is unset."""

    def __init__(self, ttl_seconds: int = PRESENCE_TTL_SECONDS):
        self.ttl_seconds = ttl_seconds
        self._lock = asyncio.Lock()
        # user_id -> [connection_count, expires_at_monotonic]
        self._entries: dict[int, list] = {}

    def _prune_if_expired(self, user_id: int, now: float) -> None:
        entry = self._entries.get(user_id)
        if entry is not None and entry[1] <= now:
            del self._entries[user_id]

    async def increment(self, user_id: int) -> tuple[int, bool]:
        async with self._lock:
            now = time.monotonic()
            self._prune_if_expired(user_id, now)
            entry = self._entries.get(user_id)
            if entry is None:
                self._entries[user_id] = [1, now + self.ttl_seconds]
                return 1, True
            entry[0] += 1
            entry[1] = now + self.ttl_seconds
            return entry[0], False

    async def decrement(self, user_id: int) -> tuple[int, bool]:
        async with self._lock:
            now = time.monotonic()
            self._prune_if_expired(user_id, now)
            entry = self._entries.get(user_id)
            if entry is None:
                return 0, False
            entry[0] -= 1
            if entry[0] <= 0:
                del self._entries[user_id]
                return 0, True
            entry[1] = now + self.ttl_seconds
            return entry[0], False

    async def refresh(self, user_id: int) -> bool:
        """Refresh TTL on heartbeat; returns True if user transitioned back online (e.g. after wipe)."""
        async with self._lock:
            now = time.monotonic()
            self._prune_if_expired(user_id, now)
            entry = self._entries.get(user_id)
            if entry is None:
                self._entries[user_id] = [1, now + self.ttl_seconds]
                return True
            entry[1] = now + self.ttl_seconds
            return False

    async def get_online_user_ids(self, candidate_ids: Iterable[int]) -> list[int]:
        async with self._lock:
            now = time.monotonic()
            online = []
            for uid in candidate_ids:
                self._prune_if_expired(uid, now)
                entry = self._entries.get(uid)
                if entry is not None and entry[0] > 0:
                    online.append(uid)
            return online

    async def clear(self) -> None:
        async with self._lock:
            self._entries.clear()


class RedisPresenceBackend:
    """Redis-backed connection counter supporting rediss:// TLS and automatic TTL expiry."""

    def __init__(self, redis_url: str, ttl_seconds: int = PRESENCE_TTL_SECONDS):
        import redis.asyncio as aioredis

        self.ttl_seconds = ttl_seconds
        self._client = aioredis.from_url(redis_url, decode_responses=True)

    @staticmethod
    def _key(user_id: int) -> str:
        return f"chat:presence:conn:{user_id}"

    async def increment(self, user_id: int) -> tuple[int, bool]:
        key = self._key(user_id)
        async with self._client.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, self.ttl_seconds)
            count, _ = await pipe.execute()
        return int(count), int(count) == 1

    async def decrement(self, user_id: int) -> tuple[int, bool]:
        key = self._key(user_id)
        count = await self._client.decr(key)
        if int(count) <= 0:
            await self._client.delete(key)
            return 0, True
        await self._client.expire(key, self.ttl_seconds)
        return int(count), False

    async def refresh(self, user_id: int) -> bool:
        key = self._key(user_id)
        existed = await self._client.expire(key, self.ttl_seconds)
        if not existed:
            # Self-heal if free-tier Redis restarted and dropped ephemeral keys.
            await self._client.set(key, 1, ex=self.ttl_seconds)
            return True
        return False

    async def get_online_user_ids(self, candidate_ids: Iterable[int]) -> list[int]:
        ids = list(candidate_ids)
        if not ids:
            return []
        values = await self._client.mget([self._key(uid) for uid in ids])
        online = []
        for uid, val in zip(ids, values):
            if val is not None and int(val) > 0:
                online.append(uid)
        return online


_backend = None


def get_presence_backend():
    """Return singleton Redis or in-memory presence backend based on REDIS_URL."""
    global _backend
    if _backend is None:
        redis_url = getattr(settings, "REDIS_URL", "")
        if redis_url:
            _backend = RedisPresenceBackend(redis_url)
        else:
            _backend = InMemoryPresenceBackend()
    return _backend


def reset_presence_backend() -> None:
    """Reset the singleton presence backend (used between isolated tests)."""
    global _backend
    _backend = None
