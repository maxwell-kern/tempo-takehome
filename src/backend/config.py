from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings, read from environment variables (case-insensitive)."""

    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore"
    )

    app_name: str = "Wikipedia Intelligence"
    app_description: str = "Evidence-driven analytics and AI insights."
    app_version: str = "0.1.0"
    log_level: str = "INFO"

    wikimedia_api_url: str
    wikipedia_user_agent: str

    # Leave REDIS_URL empty to run without a cache.
    redis_url: str | None = None
    cache_ttl_seconds: int = 86_400

    openai_api_key: SecretStr | None = None
    llm_model: str = "gpt-6-luna"
    llm_reasoning_effort: Literal["low", "medium", "high"] = "medium"


@lru_cache
def get_settings() -> Settings:
    """Return the settings, loaded once and cached."""
    return Settings()