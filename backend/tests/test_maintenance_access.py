import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import activity
from app.config import settings

from app.services.maintenance_access import (
    MaintenanceAccessError,
    authorize_maintenance_access,
)


class MaintenanceAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = FastAPI()
        app.include_router(activity.router, prefix="/api")
        cls.client = TestClient(app)

    def test_disabled_endpoint_is_hidden(self):
        with self.assertRaises(MaintenanceAccessError) as caught:
            authorize_maintenance_access(
                enabled=False,
                expected_token="secret",
                provided_token="secret",
            )

        self.assertEqual(caught.exception.status_code, 404)

    def test_enabled_endpoint_requires_configured_token(self):
        with self.assertRaises(MaintenanceAccessError) as caught:
            authorize_maintenance_access(
                enabled=True,
                expected_token="",
                provided_token="anything",
            )

        self.assertEqual(caught.exception.status_code, 503)

    def test_missing_or_wrong_token_is_forbidden(self):
        for candidate in (None, "", "wrong"):
            with self.subTest(candidate=candidate):
                with self.assertRaises(MaintenanceAccessError) as caught:
                    authorize_maintenance_access(
                        enabled=True,
                        expected_token="secret",
                        provided_token=candidate,
                    )
                self.assertEqual(caught.exception.status_code, 403)

    def test_matching_token_is_allowed(self):
        authorize_maintenance_access(
            enabled=True,
            expected_token="secret",
            provided_token="secret",
        )

    def test_disabled_route_returns_404(self):
        with patch.object(settings, "maintenance_api_enabled", False):
            response = self.client.post(
                "/api/activity/memory/cleanup-technical-tags?user_id=demo_user"
            )

        self.assertEqual(response.status_code, 404)

    def test_enabled_route_rejects_missing_header(self):
        with (
            patch.object(settings, "maintenance_api_enabled", True),
            patch.object(settings, "maintenance_api_token", "secret"),
        ):
            response = self.client.post(
                "/api/activity/memory/cleanup-technical-tags?user_id=demo_user"
            )

        self.assertEqual(response.status_code, 403)

    def test_route_requires_explicit_non_empty_user_id(self):
        with (
            patch.object(settings, "maintenance_api_enabled", True),
            patch.object(settings, "maintenance_api_token", "secret"),
        ):
            response = self.client.post(
                "/api/activity/memory/cleanup-technical-tags",
                headers={"X-Maintenance-Token": "secret"},
            )

        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
