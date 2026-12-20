"""Semantic invariants across negotiation, retrieval, grounding and checking."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.domain.requirement_contract import compile_requirements, requirement_checks, retrieval_tasks
from app.models.planning_requirements import apply_requirements_to_intent
from app.models.planning_constraints import validate_constraints
from app.agents.planner_quality import validate_plan_rules
from app.agents.planner_poi_rules import _expected_hard_keyword_for_item
from app.services.planning_session_store import PlanningSessionStore
from app.services.planning_workflow import PlanningWorkflow


def requirement(values, **kwargs):
    return dict(kind="food", values=values, excluded=[], strength="required",
                scope="all", source_text="吃饭", **kwargs)


def meal(name="顺手牵羊烧烤店", poi_type="餐饮服务;中餐厅"):
    return {"item_id": "meal", "activity_type": "eat", "venue_name": name,
            "poi_type": poi_type, "poi_id": "B-real", "poi_grounding_status": "locked",
            "venue_address": "测试路1号", "venue_location": {"longitude": 118.8, "latitude": 32.0},
            "start_time": "17:00", "end_time": "18:00", "party_size": 4, "queue_status": "待确认"}


class RequirementContractTests(unittest.TestCase):
    def test_legacy_meal_goal_has_itinerary_not_name_semantics(self):
        for wording in ("聚餐", "吃饭", "用餐"):
            request = {"requirements": {"meal": requirement([wording])}}
            intent = apply_requirements_to_intent({"hard_food_keywords": [wording]}, request)
            self.assertEqual(intent["hard_food_keywords"], [])
            self.assertEqual(requirement_checks({"timeline": [meal()]}, request)[0]["status"], "satisfied")
            self.assertEqual(retrieval_tasks(intent["requirement_contract"])[0]["query"], "餐厅")

    def test_explicit_new_meal_goal_does_not_need_an_alias(self):
        request = {"requirements": {"meal": requirement(["大家一起享用一顿饭"], verification="scheduled_activity")}}
        self.assertEqual(requirement_checks({"timeline": [meal()]}, request)[0]["status"], "satisfied")

    def test_meal_and_cuisine_preferences_have_separate_search_tasks(self):
        cuisine = requirement(["川菜", "湘菜", "烧烤"], verification="place_capability", operator="any")
        cuisine["strength"] = "preferred"
        request = {"requirements": {"meal": requirement(["聚餐"]), "cuisine": cuisine}}
        intent = apply_requirements_to_intent({}, request)
        self.assertEqual(intent["hard_food_keywords"], [])
        tasks = retrieval_tasks(intent["requirement_contract"])
        self.assertEqual([t["query"] for t in tasks], ["川菜", "湘菜", "烧烤", "餐厅"])
        self.assertTrue(all(not t["evidence_claim"] for t in tasks))
        self.assertEqual([c["status"] for c in requirement_checks({"timeline": [meal()]}, request)], ["satisfied", "satisfied"])

    def test_any_is_not_flattened_into_all(self):
        request = {"requirements": {"cuisine": requirement(["湘菜", "烧烤"], operator="any")}}
        self.assertEqual(requirement_checks({"timeline": [meal()]}, request)[0]["status"], "satisfied")
        self.assertEqual(apply_requirements_to_intent({}, request)["hard_food_keywords"], [])
        request["requirements"]["cuisine"]["operator"] = "all"
        self.assertEqual(requirement_checks({"timeline": [meal()]}, request)[0]["status"], "unknown")

    def test_search_keyword_never_proves_cuisine(self):
        request = {"requirements": {"cuisine": requirement(["湘菜"], search_terms=["聚会餐厅"] )}}
        stop = meal("滨寿司", "日本料理")
        stop.update(keyword="湘菜", source_keyword="湘菜", description="这是湘菜", tags=["湘菜"])
        check = requirement_checks({"timeline": [stop]}, request)[0]
        self.assertEqual(check["status"], "unknown")
        self.assertEqual(check["evidence"][0]["source"], "insufficient")

    def test_unknown_is_one_issue_not_duplicate_penalties(self):
        request = {"requirements": {"cuisine": requirement(["湘菜"])}}
        stop = meal("某餐厅")
        stop.update(expected_keyword="湘菜", requirement_match_status="uncertain")
        report = validate_plan_rules({"timeline": [stop]}, request, apply_requirements_to_intent({}, request))
        issues = [i for i in report["issues"] if i["category"] in {"session_requirement", "requirement_match", "hard_requirement"}]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["evidence_status"], "unknown")
        self.assertTrue(report["needs_requirement_review"])
        self.assertFalse(report["requirements_verified"])

    def test_missing_meal_is_different_from_unknown_cuisine(self):
        check = requirement_checks({"timeline": []}, {"requirements": {"meal": requirement(["聚餐"])}})[0]
        self.assertEqual((check["status"], check["reason"]), ("violated", "missing_activity"))

    def test_soft_only_update_clears_previous_hard_cuisine(self):
        updated = requirement(["西餐"])
        updated["strength"] = "preferred"
        intent = apply_requirements_to_intent({"hard_food_keywords": ["湘菜"], "hard_trip_items": [{"kind": "restaurant", "keyword": "湘菜"}]}, {"requirements": {"cuisine": updated}})
        self.assertEqual(intent["hard_food_keywords"], [])
        self.assertEqual(intent["hard_trip_items"][0]["keyword"], "")
        self.assertEqual(intent["dining_preferences"], ["西餐"])

    def test_scoped_cuisine_cannot_be_satisfied_by_other_stop(self):
        r = requirement(["湘菜"])
        r["scope"] = "target"
        other = meal("湘菜馆", "湖南菜")
        target = {**meal("咖啡店", "咖啡厅"), "item_id": "target"}
        check = requirement_checks({"timeline": [other, target]}, {"requirements": {"food": r}})[0]
        self.assertEqual(check["status"], "unknown")
        self.assertEqual(check["checked_item_ids"], ["target"])

    def test_generic_meal_has_no_fake_capability_during_grounding(self):
        intent = apply_requirements_to_intent({}, {"requirements": {"meal": requirement(["聚餐"])}})
        self.assertEqual(_expected_hard_keyword_for_item({**meal(), "expected_keyword": "聚餐"}, intent), "")

    def test_single_meal_does_not_require_play_extra_or_booking(self):
        report = validate_plan_rules({"timeline": [meal()]}, {"requirements": {"meal": requirement(["聚餐"])}}, {})
        self.assertFalse(any(i["category"] in {"composition", "execution", "session_requirement"} for i in report["issues"]))

    def test_quiet_couple_is_not_healing(self):
        report = validate_plan_rules({"timeline": [{**meal(), "description": "情侣约会"}]}, {}, {"mood": "轻松", "constraints": ["安静一点"]})
        self.assertFalse(any(i["category"] == "scenario_match" for i in report["issues"]))

    def test_contract_schema_rejects_bypassing_activity_evidence(self):
        with self.assertRaises(ValueError):
            validate_constraints({"requirements": {"activity": {"kind": "activity", "values": ["潜水"], "verification": "scheduled_activity", "source_text": "潜水"}}})

    def test_fast_mode_builds_only_requested_categories(self):
        from app.agents.fast_planner import FastPlannerRuntime
        try:
            from .test_fast_planner import _Host, _services, _candidates
        except ImportError:
            from test_fast_planner import _Host, _services, _candidates
        for kind, values, expected in (("food", ["聚餐"], ["eat"]), ("activity", ["电影院"], ["play"])):
            entry = requirement(values)
            entry["kind"] = kind
            request = {"requirements": {"goal": entry}, "city": "南京", "start_time": "13:00", "duration_hours": 4}
            intent = apply_requirements_to_intent({}, request)
            pools = _candidates()
            pools["venues" if kind == "food" else "restaurants"] = []
            plan = FastPlannerRuntime(_Host(), services=_services()).create_plan(
                request, intent, {}, {}, pools, "晴", {})
            self.assertEqual([s["activity_type"] for s in plan["timeline"] if s["activity_type"] != "transport"], expected)
            self.assertFalse(plan["executable_actions"])
            self.assertEqual(plan["budget"]["total"], sum(s.get("estimated_cost", 0) for s in plan["timeline"]))
            self.assertEqual(requirement_checks(plan, request)[0]["status"], "satisfied")

    def test_fast_mode_any_cuisine_does_not_add_a_second_meal(self):
        from app.agents.fast_planner import FastPlannerRuntime
        try:
            from .test_fast_planner import _Host, _services, _candidates
        except ImportError:
            from test_fast_planner import _Host, _services, _candidates
        request = {"requirements": {"cuisine": requirement(["湘菜", "烧烤"], operator="any")}, "city": "南京"}
        intent = apply_requirements_to_intent({}, request)
        plan = FastPlannerRuntime(_Host(), services=_services()).create_plan(request, intent, {}, {}, _candidates(), "晴", {})
        self.assertEqual(len([s for s in plan["timeline"] if s["activity_type"] != "transport"]), 1)
        self.assertEqual(requirement_checks(plan, request)[0]["status"], "satisfied")

    def test_withdrawn_activity_does_not_survive_in_ordered_legacy_list(self):
        entry = requirement(["打麻将"])
        entry.update(kind="activity", withdrawn=True)
        intent = apply_requirements_to_intent({"hard_activity_keywords": ["棋牌室"], "hard_trip_items": [{"kind": "venue", "keyword": "棋牌室"}]},
                                             {"requirements": {"activity": entry}})
        self.assertEqual(intent["hard_activity_keywords"], [])
        self.assertEqual(intent["hard_trip_items"], [])

    def test_assistant_gets_readiness_and_offers_start_without_optional_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PlanningSessionStore(Path(tmp) / "s.db")
            request = {"city": "南京", "date": "2026-09-29", "start_time": "13:00", "duration_hours": 4, "message": "四个人吃饭"}
            session = store.create_session(user_id="test", original_request=request)
            model = Mock(return_value={"reply": "信息足够，可以开始，也可以继续细化。", "choices": ["继续细化"]})
            result = PlanningWorkflow(store, model).chat(session.session_id, "可以开始吗？")
            self.assertTrue(model.call_args.args[2]["readiness"]["can_plan"])
            self.assertIn("现在开始规划", result["choices"])
            self.assertIsNone(result["proposal"])
            self.assertTrue(result["readiness"]["can_plan"])


if __name__ == "__main__":
    unittest.main()
