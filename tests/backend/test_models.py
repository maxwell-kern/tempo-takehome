"""Validation and serialization rules of the pydantic models."""

import unittest
from datetime import date

from pydantic import ValidationError

from backend.models.analysis import MAX_ARTICLES, MAX_DAILY_ROWS, AnalysisRequest
from backend.models.filters import FilterParams
from backend.models.metrics import PageEdit, PageViews


class FilterParamsTest(unittest.TestCase):
    """Date range and granularity rules shared by every metrics query."""

    def test_dates_serialize_as_wikimedia_path_segments(self):
        """Dates are sent to Wikimedia as `YYYYMMDD`."""
        params = FilterParams(start=date(2023, 5, 1), end=date(2023, 10, 31))
        self.assertEqual(params.model_dump(), {"granularity": "monthly", "start": "20230501", "end": "20231031"})

    def test_start_after_end_is_rejected(self):
        """A range that runs backwards is invalid."""
        with self.assertRaises(ValidationError):
            FilterParams(start=date(2023, 5, 2), end=date(2023, 5, 1))

    def test_single_day_range_is_allowed(self):
        """`start == end` is a valid one-day range for page views."""
        FilterParams(granularity="daily", start=date(2023, 5, 1), end=date(2023, 5, 1))

    def test_unknown_granularity_is_rejected(self):
        """Only Wikimedia's daily and monthly granularities are accepted."""
        with self.assertRaises(ValidationError):
            FilterParams.model_validate({"granularity": "hourly", "start": "2023-05-01", "end": "2023-05-02"})


class AnalysisRequestTest(unittest.TestCase):
    """The limits that keep an `/analyze` request valid and its prompt bounded."""

    def request(self, **overrides) -> AnalysisRequest:
        """A valid request, changed by `overrides`."""
        fields = {"articles": ["A", "B"], "granularity": "daily", "start": date(2023, 1, 1), "end": date(2023, 1, 31)}
        return AnalysisRequest.model_validate({**fields, **overrides})

    def test_defaults_match_the_dashboard(self):
        """Unspecified filters default to all platforms, all agents and all editors."""
        request = self.request()
        self.assertEqual((request.access, request.agent, request.editor_type), ("all-access", "all-agents", "all-editor-types"))

    def test_needs_at_least_one_article(self):
        """An empty article list is rejected."""
        with self.assertRaises(ValidationError):
            self.request(articles=[])

    def test_allows_up_to_the_article_limit(self):
        """Exactly `MAX_ARTICLES` articles are accepted, one more is rejected."""
        self.request(articles=[str(n) for n in range(MAX_ARTICLES)])
        with self.assertRaises(ValidationError):
            self.request(articles=[str(n) for n in range(MAX_ARTICLES + 1)])

    def test_duplicate_articles_are_rejected(self):
        """Comparing an article with itself is rejected."""
        with self.assertRaises(ValidationError):
            self.request(articles=["A", "A"])

    def test_empty_and_overlong_titles_are_rejected(self):
        """Each title must be 1 to 255 characters."""
        for title in ("", "x" * 256):
            with self.subTest(length=len(title)), self.assertRaises(ValidationError):
                self.request(articles=[title])

    def test_daily_rows_limit_is_inclusive(self):
        """Articles × days may equal `MAX_DAILY_ROWS` but not exceed it."""
        self.assertEqual(MAX_DAILY_ROWS, 732)
        self.request(articles=["A", "B"], start=date(2023, 1, 1), end=date(2023, 12, 31))  # 2 × 365
        self.request(articles=["A", "B"], start=date(2024, 1, 1), end=date(2024, 12, 31))  # 2 × 366 = 732
        with self.assertRaises(ValidationError):
            self.request(articles=["A", "B", "C"], start=date(2023, 1, 1), end=date(2023, 12, 31))

    def test_monthly_has_no_rows_limit(self):
        """Monthly granularity can cover Wikimedia's full history for five articles."""
        self.request(articles=list("ABCDE"), granularity="monthly", start=date(2015, 7, 1), end=date(2026, 11, 30))

    def test_start_after_end_is_rejected(self):
        """The shared date rule still applies."""
        with self.assertRaises(ValidationError):
            self.request(start=date(2023, 2, 1), end=date(2023, 1, 1))


class PeriodTest(unittest.TestCase):
    """Both Wikimedia timestamp formats parse to the period's first day."""

    def test_page_views_timestamp(self):
        """Pageviews timestamps look like `2023072100`."""
        row = PageViews(project="p", article="a", granularity="daily", timestamp="2023072100", access="x", agent="y", views=1)
        self.assertEqual(row.period, date(2023, 7, 21))

    def test_page_edit_timestamp(self):
        """Edits timestamps look like `2023-07-21T00:00:00.000Z`."""
        self.assertEqual(PageEdit(timestamp="2023-07-21T00:00:00.000Z", edits=1).period, date(2023, 7, 21))


if __name__ == "__main__":
    unittest.main()
