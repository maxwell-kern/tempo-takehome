import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from openai import AsyncOpenAI
from redis.asyncio import Redis

from backend.api.routes import health, llm, metrics
from backend.clients.cache import ResponseCache
from backend.config import Settings, get_settings


settings: Settings = get_settings()

logging.basicConfig(
    level=settings.log_level,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Create the shared upstream clients once and close them on shutdown."""
    async with httpx.AsyncClient(
        headers={"User-Agent": settings.wikipedia_user_agent},
        timeout=httpx.Timeout(10.0),
    ) as http_client:
        app.state.http_client = http_client
        app.state.llm_client = (
            AsyncOpenAI(api_key=settings.openai_api_key.get_secret_value())
            if settings.openai_api_key
            else None
        )
        # Short timeouts: when Redis is slow or down, fall back to Wikimedia quickly.
        redis = (
            Redis.from_url(settings.redis_url, socket_timeout=1, socket_connect_timeout=1)
            if settings.redis_url
            else None
        )
        app.state.cache = ResponseCache(redis, settings.cache_ttl_seconds) if redis else None
        if redis is None:
            logger.warning("REDIS_URL is not set; Wikimedia responses won't be cached")
        try:
            yield
        finally:
            if app.state.llm_client is not None:
                await app.state.llm_client.close()
            if redis is not None:
                await redis.aclose()


app = FastAPI(
    title=settings.app_name,
    description=settings.app_description,
    version=settings.app_version,
    lifespan=lifespan,
)



@app.exception_handler(RequestValidationError)
async def log_validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    """Log rejected request input, then return FastAPI's standard 422 response."""
    logger.warning(
        "Rejected %s %s: %s",
        request.method,
        request.url.path,
        "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()),
    )
    return await request_validation_exception_handler(request, error)


app.include_router(health.router)
app.include_router(metrics.router)
app.include_router(llm.router)
