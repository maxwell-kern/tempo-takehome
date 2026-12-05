"""
Unit tests for the FastAPI backend.

Settings are fixed here, before any test imports `backend`, so the tests never reach
Redis, OpenAI or the real Wikimedia API, whatever the developer's environment holds.
"""

import logging
import os

os.environ["WIKIMEDIA_API_URL"] = "https://wikimedia.test/api/rest_v1"
os.environ["WIKIPEDIA_USER_AGENT"] = "WikiIntelligence-tests/0.1"
os.environ["REDIS_URL"] = ""
os.environ.pop("OPENAI_API_KEY", None)

# The code under test logs every error it handles; keep the test output readable.
logging.disable(logging.CRITICAL)
