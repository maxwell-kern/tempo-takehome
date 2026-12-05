"""The Wikimedia client: title encoding, request URLs, parsing and the response cache."""

import unittest

import httpx

from backend.api.errors import EmptyEditsRangeError, InvalidArticleTitleError
from backend.clients.wikimedia import _encode_article
from tests.backend.fakes import FakeRedis, FakeWikimedia, edits_payload, response_cache, views_payload

VIEWS_ARGS = {"article": "Albert Einstein", "access": "all-access", "agent": "user", "granularity": "daily"}
EDITS_ARGS = {"article": "Albert Einstein", "agent": "all-editor-types", "granularity": "daily"}


class EncodeArticleTest(unittest.TestCase):
    """A title becomes exactly one URL path segment, so it can't change the request path."""

    def test_spaces_become_underscores_and_ends_are_trimmed(self):
        """Wikipedia's canonical form uses underscores."""
        self.assertEqual(_encode_article("  Albert Einstein "), "Albert_Einstein")

    def test_reserved_characters_are_percent_encoded(self):
        """`/`, `?`, `#` and `%` can't add path segments, a query or a fragment."""
        self.assertEqual(_encode_article("AC/DC?a#b%"), "AC%2FDC%3Fa%23b%25")

    def test_traversal_attempt_stays_one_segment(self):
        """`../` sequences are encoded, so they can't climb out of the article segment."""
        self.assertEqual(_encode_article("../../admin"), "..%2F..%2Fadmin")

    def test_non_ascii_titles_are_utf8_encoded(self):
        """Titles such as `Café` are encoded as UTF-8."""
        self.assertEqual(_encode_article("Café"), "Caf%C3%A9")

    def test_empty_and_dot_segments_are_rejected(self):
        """httpx resolves `.` and `..` as directory steps, so they can't be encoded safely."""
        for title in ("", "   ", ".", ".."):
            with self.subTest(title=title), self.assertRaises(InvalidArticleTitleError):
                _encode_article(title)


