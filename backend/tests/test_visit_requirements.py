"""Visit acceptance and change-impact regressions, with no external calls."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from app.domain.activity_acceptance import acceptance_condition
from app.domain.requirement_contract import compile_requirements, requirement_checks, retrieval_tasks
from app.domain.requirement_change_review import requirement_change_review
from app.agents.planner_quality import validate_plan_rules
from app.agents.planner_poi_rules import _expected_hard_keyword_for_item
from app.models.planning_requirements import apply_requirements_to_intent
from app.services.planning_session_store import PlanningSessionStore
from app.services.planning_workflow import PlanningWorkflow


def request(goal="逛商场"):
    return {"city": "南京", "district": "江宁", "date": "2026-09-30",
            "start_time": "14:00", "duration_hours": 4,
            "requirements": {"activity": {"kind": "activity", "values": [goal],
                "excluded": [], "strength": "required", "scope": "all", "source_text": goal},
                "meal": {"kind": "food", "values": ["用餐"], "verification": "scheduled_activity",
                "source_text": "吃饭", "strength": "required"}}}


def plan():
    return {"plan_id": "original", "timeline": [
        {"item_id": "visit", "activity_type": "play", "venue_name": "景枫中心",
         "poi_type": "购物服务;商场;购物中心", "poi_id": "B-visit", "poi_grounding_status": "locked",
         "venue_address": "测试路1号", "venue_location": {"longitude": 118.8, "latitude": 32.0},
         "start_time": "14:20", "end_time": "16:10"},
        {"item_id": "meal", "activity_type": "eat", "venue_name": "测试餐厅",
         "poi_type": "餐饮服务;中餐厅", "poi_id": "B-meal", "poi_grounding_status": "locked",
         "venue_address": "测试路2号", "venue_location": {"longitude": 118.81, "latitude": 32.01},
         "start_time": "16:25", "end_time": "18:00"}]}


def reviewed(value, req):
    value["quality_report"] = validate_plan_rules(value, req, apply_requirements_to_intent({}, req))
    return value


class VisitAcceptanceTests(unittest.TestCase):
    def test_shopping_is_provider_category_plus_scheduled_grounded_visit(self):
        check = requirement_checks(plan(), request())[0]
        self.assertEqual(check["status"], "satisfied")
        self.assertEqual(check["checked_item_ids"], ["visit"])
        self.assertEqual(check["evidence"][0]["source"], "provider_category_and_scheduled_visit")
        self.assertEqual(check["evidence"][0]["condition"]["place_requirement"], "商场")

    def test_grammar_works_for_other_venue_types_without_new_aliases(self):
        for goal, category in (("逛一逛商场", "商场"), ("参观博物馆", "博物馆"),
                               ("游览植物园", "植物园"), ("参观机器人实验室", "机器人实验室")):
            with self.subTest(goal=goal):
                p = plan()
                p["timeline"][0].update(venue_name="真实场所", poi_type=category)
                self.assertEqual(requirement_checks(p, request(goal))[0]["status"], "satisfied")

    def test_specialized_activities_and_compound_goals_are_not_reduced_to_visits(self):
        for goal in ("爬山", "潜水", "足疗按摩", "逛商场然后唱歌", "参观博物馆或看电影"):
            self.assertEqual(acceptance_condition(goal, "activity")["behavior"], "capability")
        self.assertEqual(requirement_checks(plan(), request("爬山"))[0]["status"], "unknown")

    def test_transport_meal_and_model_prose_do_not_prove_shopping(self):
        for activity in ("transport", "eat"):
            p = plan()
            p["timeline"][0]["activity_type"] = activity
            self.assertNotEqual(requirement_checks(p, request())[0]["status"], "satisfied")
        p = plan()
        p["timeline"][0].update(venue_name="商场旁咖啡店", poi_type="餐饮服务;咖啡厅",
                                description="适合逛商场", tags=["商场"], source_keyword="商场")
        self.assertEqual(requirement_checks(p, request())[0]["status"], "unknown")

    def test_visits_need_valid_stay_and_grounding(self):
        for update in ({"end_time": "14:20"}, {"start_time": None}, {"end_time": "25:00"},
                       {"poi_id": ""}, {"poi_grounding_status": "unresolved"},
                       {"venue_location": {"longitude": 0, "latitude": 0}}):
            with self.subTest(update=update):
                p = plan()
                p["timeline"][0].update(update)
                self.assertEqual(requirement_checks(p, request())[0]["status"], "unknown")

    def test_retrieval_grounding_and_validation_share_the_place_predicate(self):
        req = request()
        intent = apply_requirements_to_intent({"hard_activity_keywords": ["逛商场"],
            "hard_trip_items": [{"kind": "venue", "keyword": "逛商场"}]}, req)
        self.assertEqual(compile_requirements(req)["requirements"][0]["values"], ["逛商场"])
        self.assertEqual(intent["hard_activity_keywords"], ["商场"])
        self.assertEqual(intent["hard_trip_items"][0]["keyword"], "商场")
        self.assertEqual(retrieval_tasks(intent["requirement_contract"], "activity")[0]["query"], "商场")
        self.assertEqual(_expected_hard_keyword_for_item(plan()["timeline"][0], intent), "商场")
        report = validate_plan_rules(plan(), req, intent)
        self.assertFalse(any(i["category"] in {"session_requirement", "hard_requirement"} for i in report["issues"]))


class ChangeImpactTests(unittest.TestCase):
    def setUp(self):
        self.req = request("观星")  # An existing unknown, deliberately not solved by a visit.
        self.before = reviewed(plan(), self.req)
        self.after = deepcopy(self.before)
        self.after["timeline"][1].update(venue_name="新餐厅", poi_id="B-new-meal")

    def review(self, req=None, operation="replace_item", target="meal"):
        req = req or self.req
        reviewed(self.after, req)
        return requirement_change_review(self.before, self.after, self.req, req, operation, target)

    def test_unrelated_unchanged_unknown_is_retained_not_blocking(self):
        blocking, retained = self.review()
        self.assertEqual(blocking, [])
        self.assertEqual([i["requirement_id"] for i in retained], ["activity"])
        self.assertEqual(retained[0]["change_impact"], "existing_unaffected")
        self.assertTrue(self.after["quality_report"]["needs_requirement_review"])
        self.assertFalse(self.after["quality_report"]["requirements_verified"])

    def test_target_activity_unknown_still_blocks(self):
        blocking, retained = self.review(target="visit")
        self.assertTrue(blocking)
        self.assertEqual(retained, [])

    def test_indirect_schedule_change_blocks(self):
        self.after["timeline"][0]["end_time"] = "15:00"
        self.assertTrue(self.review()[0])

    def test_deleting_an_unrelated_stop_is_not_ignored(self):
        self.after["timeline"] = self.after["timeline"][1:]
        self.assertTrue(self.review()[0])

    def test_new_requirement_or_global_fact_change_blocks(self):
        req = deepcopy(self.req)
        req["requirements"]["activity"]["values"] = ["潜水"]
        self.assertTrue(self.review(req)[0])
        req = deepcopy(self.req)
        req["date"] = "2026-10-01"
        self.assertTrue(self.review(req)[0])

    def test_full_replan_does_not_inherit_unknown_exemption(self):
        self.assertTrue(self.review(operation="full_replan")[0])

    def test_real_violation_is_not_grandfathered(self):
        self.before["timeline"] = self.before["timeline"][1:]
        self.after["timeline"] = self.after["timeline"][1:]
        self.assertTrue(self.review()[0])

    def test_previously_satisfied_requirement_cannot_regress(self):
        self.req = request()
        # A stale saved report must not override the freshly checked baseline.
        self.before["quality_report"]["requirement_checks"][0]["status"] = "unknown"
        self.after["timeline"][0]["poi_type"] = "旅游服务"
        self.assertTrue(self.review()[0])

    def test_required_cuisine_on_replaced_meal_still_blocks(self):
        self.req["requirements"]["cuisine"] = {"kind": "food", "values": ["湘菜"],
                                                  "source_text": "湘菜", "strength": "required"}
        blocking, retained = self.review()
        self.assertEqual([i["requirement_id"] for i in blocking], ["cuisine"])
        self.assertEqual([i["requirement_id"] for i in retained], ["activity"])

    def test_explicit_exclusions_always_block(self):
        self.req["requirements"]["cuisine"] = {"kind": "food", "values": [], "excluded": ["寿司"],
                                                  "source_text": "不要寿司", "strength": "preferred"}
        self.after["timeline"][1]["venue_name"] = "寿司店"
        self.assertTrue(any(i["requirement_id"] == "cuisine" for i in self.review()[0]))

    def test_real_workflow_reaches_preview_and_keeps_original_until_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PlanningSessionStore(Path(tmp) / "sessions.db")
            session = store.create_session(user_id="test", original_request=self.req)
            version = store.append_plan_version(session_id=session.session_id, plan=self.before)
            change = store.create_change_request(session_id=session.session_id,
                operation="replace_item", target_item_id="meal", feedback_text="换一家餐厅",
                base_plan_version_id=version.version_id)
            self.assertTrue(store.claim_change(change.change_id))
            flow = PlanningWorkflow(store, Mock(side_effect=AssertionError("No model calls")))
            with patch('app.services.planning_route_input.route_needs', return_value=[]), \
                 patch('app.services.planning_route_input.resolve_route_addresses', return_value=[]), \
                 patch('app.services.amap_service.get_amap_service', return_value=Mock()), \
                 patch('app.services.planning_replacement.replace_one_item', return_value=self.after):
                flow.run(change.change_id)
            state = store.workflow(change.change_id)
            self.assertEqual(state['phase'], 'preview', state.get('error'))
            self.assertIn('仍待核验', state['checkpoint']['warnings'][0])
            report = state['checkpoint']['preview_plan']['quality_report']
            self.assertEqual(report['change_review']['retained_requirement_ids'], ['activity'])
            self.assertEqual(store.get_current_plan_version(session.session_id).version_id, version.version_id)
