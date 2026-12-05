import asyncio
import json
import logging
import statistics
from datetime import date, timedelta
from itertools import combinations

import httpx
from fastapi import APIRouter, status

from backend.api.dependencies import OpenAIClientDep, WikimediaClientDep
from backend.api.errors import llm_errors, wikimedia_error_responses, wikimedia_errors
from backend.clients.wikimedia import WikimediaClient
from backend.models.analysis import Analysis, AnalysisRequest, Correlation, Metric, VerifiedEvidence


logger = logging.getLogger(__name__)

router = APIRouter(tags=["LLM"])

# One article's data: metric -> period -> count. Periods with no activity are absent.
ArticleSeries = dict[Metric, dict[date, int]]


async def _fetch_article(client: WikimediaClient, request: AnalysisRequest, article: str) -> ArticleSeries:
    """
    Fetch one article's page views and edits over the request's inclusive range, concurrently.

    The edits API's `end` is exclusive, so the day after `end` is sent. Once the page
    views show the title exists, an edits 404 is treated as no edits; it can also mean
    the title is a redirect, which this can't detect (see guidelines/notes.md). A page
    views 404 fails the whole analysis, naming the article.
    """
    start = request.start.strftime("%Y%m%d")

    async def views() -> dict[date, int]:
        """Page views keyed by period."""
        with wikimedia_errors(
            "page views",
            article,
            request,
            no_data_hint="Check the article title, or choose dates between 2015-07-01 and yesterday.",
        ):
            rows = await client.get_page_views(
                article=article,
                access=request.access,
                agent=request.agent,
                granularity=request.granularity,
                start=start,
                end=request.end.strftime("%Y%m%d"),
            )
        return {row.period: row.views for row in rows}

    async def edits() -> dict[date, int]:
        """Edits keyed by period, empty when Wikimedia has none."""
        with wikimedia_errors("edits", article, request, no_data_hint=""):
            try:
                rows = await client.get_page_edits(
                    article=article,
                    agent=request.editor_type,
                    granularity=request.granularity,
                    start=start,
                    end=(request.end + timedelta(days=1)).strftime("%Y%m%d"),
                )
            except httpx.HTTPStatusError as error:
                if error.response.status_code != status.HTTP_404_NOT_FOUND:
                    raise
                logger.info("No edits for %r in range; analyzing with zero edits", article)
                return {}
        return {row.period: row.edits for row in rows}

    page_views, page_edits = await asyncio.gather(views(), edits())
    return {"views": page_views, "edits": page_edits}


def _periods(request: AnalysisRequest) -> list[date]:
    """Every period in the range: each day, or the first day of each month."""
    if request.granularity == "daily":
        return [request.start + timedelta(days=offset) for offset in range((request.end - request.start).days + 1)]
    months, month = [], request.start.replace(day=1)
    while month <= request.end:
        months.append(month)
        month = (month + timedelta(days=32)).replace(day=1)
    return months


def _correlations(series: dict[str, ArticleSeries], periods: list[date]) -> list[Correlation]:
    """Pearson correlation of each metric for every pair of articles, with missing periods as zero."""
    correlations = []
    for first, second in combinations(series, 2):
        for metric in ("views", "edits"):
            try:
                pearson = round(statistics.correlation(
                    [series[first][metric].get(period, 0) for period in periods],
                    [series[second][metric].get(period, 0) for period in periods],
                ), 3)
            except statistics.StatisticsError:
                pearson = None
            correlations.append(Correlation(articles=(first, second), metric=metric, pearson=pearson))
    return correlations


@router.post(
    "/analyze",
    responses={
        **wikimedia_error_responses(
            "No page views for one of the articles in this range. It may not exist or be a redirect, "
            "or the dates fall outside the available data (2015-07-01 to yesterday)."
        ),
        status.HTTP_502_BAD_GATEWAY: {"description": "Wikimedia or the LLM failed. Safe to retry."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "LLM analysis isn't configured, or Wikimedia or the LLM is rate limiting requests."
        },
        status.HTTP_504_GATEWAY_TIMEOUT: {"description": "Wikimedia or the LLM did not respond in time. Safe to retry."},
    },
)
async def analyze(
    request: AnalysisRequest,
    wikimedia_client: WikimediaClientDep,
    openai_client: OpenAIClientDep,
) -> Analysis:
    """
    An LLM-written analysis of one or more articles' page views and edits over one range.

    Returns a short narrative, a root-cause hypothesis (null when the data doesn't support
    one), a confidence score, the page views and edits correlation for every pair of
    articles, and the evidence behind the analysis. `start` and `end` are both inclusive.
    Each evidence item is checked against the Wikimedia data, and `verified` says whether
    its number matches.
    """
    fetched = await asyncio.gather(*(
        _fetch_article(wikimedia_client, request, article) for article in request.articles
    ))
    series = dict(zip(request.articles, fetched))
    correlations = _correlations(series, _periods(request))
    data = json.dumps({
        "granularity": request.granularity,
        "start": request.start.isoformat(),
        "end": request.end.isoformat(),
        "articles": {
            article: {
                "page_views": {period.isoformat(): value for period, value in metrics["views"].items()},
                "edits": {period.isoformat(): value for period, value in metrics["edits"].items()},
            }
            for article, metrics in series.items()
        },
        "correlations": [correlation.model_dump() for correlation in correlations],
    })

    with llm_errors(request.articles):
        result = await openai_client.analyze(data)

    evidence = [
        VerifiedEvidence(
            **item.model_dump(),
            verified=series.get(item.article, {}).get(item.metric, {}).get(item.period) == item.value,
        )
        for item in result.evidence
    ]
    unverified = sum(not item.verified for item in evidence)
    if unverified:
        logger.warning("LLM cited %d of %d numbers that don't match the data for %r", unverified, len(evidence), request.articles)

    return Analysis(
        articles=request.articles,
        granularity=request.granularity,
        start=request.start,
        end=request.end,
        model=openai_client.model,
        narrative=result.narrative,
        hypothesis=result.hypothesis,
        confidence=result.confidence,
        correlations=correlations,
        evidence=evidence,
    )