class WikimediaClientTest(unittest.IsolatedAsyncioTestCase):
    """Requests and parsing, against a fake Wikimedia."""

    async def test_page_views_url_and_parsing(self):
        """Page views use the pageviews path with the dates as given (end inclusive)."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(200, json=views_payload("Albert_Einstein", {"20230701": 5})))
        rows = await wikimedia.client().get_page_views(**VIEWS_ARGS, start="20230701", end="20230731")
        self.assertEqual(
            wikimedia.paths,
            ["/api/rest_v1/metrics/pageviews/per-article/en.wikipedia.org/all-access/user/Albert_Einstein/daily/20230701/20230731"],
        )
        self.assertEqual([(row.timestamp, row.views) for row in rows], [("2023070100", 5)])

    async def test_page_edits_passes_dates_through_and_flattens_series(self):
        """The client doesn't shift `end`, and joins all result series into one list."""
        payload = edits_payload("Albert_Einstein", {"2023-07-01": 2}, {"2023-07-02": 3})
        wikimedia = FakeWikimedia(lambda request: httpx.Response(200, json=payload))
        rows = await wikimedia.client().get_page_edits(**EDITS_ARGS, start="20230701", end="20230801")
        self.assertEqual(
            wikimedia.paths,
            ["/api/rest_v1/metrics/edits/per-page/en.wikipedia.org/Albert_Einstein/all-editor-types/daily/20230701/20230801"],
        )
        self.assertEqual([(row.timestamp[:10], row.edits) for row in rows], [("2023-07-01", 2), ("2023-07-02", 3)])

    async def test_page_edits_rejects_empty_range_without_calling_wikimedia(self):
        """`start == end` is empty for edits; Wikimedia would wrongly return the rest of the month."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(200, json=edits_payload("x")))
        with self.assertRaises(EmptyEditsRangeError):
            await wikimedia.client().get_page_edits(**EDITS_ARGS, start="20230701", end="20230701")
        self.assertEqual(wikimedia.requests, [])

    async def test_invalid_title_is_rejected_before_any_request(self):
        """A `..` title never reaches Wikimedia."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(200))
        with self.assertRaises(InvalidArticleTitleError):
            await wikimedia.client().get_page_views(**{**VIEWS_ARGS, "article": ".."}, start="20230701", end="20230731")
        self.assertEqual(wikimedia.requests, [])

    async def test_error_statuses_raise(self):
        """Wikimedia errors surface as `HTTPStatusError` for the routes to map."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(404, json={}))
        with self.assertRaises(httpx.HTTPStatusError):
            await wikimedia.client().get_page_views(**VIEWS_ARGS, start="20230701", end="20230731")


class WikimediaClientCacheTest(unittest.IsolatedAsyncioTestCase):
    """The client reads from and fills the response cache."""

    async def test_second_identical_request_is_served_from_cache(self):
        """Only the first of two identical calls reaches Wikimedia, and both return the same rows."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(200, json=views_payload("A", {"20230701": 5})))
        client = wikimedia.client(response_cache(FakeRedis()))
        first = await client.get_page_views(**VIEWS_ARGS, start="20230701", end="20230731")
        second = await client.get_page_views(**VIEWS_ARGS, start="20230701", end="20230731")
        self.assertEqual(len(wikimedia.requests), 1)
        self.assertEqual(first, second)

    async def test_different_filters_are_cached_separately(self):
        """Each distinct URL is its own cache entry."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(200, json=views_payload("A", {})))
        client = wikimedia.client(response_cache(FakeRedis()))
        await client.get_page_views(**VIEWS_ARGS, start="20230701", end="20230731")
        await client.get_page_views(**{**VIEWS_ARGS, "access": "desktop"}, start="20230701", end="20230731")
        self.assertEqual(len(wikimedia.requests), 2)

    async def test_title_spellings_share_an_entry(self):
        """"Albert Einstein" and "Albert_Einstein" normalize to the same URL, so they share an entry."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(200, json=views_payload("A", {})))
        client = wikimedia.client(response_cache(FakeRedis()))
        await client.get_page_views(**VIEWS_ARGS, start="20230701", end="20230731")
        await client.get_page_views(**{**VIEWS_ARGS, "article": "Albert_Einstein"}, start="20230701", end="20230731")
        self.assertEqual(len(wikimedia.requests), 1)

    async def test_cached_no_data_404_still_raises(self):
        """A 404 is cached, and the cached copy raises just like the first."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(404, json={}))
        client = wikimedia.client(response_cache(FakeRedis()))
        for _ in range(2):
            with self.assertRaises(httpx.HTTPStatusError):
                await client.get_page_views(**VIEWS_ARGS, start="20230701", end="20230731")
        self.assertEqual(len(wikimedia.requests), 1)

    async def test_server_errors_are_retried_not_cached(self):
        """A 503 isn't cached, so the next call asks Wikimedia again."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(503))
        client = wikimedia.client(response_cache(FakeRedis()))
        for _ in range(2):
            with self.assertRaises(httpx.HTTPStatusError):
                await client.get_page_views(**VIEWS_ARGS, start="20230701", end="20230731")
        self.assertEqual(len(wikimedia.requests), 2)

    async def test_redis_down_falls_back_to_wikimedia(self):
        """With Redis failing, every call still succeeds from Wikimedia."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(200, json=views_payload("A", {"20230701": 5})))
        client = wikimedia.client(response_cache(FakeRedis(fail=True)))
        for _ in range(2):
            rows = await client.get_page_views(**VIEWS_ARGS, start="20230701", end="20230731")
            self.assertEqual(rows[0].views, 5)
        self.assertEqual(len(wikimedia.requests), 2)

    async def test_no_cache_always_calls_wikimedia(self):
        """Without a cache (no `REDIS_URL`), every call goes to Wikimedia."""
        wikimedia = FakeWikimedia(lambda request: httpx.Response(200, json=views_payload("A", {})))
        client = wikimedia.client(cache=None)
        for _ in range(2):
            await client.get_page_views(**VIEWS_ARGS, start="20230701", end="20230731")
        self.assertEqual(len(wikimedia.requests), 2)


if __name__ == "__main__":
    unittest.main()
