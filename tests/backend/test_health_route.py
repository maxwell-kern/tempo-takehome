"""`/health`: the liveness check Docker Compose polls."""

import unittest

import httpx

from tests.backend.route_test_case import RouteTestCase


class HealthTest(RouteTestCase):
    """The liveness check."""

    def test_reports_healthy(self):
        """`/health` answers 200 with a healthy status."""
        response = self.client.get("/health")
        self.assertEqual((response.status_code, response.json()), (200, {"status": "healthy"}))

    def test_does_not_depend_on_wikimedia(self):
        """`/health` stays up when Wikimedia is down, and never calls it."""
        wikimedia = self.serve(lambda request: httpx.Response(503))
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(wikimedia.requests, [])


if __name__ == "__main__":
    unittest.main()
