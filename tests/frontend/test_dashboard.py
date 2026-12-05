"""The dashboard's input normalization, error handling and AI analysis section."""

import unittest
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
import streamlit as st
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).parents[2] / "src" / "frontend" / "streamlit_app.py")
DEFAULT_ARTICLES = ["Albert Einstein", "Oppenheimer (film)"]

ANALYSIS: dict[str, Any] = {
    "articles": DEFAULT_ARTICLES,
    "granularity": "daily",
    "start": "2023-05-01",
    "end": "2023-10-31",
    "model": "fake-model",
    "narrative": "Both articles spiked in July.",
    "hypothesis": "The film's release.",
    "confidence": 0.8,
    "correlations": [{"articles": DEFAULT_ARTICLES, "metric": "views", "pearson": 0.91}],
    "evidence": [
        {
            "article": "Albert Einstein",
            "metric": "views",
            "period": "2023-07-21",
            "value": 1429519,
            "observation": "A long observation that must be shown in full, however many words it takes to explain the spike.",
            "verified": True,
        },
        {"article": "Oppenheimer (film)", "metric": "edits", "period": "2023-07-21", "value": 5, "observation": "o", "verified": False},
    ],
}


class FakeApi:
    """
    Stands in for the Wikipedia Intelligence API by replacing `httpx.Client.request`.

    Each article has views and edits keyed by ISO date. `fail` makes one endpoint fail
    for one article (or for `/analyze`), with a status or a network exception.
    """

    def __init__(self):
        """Serve a few days of data for the default articles."""
        self.views = {"Albert Einstein": {"2023-05-01": 100, "2023-05-02": 50}, "Oppenheimer (film)": {"2023-05-01": 7}}
        self.edits = {"Albert Einstein": {"2023-05-02": 3}, "Oppenheimer (film)": {"2023-05-01": 1}}
        self.analysis: dict[str, Any] = ANALYSIS
        self.failures: dict[tuple[str, str | None], int | Exception | httpx.Response] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def fail(self, path: str, article: str | None, error: int | Exception | httpx.Response) -> None:
        """Make `path` fail for `article` with an HTTP status, a given response or an exception."""
        self.failures[(path, article)] = error

    def calls_to(self, path: str) -> list[dict[str, Any]]:
        """The params or body of every call to `path`."""
        return [body for called, body in self.calls if called == path]

    def __call__(self, client: httpx.Client, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Answer one API call."""
        body = kwargs.get("params") or kwargs.get("json") or {}
        self.calls.append((url, body))
        failure = self.failures.get((url, body.get("article")))
        if isinstance(failure, Exception):
            raise failure
        if isinstance(failure, httpx.Response):
            return failure
        request = httpx.Request(method, f"http://api.test{url}")
        if failure is not None:
            headers = {"Retry-After": "30"} if failure == 503 else {}
            return httpx.Response(failure, json={"detail": f"failed with {failure}"}, headers=headers, request=request)
        if url == "/page_views":
            rows = self.views.get(body["article"], {"2023-05-01": 1})
            payload: Any = [{"timestamp": day.replace("-", "") + "00", "views": views} for day, views in rows.items()]
        elif url == "/page_edits":
            rows = self.edits.get(body["article"], {})
            if not rows:
                return httpx.Response(404, json={"detail": "No edits found."}, request=request)
            payload = [{"timestamp": f"{day}T00:00:00.000Z", "edits": edits} for day, edits in rows.items()]
        else:
            payload = self.analysis
        return httpx.Response(200, json=payload, request=request)


class DashboardTestCase(unittest.TestCase):
    """Runs the dashboard against a fresh `FakeApi` with empty caches."""

    def setUp(self):
        """Patch the HTTP client and clear Streamlit's caches between tests."""
        self.api = FakeApi()
        patcher = mock.patch.object(httpx.Client, "request", autospec=True, side_effect=self.api)
        patcher.start()
        self.addCleanup(patcher.stop)
        st.cache_data.clear()
        st.cache_resource.clear()
        self.app = AppTest.from_file(APP, default_timeout=30)

    def run_app(self) -> AppTest:
        """Run the script and fail on any uncaught exception."""
        self.app.run()
        self.assertEqual([error.message for error in self.app.exception], [])
        return self.app

    def texts(self, element: str) -> list[str]:
        """The text of every element of one type, such as `"warning"` or `"caption"`."""
        return [item.value for item in getattr(self.app, element)]

    def button(self, label: str):
        """The button with `label`, or None."""
        return next((button for button in self.app.button if button.label == label), None)

    def load(self) -> None:
        """Run once so the widgets exist, then forget the calls that run made."""
        self.run_app()
        self.api.calls.clear()

    def reset(self) -> None:
        """A fresh app, fake data and caches, for tests that loop over cases."""
        self.api.failures.clear()
        self.api.calls.clear()
        st.cache_data.clear()
        self.app = AppTest.from_file(APP, default_timeout=30)

    def set_dates(self, start: date, end: date | None = None) -> None:
        """Pick a date range; with no `end`, only the start date is picked."""
        self.app.date_input(key="dates").set_value((start, end) if end else (start,))


class LoadingTest(DashboardTestCase):
    """What the dashboard asks the API for, and how it fills the gaps."""

    def test_default_view_loads_both_articles(self):
        """Both default articles get page views and edits for May to October 2023."""
        self.run_app()
        self.assertEqual([call["article"] for call in self.api.calls_to("/page_views")], DEFAULT_ARTICLES)
        self.assertEqual(len(self.api.calls_to("/page_edits")), 2)

    def test_edits_end_date_is_the_day_after(self):
        """`/page_edits` gets the day after the chosen end date; `/page_views` gets the end date."""
        self.run_app()
        self.assertEqual(self.api.calls_to("/page_views")[0]["end"], "2023-10-31")
        self.assertEqual(self.api.calls_to("/page_edits")[0]["end"], "2023-11-01")

    def test_missing_periods_count_as_zero(self):
        """Totals add the returned periods; the omitted ones add nothing."""
        self.run_app()
        views, edits = self.app.metric[0], self.app.metric[1]
        self.assertEqual((views.label, views.value), ("Page views", "150"))
        self.assertEqual((edits.label, edits.value), ("Edits", "3"))

    def test_edits_404_with_views_means_no_edits(self):
        """An article whose edits 404 still loads, with zero edits and a note."""
        self.api.edits["Albert Einstein"] = {}
        self.run_app()
        self.assertIn(
            "Albert Einstein: No edits recorded in this range. If this title is a redirect, use the article it points to.",
            self.texts("caption"),
        )
        self.assertEqual(self.app.metric[1].value, "0")
        self.assertEqual(self.texts("warning") + self.texts("error"), [])

    def test_responses_are_cached_between_reruns(self):
        """Changing only the charted signal doesn't call the API again."""
        self.run_app()
        calls = len(self.api.calls)
        self.app.selectbox(key="signal").set_value("edits")
        self.run_app()
        self.assertEqual(len(self.api.calls), calls)


class InputTest(DashboardTestCase):
    """Input normalization and incomplete input."""

    def test_monthly_range_snaps_to_whole_months(self):
        """A mid-month range widens to whole months, and edits get the first of the next month."""
        self.load()
        self.app.selectbox(key="granularity").set_value("monthly")
        self.set_dates(date(2023, 5, 15), date(2023, 10, 10))
        self.run_app()
        views = self.api.calls_to("/page_views")[0]
        self.assertEqual((views["start"], views["end"]), ("2023-05-01", "2023-10-31"))
        self.assertEqual(self.api.calls_to("/page_edits")[0]["end"], "2023-11-01")
        self.assertIn("Monthly view, covering whole months from May 2023 to October 2023.", self.texts("caption"))

    def test_monthly_range_leaves_out_the_current_month(self):
        """The current month isn't over, so a monthly range ends with last month."""
        last_month_end = date.today().replace(day=1) - timedelta(days=1)
        self.load()
        self.app.selectbox(key="granularity").set_value("monthly")
        self.set_dates(last_month_end.replace(day=1), date.today() - timedelta(days=1))
        self.run_app()
        self.assertEqual(self.api.calls_to("/page_views")[0]["end"], last_month_end.isoformat())

    def test_monthly_range_inside_the_current_month_is_refused(self):
        """A range with no finished month asks for a longer one instead of calling the API."""
        if date.today().day == 1:
            self.skipTest("On the 1st, every selectable date is in a finished month.")
        self.load()
        self.app.selectbox(key="granularity").set_value("monthly")
        self.set_dates(date.today().replace(day=1), date.today() - timedelta(days=1))
        self.run_app()
        self.assertIn("Monthly granularity needs a range that covers a whole month.", self.texts("info"))
        self.assertEqual(self.api.calls, [])

    def test_no_articles(self):
        """With no articles chosen, the dashboard asks for one and calls nothing."""
        self.load()
        self.app.multiselect(key="articles").set_value([])
        self.run_app()
        self.assertIn("Choose one or more articles to analyze.", self.texts("info"))
        self.assertEqual(self.api.calls, [])

    def test_incomplete_date_range(self):
        """With only a start date picked, the dashboard waits for the end date."""
        self.load()
        self.set_dates(date(2023, 5, 1))
        self.run_app()
        self.assertIn("Pick an end date to complete the range.", self.texts("info"))
        self.assertEqual(self.api.calls, [])

    def test_article_limit(self):
        """At most five articles: a shared link with six keeps the first five."""
        six = [*DEFAULT_ARTICLES, "Barbie (film)", "J. Robert Oppenheimer", "Physics", "Chemistry"]
        self.app.query_params["articles"] = six
        self.run_app()
        self.assertEqual(self.app.multiselect(key="articles").value, six[:5])
        self.assertEqual(len(self.api.calls_to("/page_views")), 5)


class GrowthTest(DashboardTestCase):
    """The change figure on each card: second-half average versus first-half average."""

    def test_growth_deltas(self):
        """Doubling shows +100%, no change shows 0, and a zero first half shows no figure."""
        self.api.views = {"Albert Einstein": {"2023-05-01": 10, "2023-05-02": 10, "2023-05-03": 20, "2023-05-04": 20},
                          "Oppenheimer (film)": {"2023-05-01": 5, "2023-05-02": 5, "2023-05-03": 5, "2023-05-04": 5}}
        self.api.edits = {"Albert Einstein": {"2023-05-04": 2}, "Oppenheimer (film)": {"2023-05-01": 1}}
        self.load()
        self.set_dates(date(2023, 5, 1), date(2023, 5, 4))
        self.run_app()
        deltas = [metric.delta for metric in self.app.metric]
        self.assertEqual(deltas, ["+100%", "", "0", "-100%"])  # AppTest reports no delta as ""

    def test_single_period_has_no_growth(self):
        """One day can't be split into halves."""
        self.load()
        self.set_dates(date(2023, 5, 1), date(2023, 5, 1))
        self.run_app()
        self.assertEqual([metric.delta for metric in self.app.metric], ["", "", "", ""])


class ErrorTest(DashboardTestCase):
    """API errors are shown per article, and only retryable ones offer a retry."""

    def test_not_found_is_a_warning_without_retry(self):
        """A 404 for page views warns about that article; the other still loads."""
        self.api.fail("/page_views", "Albert Einstein", 404)
        self.run_app()
        self.assertEqual(self.texts("warning"), ["failed with 404"])
        self.assertIsNone(self.button("Retry"))
        self.assertEqual(len(self.app.metric), 2)

    def test_rate_limit_shows_wait_and_retry(self):
        """A 503 is an error with the Retry-After wait and a Retry button."""
        self.api.fail("/page_views", "Albert Einstein", 503)
        self.run_app()
        self.assertEqual(self.texts("error"), ["failed with 503 Wikimedia asks to wait 30 seconds."])
        self.assertIsNotNone(self.button("Retry"))

    def test_retryable_failures(self):
        """502, 504, timeouts, an unreachable API and edits failures all offer a retry."""
        cases = {
            "bad gateway": ("/page_views", 502, "failed with 502"),
            "gateway timeout": ("/page_views", 504, "failed with 504"),
            "client timeout": ("/page_views", httpx.ReadTimeout("slow"), "The API did not respond in time."),
            "unreachable": ("/page_views", httpx.ConnectError("refused"), "Could not reach the API at"),
            "edits failure": ("/page_edits", 502, "failed with 502"),
        }
        for name, (path, error, message) in cases.items():
            with self.subTest(name):
                self.reset()
                self.api.fail(path, "Albert Einstein", error)
                self.run_app()
                self.assertEqual(len(self.texts("error")), 1)
                self.assertTrue(self.texts("error")[0].startswith(message))
                self.assertIsNotNone(self.button("Retry"))

    def test_validation_errors_are_flattened(self):
        """A 422 list of messages is shown as one line."""
        self.api.fail("/page_views", "Albert Einstein", httpx.Response(422, json={"detail": [{"msg": "first"}, {"msg": "second"}]}))
        self.run_app()
        self.assertIn("first; second", self.texts("warning"))

    def test_failures_are_not_cached(self):
        """After a failure, Retry asks the API again and recovers."""
        self.api.fail("/page_views", "Albert Einstein", 503)
        self.run_app()
        self.api.failures.clear()
        self.button("Retry").click()
        self.run_app()
        self.assertEqual(self.texts("error"), [])
        self.assertEqual(len(self.app.metric), 4)


class AnalysisTest(DashboardTestCase):
    """The AI analysis section."""

    def analyze(self) -> AppTest:
        """Load the dashboard, then click Analyze."""
        self.run_app()
        self.button("Analyze").click()
        return self.run_app()

    def test_nothing_is_sent_until_analyze_is_clicked(self):
        """Loading the dashboard never calls the LLM."""
        self.run_app()
        self.assertEqual(self.api.calls_to("/analyze"), [])

    def test_sends_the_loaded_selection_with_an_inclusive_end(self):
        """The request has the chosen range (end not shifted) and every filter."""
        self.analyze()
        self.assertEqual(self.api.calls_to("/analyze"), [{
            "articles": DEFAULT_ARTICLES, "granularity": "daily", "start": "2023-05-01", "end": "2023-10-31",
            "access": "all-access", "agent": "user", "editor_type": "all-editor-types",
        }])

    def test_only_loaded_articles_are_sent(self):
        """An article that failed to load is left out of the analysis."""
        self.api.fail("/page_views", "Oppenheimer (film)", 404)
        self.analyze()
        self.assertEqual(self.api.calls_to("/analyze")[0]["articles"], ["Albert Einstein"])

    def test_renders_the_analysis(self):
        """Narrative, hypothesis, confidence, correlations and evidence are shown in full."""
        self.analyze()
        self.assertIn("Both articles spiked in July.", [item.value for item in self.app.markdown])
        self.assertEqual(self.texts("info"), ["The film's release."])
        self.assertEqual(self.app.metric[-1].value, "80%")
        self.assertEqual(len(self.app.dataframe), 1)
        evidence = self.app.table[0].value
        self.assertEqual(list(evidence["Matches data"]), ["Yes", "No"])
        self.assertEqual(list(evidence["Value"]), ["1,429,519", "5"])
        self.assertEqual(list(evidence["Period"]), ["2023-07-21", "2023-07-21"])
        self.assertEqual(evidence["Observation"][0], ANALYSIS["evidence"][0]["observation"])
        self.assertIn("1 of 2 cited numbers don't match the Wikimedia data.", self.texts("warning")[0])

    def test_no_hypothesis_no_evidence_no_correlations(self):
        """A sparse analysis says so instead of showing empty tables."""
        self.api.analysis = {**ANALYSIS, "hypothesis": None, "evidence": [], "correlations": []}
        self.analyze()
        self.assertEqual(self.texts("info"), ["The data doesn't point to a single cause."])
        self.assertIn("The model cited no evidence.", self.texts("caption"))
        self.assertEqual((len(self.app.dataframe), len(self.app.table)), (0, 0))

    def test_monthly_evidence_periods_show_month_and_year(self):
        """Monthly periods read like "Jul 2023"."""
        self.load()
        self.app.selectbox(key="granularity").set_value("monthly")
        self.analyze()
        self.assertEqual(list(self.app.table[0].value["Period"]), ["Jul 2023", "Jul 2023"])

    def test_analysis_survives_reruns_but_not_selection_changes(self):
        """Switching the charted signal keeps the analysis; changing a filter clears it."""
        self.analyze()
        self.app.selectbox(key="signal").set_value("edits")
        self.run_app()
        self.assertEqual(len(self.app.table), 1)
        self.app.selectbox(key="access").set_value("desktop")
        self.run_app()
        self.assertEqual(len(self.app.table), 0)
        self.assertEqual(len(self.api.calls_to("/analyze")), 1)

    def test_repeat_analysis_is_cached(self):
        """Clicking Analyze again for the same selection doesn't call the LLM again."""
        self.analyze()
        self.button("Analyze").click()
        self.run_app()
        self.assertEqual(len(self.api.calls_to("/analyze")), 1)

    def test_retryable_failure_is_an_error(self):
        """An LLM rate limit shows an error with the wait, and no stale analysis."""
        self.api.fail("/analyze", None, 503)
        self.analyze()
        self.assertEqual(self.texts("error"), ["failed with 503 Try again in 30 seconds."])
        self.assertEqual(len(self.app.table), 0)

    def test_rejected_request_is_a_warning(self):
        """A 422 from `/analyze` is a warning: the selection needs to change."""
        self.api.fail("/analyze", None, 422)
        self.analyze()
        self.assertEqual(self.texts("warning"), ["failed with 422"])

    def test_too_large_daily_selection_disables_analyze(self):
        """Five articles over 184 days is more than 732 article-days."""
        self.load()
        self.app.multiselect(key="articles").set_value([*DEFAULT_ARTICLES, "Barbie (film)", "Physics", "Chemistry"])
        self.run_app()
        self.assertTrue(self.button("Analyze").disabled)
        self.assertTrue(any("at most 732 article-days" in text for text in self.texts("caption")))


if __name__ == "__main__":
    unittest.main()
