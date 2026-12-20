"""Regression cases for multi-turn requirements, evidence and cancellation."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from app.models.planning_constraints import validate_constraints, merge_constraints
from app.models.planning_requirements import apply_requirements_to_intent
from app.domain.capability_evidence import capability_keyword, brand_capability_evidence
from app.domain.place_evidence import place_fields_match_keyword
from app.agents.planner_quality import validate_plan_rules
from app.services.planning_session_store import PlanningSessionStore
from app.services.planning_workflow import PlanningWorkflow
try:
    from .test_planning_workflow import original_plan
except ImportError:
    from test_planning_workflow import original_plan


def cuisine(**kwargs):
    return {"kind": "food", "values": ["湘菜"], "excluded": ["淮扬菜"],
            "source_text": "想吃湘菜，不想吃淮扬菜", **kwargs}


class SessionRequirementsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = PlanningSessionStore(Path(self.tmp.name) / "sessions.db")
        self.session = self.store.create_session(user_id="test", original_request={"message": "一个人看展再吃饭", "city": "南京"})
        self.version = self.store.append_plan_version(session_id=self.session.session_id, plan=original_plan())

    def test_schema_fills_nested_defaults_without_erasing_other_constraints(self):
        checked = validate_constraints({"requirements": {"cuisine": cuisine()}})
        self.assertEqual(checked["requirements"]["cuisine"]["scope"], "all")
        merged = merge_constraints(checked, {"district": "江宁区"})
        self.assertEqual(merged["requirements"], checked["requirements"])

    def test_cuisine_survives_cancel_then_district_change_and_restart(self):
        llm = Mock(return_value={"reply": "已记录湘菜需求，方案等确认", "requirement_updates": {"cuisine": cuisine()},
                                "proposal": {"operation": "replace_item", "target_item_id": "after"}})
        flow = PlanningWorkflow(self.store, llm)
        result = flow.chat(self.session.session_id, "想吃湘菜，不想吃淮扬菜")
        self.store.cancel_workflow(result["proposal"]["change"]["change_id"])
        reopened = PlanningSessionStore(self.store.path)
        session = reopened.get_session(self.session.session_id)
        request = merge_constraints(session.original_request, session.confirmed_constraints, {"district": "江宁区"})
        intent = apply_requirements_to_intent({"hard_food_keywords": ["淮扬菜"], "hard_trip_items": [
            {"kind": "restaurant", "keyword": "淮扬菜"}, {"kind": "restaurant", "keyword": "咖啡馆"}]}, request)
        self.assertEqual(intent["hard_food_keywords"], ["湘菜"])
        self.assertFalse(any(t["keyword"] == "淮扬菜" for t in intent["hard_trip_items"]))
        self.assertEqual(intent["hard_trip_items"][-1]["keyword"], "咖啡馆")
        self.assertEqual(reopened.get_current_plan_version(session.session_id).version_id, self.version.version_id)

    def test_only_negative_removes_old_search_and_trip_keywords(self):
        request = validate_constraints({"requirements": {"cuisine": cuisine(values=[])}})
        intent = apply_requirements_to_intent({"hard_food_keywords": ["淮扬菜"], "dining_preferences": ["淮扬菜"],
            "hard_trip_items": [{"kind": "restaurant", "keyword": "淮扬菜"}]}, request)
        self.assertEqual(intent["hard_food_keywords"], [])
        self.assertEqual(intent["dining_preferences"], [])
        self.assertEqual(intent["hard_trip_items"], [])

    def test_withdrawal_is_explicit_and_removes_old_intent(self):
        self.store.merge_requirement_updates(self.session.session_id, {"cuisine": cuisine()})
        self.store.merge_requirement_updates(self.session.session_id, {"cuisine": cuisine(values=[], withdrawn=True, source_text="不要求湘菜了")})
        request = self.store.get_session(self.session.session_id).confirmed_constraints
        result = apply_requirements_to_intent({"hard_food_keywords": ["湘菜"], "dining_preferences": ["湘菜"]}, request)
        self.assertEqual(result["hard_food_keywords"], [])
        self.assertEqual(result["dining_preferences"], [])

    def test_model_cannot_invent_source_or_scope(self):
        llm = Mock(return_value={"reply": "猜测", "requirement_updates": {"cuisine": cuisine(source_text="没有说过")}})
        PlanningWorkflow(self.store, llm).chat(self.session.session_id, "天气怎么样？")
        self.assertEqual(llm.call_count, 2)
        self.assertFalse(self.store.get_session(self.session.session_id).confirmed_constraints.get("requirements"))

    def test_question_without_update_does_not_create_requirement(self):
        flow = PlanningWorkflow(self.store, Mock(return_value={"reply": "可以考虑", "proposal": None}))
        flow.chat(self.session.session_id, "湘菜是什么？")
        self.assertEqual(self.store.get_session(self.session.session_id).confirmed_constraints, {})

    def test_scoped_requirement_is_validated_only_on_target(self):
        req = validate_constraints({"requirements": {"meal": cuisine(scope="after")}})
        plan = original_plan()
        plan["timeline"][0].update(venue_name="费大厨辣椒炒肉(测试店)", poi_type="餐饮服务")
        plan["timeline"][-1].update(venue_name="滨寿司", poi_type="日本料理")
        report = validate_plan_rules(plan, req, {})
        self.assertTrue(any(i["category"] == "session_requirement" for i in report["issues"]))
        plan["timeline"][-1].update(venue_name="费大厨辣椒炒肉(测试店)")
        report = validate_plan_rules(plan, req, {})
        self.assertFalse(any(i["category"] == "session_requirement" for i in report["issues"]))

    def test_composite_queries_are_not_capabilities(self):
        self.assertEqual(capability_keyword("江苏省美术馆附近咖啡馆"), "咖啡馆")
        self.assertEqual(capability_keyword("江宁区高档咖啡馆", {"district": "江宁区"}), "咖啡馆")

    def test_brand_fact_has_source_not_arbitrary_name_substring(self):
        evidence = brand_capability_evidence("费大厨辣椒炒肉(景枫中心店)", "湘菜")
        self.assertTrue(evidence["source"].startswith("https://www.feidachu.com.cn/"))
        self.assertIsNone(brand_capability_evidence("费大厨辣椒炒肉旁咖啡馆", "湘菜"))
        self.assertTrue(place_fields_match_keyword(name="COSTA COFFEE", poi_type="餐饮服务", address="", required_keyword="咖啡馆"))
        self.assertFalse(place_fields_match_keyword(name="滨寿司", poi_type="日本料理", address="湘菜街1号", required_keyword="湘菜"))

    def test_soft_preferences_do_not_become_hard_capability(self):
        req = validate_constraints({"requirements": {"ambiance": {"kind": "preference", "values": ["高档"], "strength": "preferred", "source_text": "高档一点"}}})
        result = apply_requirements_to_intent({"hard_food_keywords": ["咖啡馆"]}, req)
        self.assertEqual(result["hard_food_keywords"], ["咖啡馆"])


if __name__ == "__main__":
    unittest.main()
