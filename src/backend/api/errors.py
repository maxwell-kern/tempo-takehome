"""The backend's error types, and the translation of upstream failures into HTTP errors."""

import json
import logging
from collections.abc import Generator
from contextlib import contextmanager

import httpx
import openai
from fastapi import HTTPException, status
from pydantic import ValidationError

from backend.models.filters import FilterParams


logger = logging.getLogger(__name__)


class InvalidArticleTitleError(ValueError):
    """The article title is empty or a path segment such as `.` or `..`."""


class EmptyEditsRangeError(ValueError):
    """
    An edits query with `start == end`.

    The edits API's `end` is exclusive, so the range is empty, yet Wikimedia
    answers it with data from `start` to the end of the month instead of nothing.
    """


class LLMRefusalError(Exception):
    """The model declined to answer, so there is no parsed analysis."""


def _upstream_detail(response: httpx.Response) -> str:
    """Return the `detail` message from a Wikimedia problem+json error body, if any."""
    try:
        detail = response.json().get("detail")
    except (json.JSONDecodeError, AttributeError):
        detail = None
    return detail if isinstance(detail, str) else "invalid query."


def wikimedia_error_responses(not_found: str) -> dict[int | str, dict[str, str]]:
    """OpenAPI descriptions of the errors a Wikimedia-backed route can return."""
    return {
        status.HTTP_400_BAD_REQUEST: {
            "description": "Wikimedia rejected the query.",
        },
        status.HTTP_404_NOT_FOUND: {"description": not_found},
        status.HTTP_502_BAD_GATEWAY: {"description": "Wikimedia failed or returned an unexpected response. Safe to retry."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Wikimedia is rate limiting requests. Retry later, after `Retry-After` seconds when present.",
        },
        status.HTTP_504_GATEWAY_TIMEOUT: {"description": "Wikimedia did not respond in time. Safe to retry."},
    }


@contextmanager
def wikimedia_errors(metric: str, article: str, filter_query: FilterParams, no_data_hint: str) -> Generator[None]:
    """
    Translate Wikimedia client failures into HTTP errors and log each one.

    Input problems become 4xx (don't retry); upstream failures become 502/503/504
    (safe to retry). `metric` names the data in messages, e.g. "page views".
    """
    try:
        yield
    except InvalidArticleTitleError as error:
        logger.warning("Rejected invalid article title %r", article)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    except EmptyEditsRangeError as error:
        logger.warning("Rejected empty %s range for %r: start == end == %s", metric, article, filter_query.start)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    except httpx.HTTPStatusError as error:
        upstream_status = error.response.status_code
        if upstream_status == status.HTTP_400_BAD_REQUEST:
            # Inputs that pass our validation but not Wikimedia's, e.g. a monthly
            # range with no full calendar month ("no full months between dates").
            detail = _upstream_detail(error.response)
            logger.warning("Wikimedia rejected %s query for %r: %s", metric, article, detail)
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Wikimedia rejected the query: {detail}",
            ) from error
        if upstream_status == status.HTTP_404_NOT_FOUND:
            logger.warning("No %s for %r between %s and %s", metric, article, filter_query.start, filter_query.end)
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                f"No {metric} found for {article!r} between {filter_query.start} and {filter_query.end}. {no_data_hint}",
            ) from error
        if upstream_status == status.HTTP_429_TOO_MANY_REQUESTS:
            retry_after = error.response.headers.get("Retry-After")
            logger.warning("Wikimedia rate limited %s request (Retry-After: %s)", metric, retry_after)
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Wikimedia is rate limiting requests. Try again shortly.",
                headers={"Retry-After": retry_after} if retry_after else None,
            ) from error
        logger.error("Wikimedia returned HTTP %d for %s of %r", upstream_status, metric, article)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Wikimedia returned an error. Try again.") from error
    except httpx.TimeoutException as error:
        logger.error("Wikimedia timed out for %s of %r: %r", metric, article, error)
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "Wikimedia did not respond in time. Try again.") from error
    except httpx.RequestError as error:
        logger.error("Could not reach Wikimedia for %s of %r: %r", metric, article, error)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not reach Wikimedia. Try again.") from error
    except (json.JSONDecodeError, ValidationError) as error:
        logger.error("Unexpected %s payload from Wikimedia for %r: %s", metric, article, error)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Wikimedia returned an unexpected response.") from error


@contextmanager
def llm_errors(articles: list[str]) -> Generator[None]:
    """
    Translate LLM failures into HTTP errors and log each one.

    All of them are safe to retry: 503 when the provider is rate limiting us,
    504 on a timeout, and 502 for any other failure or a refusal.
    """
    try:
        yield
    except LLMRefusalError as error:
        logger.error("LLM returned no analysis for %r", articles)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The LLM returned no analysis. Try again.") from error
    except openai.RateLimitError as error:
        logger.error("LLM provider rate limited the analysis of %r", articles)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The LLM is rate limiting requests. Try again shortly.") from error
    except openai.APITimeoutError as error:
        logger.error("LLM timed out analyzing %r", articles)
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "The LLM did not respond in time. Try again.") from error
    except openai.APIStatusError as error:
        # The provider's message names the problem (e.g. an unknown model); it never contains the key.
        logger.error("LLM returned HTTP %d for %r: %s", error.status_code, articles, error.message)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The LLM request failed. Try again.") from error
    except openai.OpenAIError as error:
        logger.error("LLM request failed for %r: %s", articles, type(error).__name__)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The LLM request failed. Try again.") from error
