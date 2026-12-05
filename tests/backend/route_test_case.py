"""The base test case for route tests: the real app, with Wikimedia replaced by a fake."""

import unittest
from collections.abc import Callable

import httpx
from fastapi.testclient import TestClient

from backend.api.dependencies import get_wikimedia_client
from backend.main import app
from tests.backend.fakes import FakeWikimedia


class RouteTestCase(unittest.TestCase):
    """Runs the app with Wikimedia replaced by a fake."""

    def setUp(self):
        """Start the app; each test sets the fake's behaviour with `serve`."""
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.addCleanup(app.dependency_overrides.clear)

    def serve(self, respond: Callable[[httpx.Request], httpx.Response]) -> FakeWikimedia:
        """Answer every Wikimedia request with `respond`."""
        wikimedia = FakeWikimedia(respond)
        app.dependency_overrides[get_wikimedia_client] = lambda: wikimedia.client()
        return wikimedia
