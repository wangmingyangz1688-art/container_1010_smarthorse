import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app.config import Settings, get_readiness_report, settings


class ReadinessTests(unittest.TestCase):
    def test_ready_when_required_configuration_is_present(self):
        with (
            patch.dict("os.environ", {"LLM_API_KEY": "test-key"}, clear=False),
            patch.object(settings, "amap_api_key", "test-amap-key"),
            patch.object(settings, "maintenance_api_enabled", False),
        ):
            report = get_readiness_report()

        self.assertTrue(report["ready"])
        self.assertEqual(report["status"], "ready")

    def test_missing_llm_configuration_is_not_ready(self):
        with (
            patch.dict(
                "os.environ",
                {"LLM_API_KEY": "", "OPENAI_API_KEY": ""},
                clear=False,
            ),
            patch.object(settings, "amap_api_key", "test-amap-key"),
            patch.object(settings, "maintenance_api_enabled", False),
        ):
            report = get_readiness_report()

        self.assertFalse(report["ready"])
        self.assertFalse(report["checks"]["llm_configured"])

    def test_enabled_maintenance_api_requires_token(self):
        with (
            patch.dict("os.environ", {"LLM_API_KEY": "test-key"}, clear=False),
            patch.object(settings, "amap_api_key", "test-amap-key"),
            patch.object(settings, "maintenance_api_enabled", True),
            patch.object(settings, "maintenance_api_token", ""),
        ):
            report = get_readiness_report()

        self.assertFalse(report["ready"])
        self.assertFalse(report["checks"]["maintenance_config_valid"])

    def test_planner_deadline_defaults_are_mode_specific(self):
        configured = Settings(_env_file=None)

        self.assertTrue(configured.planner_run_deadline_enabled)
        self.assertEqual(
            configured.get_planner_run_deadline_seconds("fast"),
            120.0,
        )
        self.assertEqual(
            configured.get_planner_run_deadline_seconds("agent"),
            240.0,
        )

    def test_agent_repair_canary_defaults_to_off(self):
        configured = Settings(_env_file=None)

        self.assertFalse(configured.planner_agent_repair_enabled)
        self.assertEqual(
            configured.planner_agent_repair_min_remaining_seconds,
            45.0,
        )

    def test_planner_deadline_can_be_disabled_without_zero_sentinel(self):
        configured = Settings(
            _env_file=None,
            planner_run_deadline_enabled=False,
        )

        self.assertIsNone(
            configured.get_planner_run_deadline_seconds("fast")
        )
        self.assertIsNone(
            configured.get_planner_run_deadline_seconds("agent")
        )

    def test_planner_deadline_rejects_invalid_mode_and_non_positive_values(self):
        configured = Settings(_env_file=None)
        with self.assertRaisesRegex(ValueError, "unsupported execution mode"):
            configured.get_planner_run_deadline_seconds("unknown")

        for field_name in (
            "planner_fast_deadline_seconds",
            "planner_agent_deadline_seconds",
        ):
            with self.subTest(field=field_name):
                with self.assertRaises(ValidationError):
                    Settings(_env_file=None, **{field_name: 0})


if __name__ == "__main__":
    unittest.main()
