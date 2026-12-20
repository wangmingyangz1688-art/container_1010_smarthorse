import unittest

from app.domain.plan_identity import ensure_timeline_item_ids


class PlanIdentityTests(unittest.TestCase):
    def test_ids_are_deterministic_and_existing_ids_are_preserved(self):
        first = {
            "plan_id": "plan-one",
            "timeline": [
                {"order": 1, "activity_type": "transport"},
                {"order": 2, "activity_type": "play", "item_id": "item-kept"},
            ],
        }
        second = {
            "plan_id": "plan-one",
            "timeline": [
                {"order": 1, "activity_type": "transport"},
                {"order": 2, "activity_type": "play", "item_id": "item-kept"},
            ],
        }

        ensure_timeline_item_ids(first)
        ensure_timeline_item_ids(second)

        self.assertEqual(first["timeline"][0]["item_id"], second["timeline"][0]["item_id"])
        self.assertEqual(first["timeline"][1]["item_id"], "item-kept")
        self.assertEqual(len({item["item_id"] for item in first["timeline"]}), 2)


if __name__ == "__main__":
    unittest.main()

