import unittest
from copy import deepcopy

from app.agents.planner_repair_patch import (
    RepairPatch,
    apply_repair_patch,
    combine_receipts,
    merge_grounded_patch_node,
    normalize_repair_patch,
    target_only_intent,
)


def _intent():
    return {
        "hard_trip_items": [
            {"kind": "venue", "keyword": "电影"},
            {"kind": "restaurant", "keyword": "晚餐"},
        ],
        "hard_activity_keywords": ["电影"],
        "hard_food_keywords": ["晚餐"],
    }


def _plan():
    return {
        "plan_id": "stable-plan",
        "timeline": [
            {
                "activity_type": "play",
                "title": "原电影节点",
                "start_time": "15:00",
                "end_time": "17:00",
                "poi_id": "amap:original",
            },
            {
                "activity_type": "transport",
                "title": "原交通节点",
                "start_time": "17:00",
                "end_time": "17:30",
            },
        ],
        "executable_actions": [{"action_type": "book_activity", "description": "原动作"}],
    }


def _patch():
    return RepairPatch(
        target_kind="restaurant",
        target_keyword="晚餐",
        node={
            "activity_type": "eat",
            "title": "晚餐",
            "start_time": "17:30",
            "end_time": "19:00",
        },
    )


class PlannerRepairPatchTests(unittest.TestCase):
    def test_normalization_accepts_one_strict_semantic_node(self):
        patch = normalize_repair_patch(
            {
                "target_kind": "restaurant",
                "target_keyword": "晚餐",
                "node": {
                    "activity_type": "eat",
                    "title": "晚餐",
                    "start_time": "17:30",
                    "end_time": "19:00",
                    "tags": ["约会"],
                },
            },
            parsed_intent=_intent(),
        )

        self.assertEqual(patch.target_kind, "restaurant")
        self.assertEqual(patch.node["activity_type"], "eat")

    def test_normalization_rejects_provider_identity_and_extra_fields(self):
        base = {
            "target_kind": "restaurant",
            "target_keyword": "晚餐",
            "node": {
                "activity_type": "eat",
                "title": "晚餐",
                "start_time": "17:30",
                "end_time": "19:00",
            },
        }
        for mutation in (
            {**base, "full_plan": {}},
            {**base, "node": {**base["node"], "poi_id": "fake"}},
            {**base, "node": {**base["node"], "price": 100}},
            {**base, "node": {**base["node"], "queue_status": "无需排队"}},
        ):
            with self.subTest(mutation=mutation):
                with self.assertRaises(ValueError):
                    normalize_repair_patch(mutation, parsed_intent=_intent())

    def test_normalization_rejects_unknown_target_or_wrong_activity_type(self):
        for candidate in (
            {
                "target_kind": "restaurant",
                "target_keyword": "夜宵",
                "node": {
                    "activity_type": "eat",
                    "title": "夜宵",
                    "start_time": "17:30",
                    "end_time": "19:00",
                },
            },
            {
                "target_kind": "restaurant",
                "target_keyword": "晚餐",
                "node": {
                    "activity_type": "play",
                    "title": "晚餐",
                    "start_time": "17:30",
                    "end_time": "19:00",
                },
            },
        ):
            with self.subTest(candidate=candidate):
                with self.assertRaises(ValueError):
                    normalize_repair_patch(candidate, parsed_intent=_intent())

    def test_apply_inserts_after_preceding_requirement_and_transport(self):
        original = _plan()
        snapshot = deepcopy(original)

        applied = apply_repair_patch(original, _patch(), parsed_intent=_intent())

        self.assertEqual(original, snapshot)
        self.assertEqual(applied.inserted_timeline_index, 2)
        self.assertEqual(
            [item["activity_type"] for item in applied.plan["timeline"]],
            ["play", "transport", "eat"],
        )
        self.assertEqual(applied.plan["timeline"][:2], snapshot["timeline"])
        self.assertEqual(
            [item["action_type"] for item in applied.plan["executable_actions"]],
            ["book_activity", "book_restaurant"],
        )

    def test_apply_does_not_duplicate_restaurant_action(self):
        original = _plan()
        original["executable_actions"].append(
            {"action_type": "book_restaurant", "description": "已有动作"}
        )

        applied = apply_repair_patch(original, _patch(), parsed_intent=_intent())

        self.assertEqual(
            sum(
                item["action_type"] == "book_restaurant"
                for item in applied.plan["executable_actions"]
            ),
            1,
        )

    def test_apply_rejects_when_preceding_requirement_is_not_represented(self):
        original = _plan()
        original["timeline"][0]["activity_type"] = "eat"

        with self.assertRaises(ValueError):
            apply_repair_patch(original, _patch(), parsed_intent=_intent())

    def test_merge_replaces_only_inserted_node(self):
        original = _plan()
        applied = apply_repair_patch(original, _patch(), parsed_intent=_intent())
        grounded = {
            **applied.plan["timeline"][2],
            "poi_id": "amap:grounded",
            "venue_name": "真实餐厅",
        }

        merged = merge_grounded_patch_node(applied, grounded)

        self.assertEqual(merged["timeline"][:2], original["timeline"])
        self.assertEqual(merged["timeline"][2]["poi_id"], "amap:grounded")

    def test_target_only_intent_keeps_only_patch_grounding_requirement(self):
        narrowed = target_only_intent(_intent(), _patch())

        self.assertEqual(
            narrowed["hard_trip_items"],
            [{"kind": "restaurant", "keyword": "晚餐"}],
        )
        self.assertEqual(narrowed["hard_activity_keywords"], [])
        self.assertEqual(narrowed["hard_food_keywords"], ["晚餐"])

    def test_combine_receipts_preserves_order_and_deduplicates(self):
        class Receipt:
            def __init__(self, candidate_id, category):
                self.candidate_id = candidate_id
                self.category = category

        first = Receipt("amap:first", "venue")
        duplicate = Receipt("amap:first", "venue")
        second = Receipt("amap:second", "restaurant")

        combined = combine_receipts((first,), (duplicate, second))

        self.assertEqual(combined, (first, second))


if __name__ == "__main__":
    unittest.main()
