"""`/page_views` and `/page_edits`: input validation and the upstream error contract."""

import unittest
from collections.abc import Callable

import httpx

from tests.backend.fakes import edits_payload, views_payload
from tests.backend.route_test_case import RouteTestCase

VIEWS = {"article": "Albert Einstein", "granularity": "daily", "start": "2023-07-01", "end": "2023-07-31"}
EDITS = {**VIEWS, "end": "2023-08-01"}


def raise_error(error: Exception) -> Callable[[httpx.Request], httpx.Response]:
    """A responder that fails with `error`, as the network would."""
    def respond(request: httpx.Request) -> httpx.Response:
        raise error
    return respond


class PageViewsTest(RouteTestCase):
    """`/page_views` success, validation and error mapping."""

    def test_returns_wikimedia_rows(self):
        """The rows Wikimedia sends come back unchanged, with the dates passed through."""
        wikimedia = self.serve(lambda request: httpx.Response(200, json=views_payload("Albert_Einstein", {"20230701": 7})))
        response = self.client.get("/page_views", params=VIEWS)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["views"] for row in response.json()], [7])
        self.assertTrue(wikimedia.paths[0].endswith("/Albert_Einstein/daily/20230701/20230731"))

    def test_invalid_input_is_rejected_before_wikimedia(self):
        """Bad titles, unknown filter values and backwards ranges are 422s with no upstream call."""
        wikimedia = self.serve(lambda request: httpx.Response(200, json=views_payload("x", {})))
        cases = {
            "dot title": {**VIEWS, "article": "."},
            "dot-dot title": {**VIEWS, "article": ".."},
            "blank title": {**VIEWS, "article": "   "},
            "empty title": {**VIEWS, "article": ""},
            "overlong title": {**VIEWS, "article": "x" * 256},
            "missing title": {key: value for key, value in VIEWS.items() if key != "article"},
            "unknown access": {**VIEWS, "access": "tablet"},
            "unknown agent": {**VIEWS, "agent": "robot"},
            "unknown granularity": {**VIEWS, "granularity": "hourly"},
            "end before start": {**VIEWS, "start": "2023-07-31", "end": "2023-07-01"},
            "bad date": {**VIEWS, "start": "2023-13-01"},
        }
        for name, params in cases.items():
            with self.subTest(name):
                self.assertEqual(self.client.get("/page_views", params=params).status_code, 422)
        self.assertEqual(wikimedia.requests, [])

    def test_single_day_is_valid(self):
        """`start == end` asks Wikimedia for one day."""
        self.serve(lambda request: httpx.Response(200, json=views_payload("x", {"20230701": 1})))
        self.assertEqual(self.client.get("/page_views", params={**VIEWS, "end": "2023-07-01"}).status_code, 200)

    def test_no_data_is_404_naming_the_article(self):
        """Wikimedia's 404 stays a 404, not an empty list, and says which article."""
        self.serve(lambda request: httpx.Response(404, json={}))
        response = self.client.get("/page_views", params=VIEWS)
        self.assertEqual(response.status_code, 404)
        self.assertIn("'Albert Einstein'", response.json()["detail"])

    def test_wikimedia_400_keeps_its_reason(self):
        """A query Wikimedia rejects is a 400 carrying Wikimedia's explanation."""
        self.serve(lambda request: httpx.Response(400, json={"detail": "no full months found in specified date range"}))
        response = self.client.get("/page_views", params={**VIEWS, "granularity": "monthly"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("no full months", response.json()["detail"])

    def test_wikimedia_400_without_a_reason(self):
        """A 400 with an unreadable body still gets a generic explanation."""
        self.serve(lambda request: httpx.Response(400, text="<html>bad</html>"))
        response = self.client.get("/page_views", params=VIEWS)
        self.assertEqual(response.status_code, 400)
        self.assertIn("invalid query", response.json()["detail"])

    def test_rate_limit_becomes_503_with_retry_after(self):
        """A Wikimedia 429 is our 503, passing on `Retry-After` when present."""
        self.serve(lambda request: httpx.Response(429, headers={"Retry-After": "30"}))
        response = self.client.get("/page_views", params=VIEWS)
        self.assertEqual((response.status_code, response.headers.get("Retry-After")), (503, "30"))

        self.serve(lambda request: httpx.Response(429))
        response = self.client.get("/page_views", params=VIEWS)
        self.assertEqual((response.status_code, response.headers.get("Retry-After")), (503, None))

    def test_upstream_failures_map_to_retryable_statuses(self):
        """Server errors, network failures, timeouts and malformed payloads are 502 or 504."""
        cases = {
            "server error": (lambda request: httpx.Response(500), 502),
            "unexpected status": (lambda request: httpx.Response(418), 502),
            "unreachable": (raise_error(httpx.ConnectError("refused")), 502),
            "timeout": (raise_error(httpx.ReadTimeout("slow")), 504),
            "not JSON": (lambda request: httpx.Response(200, text="<html>"), 502),
            "wrong shape": (lambda request: httpx.Response(200, json={"items": [{"views": "many"}]}), 502),
        }
        for name, (respond, status) in cases.items():
            with self.subTest(name):
                self.serve(respond)
                self.assertEqual(self.client.get("/page_views", params=VIEWS).status_code, status)


class PageEditsTest(RouteTestCase):
    """`/page_edits` behaviour that differs from `/page_views`."""

    def test_returns_flattened_edits_with_dates_passed_through(self):
        """Edits come back as one list, and `end` is not shifted by the backend."""
        wikimedia = self.serve(lambda request: httpx.Response(200, json=edits_payload("x", {"2023-07-01": 3})))
        response = self.client.get("/page_edits", params=EDITS)
        self.assertEqual(response.json(), [{"timestamp": "2023-07-01T00:00:00.000Z", "edits": 3}])
        self.assertTrue(wikimedia.paths[0].endswith("/daily/20230701/20230801"))

    def test_empty_range_is_422(self):
        """`start == end` is an empty range for edits and never reaches Wikimedia."""
        wikimedia = self.serve(lambda request: httpx.Response(200, json=edits_payload("x")))
        response = self.client.get("/page_edits", params={**EDITS, "end": "2023-07-01"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(wikimedia.requests, [])

    def test_unknown_editor_type_is_422(self):
        """Only Wikimedia's editor types are accepted."""
        self.serve(lambda request: httpx.Response(200, json=edits_payload("x")))
        self.assertEqual(self.client.get("/page_edits", params={**EDITS, "agent": "robot"}).status_code, 422)

    def test_no_edits_is_404(self):
        """A range with no edits is a 404, like page views."""
        self.serve(lambda request: httpx.Response(404, json={}))
        self.assertEqual(self.client.get("/page_edits", params=EDITS).status_code, 404)


if __name__ == "__main__":
    unittest.main()
