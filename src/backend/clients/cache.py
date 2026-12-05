import json
import logging

import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError


logger = logging.getLogger(__name__)

KEY_PREFIX = "wikimedia:"
# Wikimedia's answers that depend only on the URL: data, or "no data in this range".
CACHEABLE_STATUSES = {200, 404}


class ResponseCache:
    """
    Redis cache of Wikimedia responses, keyed by request URL.

    The cache is best effort: when Redis fails, the error is logged and the
    request goes to Wikimedia as if nothing were cached.
    """

    def __init__(self, redis: Redis, ttl_seconds: int):
        """Wrap a shared Redis client and keep entries for `ttl_seconds`."""
        self.redis = redis
        self.ttl_seconds = ttl_seconds

    async def get(self, url: str) -> httpx.Response | None:
        """The cached response for `url`, rebuilt as an `httpx.Response`, or None on a miss."""
        try:
            cached = await self.redis.get(KEY_PREFIX + url)
        except RedisError as error:
            logger.warning("Cache read failed, fetching from Wikimedia: %r", error)
            return None
        if cached is None:
            return None
        entry = json.loads(cached)
        return httpx.Response(entry["status"], text=entry["body"], request=httpx.Request("GET", url))

    async def set(self, url: str, response: httpx.Response) -> None:
        """Store `response` for `url` if its status is cacheable."""
        if response.status_code not in CACHEABLE_STATUSES:
            return
        entry = json.dumps({"status": response.status_code, "body": response.text})
        try:
            await self.redis.set(KEY_PREFIX + url, entry, ex=self.ttl_seconds)
        except RedisError as error:
            logger.warning("Cache write failed: %r", error)
