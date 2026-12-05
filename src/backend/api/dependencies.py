import logging
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from backend.clients.openai import OpenAIClient
from backend.clients.wikimedia import WikimediaClient


logger = logging.getLogger(__name__)


def get_wikimedia_client(request: Request) -> WikimediaClient:
    """Provide a Wikimedia client backed by the app's shared HTTP client and response cache."""
    return WikimediaClient(request.app.state.http_client, request.app.state.cache)


def get_openai_client(request: Request) -> OpenAIClient:
    """
    Provide an OpenAI client backed by the app's shared SDK client.

    Raises a 503 when no OpenAI API key is configured.
    """
    llm_client = request.app.state.llm_client
    if llm_client is None:
        logger.error("LLM request rejected: OPENAI_API_KEY is not configured")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LLM analysis is not configured.",
        )
    return OpenAIClient(llm_client)


WikimediaClientDep = Annotated[WikimediaClient, Depends(get_wikimedia_client)]
OpenAIClientDep = Annotated[OpenAIClient, Depends(get_openai_client)]
