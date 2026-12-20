import unittest

from app.services.plan_outcome import (
    DEGRADED_ERROR_CODE,
    degraded_error_event,
    is_degraded_plan,
)


class PlanOutcomeTests(unittest.TestCase):
    def test_only_generic_fallback_is_degraded(self):
        self.assertTrue(is_degraded_plan({"is_fallback": True}))
        self.assertFalse(is_degraded_plan({"is_fallback": False}))
        self.assertFalse(is_degraded_plan({"exception_strategies": ["rain"]}))

    def test_degraded_event_is_retryable_and_hides_internal_reason(self):
        event = degraded_error_event()

        self.assertEqual(event["type"], "error")
        self.assertFalse(event["success"])
        self.assertTrue(event["retryable"])
        self.assertEqual(event["error_code"], DEGRADED_ERROR_CODE)
        self.assertNotIn("traceback", event["message"].lower())


if __name__ == "__main__":
    unittest.main()
