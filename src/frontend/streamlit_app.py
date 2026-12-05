"""Article intelligence dashboard: compare Wikipedia articles' reader interest and edits.

A thin client of the Wikipedia Intelligence API. Following guidelines/design.md, the
backend returns Wikimedia data as-is, and this app owns input normalization and
presentation: it snaps monthly ranges to whole months, sends `/page_edits` the day
after the chosen end date (that endpoint's `end` is exclusive), fills the periods
Wikimedia omits with zeros, and decides which API errors are worth retrying. The AI
analysis runs only on request, for the articles that loaded, and is cached.
"""

import os
from datetime import date, timedelta
from typing import Any

import httpx
import pandas as pd
import streamlit as st

API_URL = os.environ.get("API_URL", "http://localhost:8000").rstrip("/")

# Wikimedia's pageviews data starts here; edits data is older but can't be compared.
DATA_START = date(2015, 7, 1)
# The API's `/analyze` compares at most this many articles, so the dashboard does too.
MAX_ARTICLES = 5
# `/analyze` accepts at most this many article-days at daily granularity.
MAX_DAILY_ROWS = 732
# The API marks these statuses as safe to retry (see guidelines/design.md).
RETRYABLE_STATUSES = {502, 503, 504}

GRANULARITIES = {"daily": "Daily", "monthly": "Monthly"}
ACCESS_TYPES = {
    "all-access": "All platforms",
    "desktop": "Desktop",
    "mobile-web": "Mobile web",
    "mobile-app": "Mobile app",
}
VIEW_AGENTS = {
    "user": "Human readers",
    "all-agents": "All traffic",
    "spider": "Search engine crawlers",
    "automated": "Automated traffic",
}
EDITOR_TYPES = {
    "all-editor-types": "All editors",
    "user": "Registered editors",
    "anonymous": "Anonymous editors",
    "group-bot": "Bots (bot group)",
    "name-bot": "Bots (bot name)",
}
SIGNALS = {"views": "Page views", "edits": "Edits"}


class ApiError(Exception):
    """A failed API call, carrying what the dashboard needs to explain it."""

    def __init__(self, status: int | None, detail: str, retry_after: str | None = None):
        """Record the HTTP status (None when the API was unreachable) and its message."""
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        """Whether trying the same request again might succeed."""
        return self.status is None or self.status in RETRYABLE_STATUSES


@st.cache_resource
def api_client() -> httpx.Client:
    """One shared HTTP client for the API, reused across reruns and sessions."""
    return httpx.Client(base_url=API_URL, timeout=30.0)


def error_detail(response: httpx.Response) -> str:
    """The API's `detail` message, flattening FastAPI's list of validation errors."""
    try:
        detail = response.json().get("detail")
    except ValueError:
        return f"The API returned HTTP {response.status_code}."
    if isinstance(detail, list):
        return "; ".join(str(item.get("msg", item)) for item in detail)
    return str(detail)


def call_api(method: str, path: str, **kwargs: Any) -> Any:
    """Call the API and return its JSON. Failures raise `ApiError`."""
    try:
        response = api_client().request(method, path, **kwargs)
    except httpx.TimeoutException as error:
        raise ApiError(504, "The API did not respond in time.") from error
    except httpx.RequestError as error:
        raise ApiError(None, f"Could not reach the API at {API_URL}.") from error
    if response.is_error:
        raise ApiError(response.status_code, error_detail(response), response.headers.get("Retry-After"))
    return response.json()


@st.cache_data(ttl="1h", max_entries=500, show_spinner=False)
def fetch(path: str, params: dict[str, str]) -> list[dict[str, Any]]:
    """GET a metrics endpoint. Errors raise `ApiError` and are not cached."""
    return call_api("GET", path, params=params)


@st.cache_data(ttl="1h", max_entries=50, show_spinner=False)
def analyze(body: dict[str, Any]) -> dict[str, Any]:
    """
    POST to `/analyze`. Each distinct request reaches the LLM at most once an hour.

    The LLM can take a while to reason, so this allows more time than other calls.
    Errors raise `ApiError` and are not cached.
    """
    return call_api("POST", "/analyze", json=body, timeout=120.0)


