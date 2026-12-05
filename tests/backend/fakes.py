"""Fake Wikimedia, Redis and LLM stand-ins shared by the backend tests."""

from collections.abc import Callable
from typing import Any, cast

import httpx
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from backend.clients.cache import ResponseCache
from backend.clients.wikimedia import WikimediaClient
from backend.models.analysis import LLMAnalysis


def views_payload(article: str, rows: dict[str, int], granularity: str = "daily") -> dict[str, Any]:
    """A Wikimedia pageviews body; `rows` maps `YYYYMMDD` to views."""
    return {
        "items": [
            {
                "project": "en.wikipedia",
                "article": article,
                "granularity": granularity,
                "timestamp": f"{day}00",
                "access": "all-access",
                "agent": "user",
                "views": views,
            }
            for day, views in rows.items()
        ]
    }


def edits_payload(article: str, *series: dict[str, int], granularity: str = "daily") -> dict[str, Any]:
    """A Wikimedia edits body with one result series per argument; each maps `YYYY-MM-DD` to edits."""
    return {
        "items": [
            {
                "project": "en.wikipedia",
                "editor-type": "all-editor-types",
                "page-title": article,
                "granularity": granularity,
                "results": [{"timestamp": f"{day}T00:00:00.000Z", "edits": edits} for day, edits in rows.items()],
            }
            for rows in series
        ]
    }


class FakeWikimedia:
    """
    A Wikimedia stand-in for `httpx.MockTransport` that records every request.

    `respond` maps each request to a response, or raises to simulate a network failure.
    """

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]):
        """Answer requests with `respond`."""
        self.respond = respond
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Record the request, then answer it."""
        self.requests.append(request)
        return self.respond(request)

    @property
    def paths(self) -> list[str]:
        """The raw (still percent-encoded) path of every request, in order."""
        return [request.url.raw_path.decode() for request in self.requests]

    def client(self, cache: ResponseCache | None = None) -> WikimediaClient:
        """A `WikimediaClient` whose HTTP calls go to this fake."""
        return WikimediaClient(httpx.AsyncClient(transport=httpx.MockTransport(self)), cache)


class FakeRedis:
    """An in-memory stand-in for `redis.asyncio.Redis`; with `fail=True`, every call raises."""

    def __init__(self, fail: bool = False):
        """Start empty."""
        self.fail = fail
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        """The stored value, or None."""
        if self.fail:
            raise RedisConnectionError("redis is down")
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int) -> None:
        """Store a value with its TTL."""
        if self.fail:
            raise RedisConnectionError("redis is down")
        self.data[key] = value
        self.ttls[key] = ex


def response_cache(redis: "FakeRedis", ttl_seconds: int = 60) -> ResponseCache:
    """A real `ResponseCache` backed by a `FakeRedis`."""
    return ResponseCache(cast(Redis, redis), ttl_seconds)


class FakeLLM:
    """An `OpenAIClient` stand-in that records the data it gets and returns a fixed analysis or raises."""

    model = "fake-model"

    def __init__(self, result: LLMAnalysis | None = None, error: Exception | None = None):
        """Return `result`, or raise `error`."""
        self.result = result or LLMAnalysis(narrative="n", hypothesis=None, confidence=0.5, evidence=[])
        self.error = error
        self.calls: list[str] = []

    async def analyze(self, data: str) -> LLMAnalysis:
        """Record `data`, then answer."""
        self.calls.append(data)
        if self.error is not None:
            raise self.error
        return self.result
