import logging
from urllib.parse import quote

import httpx
from pydantic import BaseModel

from backend.api.errors import EmptyEditsRangeError, InvalidArticleTitleError
from backend.clients.cache import ResponseCache
from backend.config import get_settings
from backend.models.metrics import PageEdit, PageEdits, PageViews


logger = logging.getLogger(__name__)


class PageViewsPayload(BaseModel):
    """Response body of the Wikimedia pageviews per-article endpoint."""

    items: list[PageViews]

class PageEditsPayload(BaseModel):
    """Response body of the Wikimedia edits per-page endpoint."""

    items: list[PageEdits]


def _encode_article(article: str) -> str:
    """
    Normalize an article title to Wikipedia's form and encode it as one URL path segment.

    Spaces become underscores, and every reserved character (including `/`) is
    percent-encoded so the title cannot alter the request path. Raises
    `InvalidArticleTitleError` for empty titles and the `.` / `..` path segments.
    """
    article = article.strip().replace(" ", "_")
    if article in ("", ".", ".."):
        raise InvalidArticleTitleError("Invalid article title.")
    return quote(article, safe="")


class WikimediaClient:
    """Client for the Wikimedia metrics REST API, scoped to English Wikipedia."""

    def __init__(self, client: httpx.AsyncClient, cache: ResponseCache | None):
        """
        Wrap a shared `httpx.AsyncClient`, which carries the required User-Agent.

        With a `cache`, responses are reused across requests; without one, every call
        goes to Wikimedia.
        """
        self.client = client
        self.cache = cache
        self.base_url = get_settings().wikimedia_api_url.rstrip("/")

    async def _get(self, url: str) -> httpx.Response:
        """GET `url`, answering from the cache when possible and storing what Wikimedia returns."""
        if self.cache is not None and (cached := await self.cache.get(url)) is not None:
            logger.debug("Cache hit for %s", url)
            return cached
        response = await self.client.get(url)
        if self.cache is not None:
            await self.cache.set(url, response)
        return response

    async def get_page_views(
        self,
        article: str,
        access: str,
        agent: str,
        granularity: str,
        start: str,
        end: str,
    ) -> list[PageViews]:
        """
        Fetch page views for an article between `start` and `end` (`YYYYMMDD`, inclusive).

        Raises `InvalidArticleTitleError` for an invalid title and `httpx.HTTPStatusError` when
        Wikimedia returns an error, including 404 when there is no data.
        """
        encoded_article = _encode_article(article)

        url = (
            f"{self.base_url}/metrics/pageviews/per-article/"
            f"en.wikipedia.org/{access}/{agent}/"
            f"{encoded_article}/{granularity}/{start}/{end}"
        )

        response = await self._get(url)
        response.raise_for_status()

        payload = PageViewsPayload.model_validate(
            response.json()
        )
        return payload.items

    async def get_page_edits(
        self,
        article: str,
        agent: str,
        granularity: str,
        start: str,
        end: str,
    ) -> list[PageEdit]:
        """
        Fetch edit counts for an article from `start` up to, not including, `end` (`YYYYMMDD`).

        Raises `InvalidArticleTitleError` for an invalid title, `EmptyEditsRangeError` when
        `start == end`, and `httpx.HTTPStatusError` when Wikimedia returns an error,
        including 404 when there is no data.
        """
        encoded_article = _encode_article(article)

        if start == end:
            raise EmptyEditsRangeError("end must be after start; end is exclusive for edits.")

        url = (
            f"{self.base_url}/metrics/edits/per-page/en.wikipedia.org/"
            f"{encoded_article}/{agent}/{granularity}/{start}/{end}"
        )

        response = await self._get(url)
        response.raise_for_status()

        payload = PageEditsPayload.model_validate(
            response.json()
        )
        return [edit for series in payload.items for edit in series.results]
