import json
import unittest

from app.agents.planner_repair import (
    REPAIR_POLICY_VERSION,
    assess_repair,
    build_repair_query,
    decide_repair,
)
from app.agents.planner_repair_patch import PATCH_SCHEMA_VERSION


class PlannerRepairPolicyTests(unittest.TestCase):
    def test_decision_only_selects_hard_requirement_errors(self):
        warning = decide_repair(
            {
                "issues": [
                    {"severity": "warning", "category": "hard_requirement"},
                    {"severity": "error", "category": "execution"},
                ]
            }
        )
        hard_error = decide_repair(
            {
                "issues": [
                    {"severity": "error", "category": "hard_requirement"}
                ]
            }
        )

        self.assertFalse(warning.should_attempt)
        self.assertTrue(hard_error.should_attempt)
        self.assertEqual(hard_error.repairable_issue_count, 1)

    def test_query_uses_allowlisted_plan_fields(self):
        query = build_repair_query(
            plan={
                "plan_id": "plan-one",
                "timeline": [{"activity_type": "play"}],
                "quality_report": {"private_message": "do not copy"},
                "unexpected_private_field": "do not copy",
            },
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "restaurant", "keyword": "晚餐", "raw": "secret"}
                ]
            },
        )
        payload = json.loads(query.split("\n", 1)[1])

        self.assertEqual(payload["repair_policy_version"], REPAIR_POLICY_VERSION)
        self.assertEqual(payload["patch_schema_version"], PATCH_SCHEMA_VERSION)
        self.assertNotIn("quality_report", payload["original_plan"])
        self.assertNotIn("unexpected_private_field", payload["original_plan"])
        self.assertEqual(
            payload["required_trip_items"],
            [{"kind": "restaurant", "keyword": "晚餐"}],
        )

    def test_acceptance_is_fail_closed(self):
        before = {
            "passed": False,
            "issues": [
                {"severity": "error", "category": "hard_requirement"}
            ],
        }
        accepted = assess_repair(before, {"passed": True, "issues": []})
        remaining = assess_repair(before, before)
        new_error = assess_repair(
            before,
            {
                "passed": False,
                "issues": [
                    {"severity": "error", "category": "execution"}
                ],
            },
        )

        self.assertTrue(accepted.accepted)
        self.assertEqual(remaining.reason_code, "HARD_REQUIREMENT_STILL_MISSING")
        self.assertEqual(new_error.reason_code, "NEW_ERROR_CATEGORY_INTRODUCED")


if __name__ == "__main__":
    unittest.main()