def next_month(day: date) -> date:
    """The first day of the month after `day`."""
    return date(day.year + day.month // 12, day.month % 12 + 1, 1)


def periods(granularity: str, start: date, end: date) -> pd.DatetimeIndex:
    """Every period start between `start` and `end`, inclusive."""
    return pd.date_range(start, end, freq="D" if granularity == "daily" else "MS")


def load_article(article: str, granularity: str, start: date, end: date, access: str, agent: str, editors: str) -> tuple[pd.DataFrame, str | None]:
    """
    Page views and edits for one article, one row per period, zeros where Wikimedia had none.

    Returns the frame and an optional note for the user. Raises `ApiError` when the
    article's views can't be loaded.
    """
    dates = {"granularity": granularity, "start": start.isoformat()}
    views = fetch(
        "/page_views",
        {"article": article, **dates, "end": end.isoformat(), "access": access, "agent": agent},
    )
    note = None
    try:
        # /page_edits treats `end` as exclusive, so ask for the day after it.
        edits = fetch(
            "/page_edits",
            {"article": article, **dates, "end": (end + timedelta(days=1)).isoformat(), "agent": editors},
        )
    except ApiError as error:
        if error.status != 404:
            raise
        # Views show the title exists, so a 404 here means no edits in the range, or a
        # redirect title, whose edits are counted on its target article.
        edits, note = [], "No edits recorded in this range. If this title is a redirect, use the article it points to."

    frame = pd.DataFrame(index=periods(granularity, start, end))
    frame["views"] = pd.Series(
        {pd.Timestamp(item["timestamp"][:8]): item["views"] for item in views}, dtype="int64"
    )
    frame["edits"] = pd.Series(
        {pd.Timestamp(item["timestamp"][:10]): item["edits"] for item in edits}, dtype="int64"
    )
    return frame.fillna(0).astype("int64"), note


def growth(values: pd.Series) -> float | None:
    """Change in the mean per period, second half of the range versus the first half."""
    half = len(values) // 2
    if half == 0 or values.iloc[:half].mean() == 0:
        return None
    return values.iloc[-half:].mean() / values.iloc[:half].mean() - 1


def growth_delta(values: pd.Series) -> str | int | None:
    """`growth` as a metric delta: a signed percentage, or 0 for no change."""
    change = growth(values)
    if change is None:
        return None
    return 0 if round(change, 3) == 0 else f"{change:+.0%}"


def show_analysis(result: dict[str, Any], period_format: str) -> None:
    """Render an `/analyze` response: narrative, hypothesis, confidence, correlations and checked evidence."""
    st.markdown(result["narrative"])
    hypothesis, confidence = st.columns([4, 1], vertical_alignment="center")
    with hypothesis:
        if result["hypothesis"]:
            st.info(result["hypothesis"], title="Root-cause hypothesis", icon=":material/lightbulb:")
        else:
            st.info("The data doesn't point to a single cause.", title="No root-cause hypothesis", icon=":material/help:")
    confidence.metric(
        "Confidence",
        f"{result['confidence']:.0%}",
        help="How strongly the model thinks the data supports its hypothesis.",
    )

    if result["correlations"]:
        st.markdown("**How the articles move together**")
        st.dataframe(
            pd.DataFrame(
                {
                    "Articles": " · ".join(item["articles"]),
                    "Signal": SIGNALS[item["metric"]],
                    "Correlation": item["pearson"],
                }
                for item in result["correlations"]
            ),
            hide_index=True,
            column_config={
                "Correlation": st.column_config.NumberColumn(
                    format="%.2f",
                    help="Pearson correlation over every period in the range: 1 moves together, "
                    "0 unrelated, -1 opposite. Empty when a series never changes.",
                ),
            },
            alt="Correlation of page views and edits for each pair of articles",
        )

    st.markdown("**Evidence**")
    evidence = result["evidence"]
    if not evidence:
        st.caption("The model cited no evidence.")
    else:
        # A static table, so the observations wrap and show in full.
        st.table(
            pd.DataFrame(
                {
                    "Matches data": "Yes" if item["verified"] else "No",
                    "Article": item["article"],
                    "Signal": SIGNALS[item["metric"]],
                    "Period": date.fromisoformat(item["period"]).strftime(period_format),
                    "Value": f"{item['value']:,}",
                    "Observation": item["observation"],
                }
                for item in evidence
            ),
            hide_index=True,
            alt="The numbers the analysis rests on, each checked against the Wikimedia data",
        )
        unverified = sum(not item["verified"] for item in evidence)
        if unverified:
            st.warning(
                f"{unverified} of {len(evidence)} cited numbers don't match the Wikimedia data. "
                "Treat the claims that rest on them with caution.",
                icon=":material/report:",
            )
    st.caption(
        f"Written by {result['model']}. Correlations are computed from the data, "
        "and every cited number is checked against Wikimedia."
    )


st.set_page_config(
    page_title="Article intelligence dashboard",
    page_icon=":material/insights:",
    layout="wide",
)

st.title("Article intelligence", icon=":material/insights:", anchor=False)
st.caption("Compare reader interest and editing activity across Wikipedia articles.")

# --- Controls -------------------------------------------------------------------
yesterday = date.today() - timedelta(days=1)
with st.container(border=True):
    with st.container(horizontal=True, vertical_alignment="bottom"):
        articles = st.multiselect(
            "Articles",
            ["Albert Einstein", "Oppenheimer (film)", "J. Robert Oppenheimer", "Barbie (film)"],
            default=["Albert Einstein", "Oppenheimer (film)"],
            accept_new_options=True,
            max_selections=MAX_ARTICLES,
            help=f"Compare up to {MAX_ARTICLES} articles.",
            placeholder=f"Choose up to {MAX_ARTICLES} articles or type any Wikipedia title",
            key="articles",
            bind="query-params",
        )
        date_range = st.date_input(
            "Date range",
            value=(date(2023, 5, 1), date(2023, 10, 31)),
            min_value=DATA_START,
            max_value=yesterday,
            key="dates",
            bind="query-params",
            width=260,
        )
    with st.container(horizontal=True):
        granularity = st.selectbox(
            "Granularity", list(GRANULARITIES), format_func=GRANULARITIES.__getitem__, key="granularity", bind="query-params"
        )
        access = st.selectbox(
            "Platform", list(ACCESS_TYPES), format_func=ACCESS_TYPES.__getitem__, key="access", bind="query-params"
        )
        agent = st.selectbox(
            "Readers", list(VIEW_AGENTS), format_func=VIEW_AGENTS.__getitem__, key="agent", bind="query-params"
        )
        editors = st.selectbox(
            "Editors", list(EDITOR_TYPES), format_func=EDITOR_TYPES.__getitem__, key="editors", bind="query-params"
        )

if not articles:
    st.info("Choose one or more articles to analyze.", icon=":material/info:")
    st.stop()
if len(date_range) != 2:
    st.info("Pick an end date to complete the range.", icon=":material/date_range:")
    st.stop()

start, end = date_range
if granularity == "monthly":
    # Monthly data only lines up across both APIs for whole calendar months.
    start, end = start.replace(day=1), next_month(end) - timedelta(days=1)
    if end > yesterday:  # The current month isn't over yet, so leave it out.
        end = end.replace(day=1) - timedelta(days=1)
    if end < next_month(start) - timedelta(days=1):
        st.info("Monthly granularity needs a range that covers a whole month.", icon=":material/date_range:")
        st.stop()
    st.caption(f"Monthly view, covering whole months from {start:%B %Y} to {end:%B %Y}.")

# --- Data -----------------------------------------------------------------------
data: dict[str, pd.DataFrame] = {}
can_retry = False
with st.spinner("Loading Wikimedia data..."):
    for article in articles:
        try:
            frame, note = load_article(article, granularity, start, end, access, agent, editors)
        except ApiError as error:
            if error.retryable:
                can_retry = True
                wait = f" Wikimedia asks to wait {error.retry_after} seconds." if error.retry_after else ""
                st.error(f"{error.detail}{wait}", title=f"Couldn't load {article}", icon=":material/cloud_off:")
            else:
                st.warning(error.detail, title=f"Can't show {article}", icon=":material/search_off:")
            continue
        data[article] = frame
        if note:
            st.caption(f"{article}: {note}")

if can_retry:
    # Failed requests aren't cached, so a rerun asks the API again.
    st.button("Retry", icon=":material/refresh:")
if not data:
    st.stop()

# --- KPI cards ------------------------------------------------------------------
period_name = "day" if granularity == "daily" else "month"
with st.grid(min(len(data), 3), gap="medium"):
    for article, frame in data.items():
        with st.container(border=True, height="stretch"):
            st.markdown(f"**{article}**")
            with st.container(horizontal=True):
                st.metric(
                    SIGNALS["views"],
                    int(frame["views"].sum()),
                    growth_delta(frame["views"]),
                    format="compact",
                    chart_data=frame["views"],
                    help=f"Total page views. The change compares the average per {period_name} "
                    "in the second half of the range with the first half.",
                )
                st.metric(
                    SIGNALS["edits"],
                    int(frame["edits"].sum()),
                    growth_delta(frame["edits"]),
                    format="compact",
                    chart_data=frame["edits"],
                    chart_type="bar",
                    help=f"Total edits. The change compares the average per {period_name} "
                    "in the second half of the range with the first half.",
                )

# --- Trend chart ----------------------------------------------------------------
with st.container(border=True):
    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown("**Trend**")
        signal = st.selectbox(
            "Signal", list(SIGNALS), format_func=SIGNALS.__getitem__, key="signal", bind="query-params",
            label_visibility="collapsed", width=200,
        )
    trend = pd.DataFrame({article: frame[signal] for article, frame in data.items()})
    peak_article = trend.max().idxmax()
    peak_period = trend[peak_article].idxmax()
    st.echarts_chart(
        {
            "dataset": {"source": trend.rename_axis("Period").reset_index()},
            "legend": {"type": "scroll"},
            "tooltip": {"trigger": "axis", "valueFormatter": "%,d"},
            # ECharts labels months without the year by default; always show it.
            "xAxis": {
                "type": "time",
                "axisLabel": {
                    "formatter": {"year": "{yyyy}", "month": "{MMM} {yyyy}", "day": "{MMM} {d}, {yyyy}"},
                },
            },
            "yAxis": {"type": "value"},
            "dataZoom": [{"type": "inside"}, {"type": "slider"}],
            "series": [
                {"type": "line", "name": article, "encode": {"x": "Period", "y": article}, "showSymbol": False}
                for article in trend.columns
            ],
        },
        height=380,
        alt=f"{SIGNALS[signal]} per {period_name}; highest for {peak_article} "
        f"on {peak_period:%Y-%m-%d} at {trend[peak_article].max():,}",
    )

# --- AI analysis ----------------------------------------------------------------
period_format = "%Y-%m-%d" if granularity == "daily" else "%b %Y"
# Only the articles that loaded, so a bad title can't fail the analysis.
analysis_request = {
    "articles": list(data),
    "granularity": granularity,
    "start": start.isoformat(),
    "end": end.isoformat(),
    "access": access,
    "agent": agent,
    "editor_type": editors,
}
too_large = granularity == "daily" and len(data) * ((end - start).days + 1) > MAX_DAILY_ROWS
with st.container(border=True):
    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown("**AI analysis**")
        run = st.button(
            "Analyze",
            icon=":material/auto_awesome:",
            disabled=too_large,
            help="Ask the LLM what stands out in this data, and why.",
        )
    if too_large:
        st.caption(
            f"Daily analysis covers at most {MAX_DAILY_ROWS} article-days. "
            "Shorten the range, compare fewer articles, or switch to monthly."
        )
    if run:
        with st.spinner("Analyzing... this can take up to a minute."):
            try:
                st.session_state.analysis = (analysis_request, analyze(analysis_request))
            except ApiError as error:
                st.session_state.analysis = None
                if error.retryable:
                    wait = f" Try again in {error.retry_after} seconds." if error.retry_after else ""
                    st.error(f"{error.detail}{wait}", title="Analysis failed", icon=":material/cloud_off:")
                else:
                    st.warning(error.detail, title="Can't analyze this selection", icon=":material/block:")
    stored = st.session_state.get("analysis")
    if stored and stored[0] == analysis_request:
        show_analysis(stored[1], period_format)
    elif not run:
        st.caption(
            "Get a short narrative of what stands out, a root-cause hypothesis with a confidence "
            "score, and the numbers behind it. Runs only when you click Analyze."
        )
