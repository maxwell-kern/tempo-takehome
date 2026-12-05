"""The Redis response cache: what it stores, and how it degrades when Redis fails."""

import json
import unittest

import httpx

from backend.clients.cache import KEY_PREFIX
from tests.backend.fakes import FakeRedis, response_cache

URL = "https://wikimedia.test/api/rest_v1/metrics/pageviews/per-article/x"


def response(status: int, body: str = '{"items": []}') -> httpx.Response:
    """A Wikimedia response for `URL`."""
    return httpx.Response(status, text=body, request=httpx.Request("GET", URL))


class ResponseCacheTest(unittest.IsolatedAsyncioTestCase):
    """`ResponseCache` against an in-memory Redis."""

    async def test_round_trip_keeps_status_and_body(self):
        """A stored response comes back with the same status and body, keyed by URL with a TTL."""
        redis = FakeRedis()
        cache = response_cache(redis, 86_400)
        await cache.set(URL, response(200, '{"items": [1]}'))
        cached = await cache.get(URL)
        assert cached is not None
        self.assertEqual((cached.status_code, cached.text), (200, '{"items": [1]}'))
        self.assertEqual(redis.ttls[KEY_PREFIX + URL], 86_400)

    async def test_cached_404_still_raises_like_the_original(self):
        """A cached "no data" 404 behaves like Wikimedia's, so callers handle it the same way."""
        cache = response_cache(FakeRedis(), 60)
        await cache.set(URL, response(404, "{}"))
        cached = await cache.get(URL)
        assert cached is not None
        with self.assertRaises(httpx.HTTPStatusError):
            cached.raise_for_status()

    async def test_transient_and_rejected_responses_are_not_stored(self):
        """400, 429 and 5xx may change on retry, so they are never cached."""
        redis = FakeRedis()
        cache = response_cache(redis, 60)
        for status in (400, 429, 500, 503):
            with self.subTest(status=status):
                await cache.set(URL, response(status))
        self.assertEqual(redis.data, {})

    async def test_miss_returns_none(self):
        """An unknown URL is a miss."""
        self.assertIsNone(await response_cache(FakeRedis(), 60).get(URL))

    async def test_redis_failures_are_treated_as_misses(self):
        """When Redis is down, reads miss and writes are skipped without raising."""
        cache = response_cache(FakeRedis(fail=True), 60)
        self.assertIsNone(await cache.get(URL))
        await cache.set(URL, response(200))

    async def test_entry_format(self):
        """Entries are JSON with the status and body, under a namespaced key."""
        redis = FakeRedis()
        await response_cache(redis, 60).set(URL, response(200, "{}"))
        self.assertEqual(json.loads(redis.data[KEY_PREFIX + URL]), {"status": 200, "body": "{}"})


if __name__ == "__main__":
    unittest.main()
