"""Assistant contract regressions: offline, no user session writes."""
import unittest

from app.models.planning_constraints import (
    merge_constraints, normalize_assistant_constraints, validate_constraints,
)
from app.models.schemas import ActivityRequest
from app.api.routes.activity import _build_request_dict


class PlanningConstraintsTests(unittest.TestCase):
    def test_legacy_group_text_retains_total_without_fabricated_details(self):
        self.assertEqual(normalize_assistant_constraints({"group_info": "4人"}), {"group_size": 4})
        for text in ("4人带老人", "两大两小", "0人"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                normalize_assistant_constraints({"group_info": text})

    def test_conflicting_or_invalid_counts_are_not_guessed(self):
        for data in ({"group_info": "4人", "group_size": 3}, {"group_size": True},
                     {"group_size": 0}, {"group_size": 2.5}, {"group_size": None}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                normalize_assistant_constraints(data)

    def test_partial_group_details_do_not_reset_existing_facts(self):
        patch = validate_constraints({"group_info": {"has_elderly": True}})
        self.assertEqual(patch, {"group_info": {"has_elderly": True}})
        merged = merge_constraints({"group_info": {"dietary_restrictions": ["海鲜过敏"], "has_children": True}}, patch)
        self.assertEqual(merged["group_info"], {
            "dietary_restrictions": ["海鲜过敏"], "has_children": True, "has_elderly": True,
        })

    def test_bad_fields_and_dates_do_not_silently_disappear(self):
        for data in ({"people": 4}, {"group_info": {"people": 4}},
                     {"date": "2026-02-30"}, {"start_time": "25:00"}, {"budget_limit": -1}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                validate_constraints(data)

    def test_budget_can_be_explicitly_cleared(self):
        self.assertEqual(validate_constraints({"budget_limit": None}), {"budget_limit": None})

    def test_activity_request_preserves_confirmed_number_and_partial_details(self):
        result = _build_request_dict(ActivityRequest(message="看展", group_size=4, group_info={"has_elderly": True}))
        self.assertEqual(result["group_size"], 4)
        self.assertEqual(result["group_info"], {"has_elderly": True})


if __name__ == "__main__":
    unittest.main()
