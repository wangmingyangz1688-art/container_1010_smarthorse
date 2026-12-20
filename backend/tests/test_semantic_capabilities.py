"""Protocol/consumer tests. These fixtures do NOT measure real LLM accuracy."""
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from app.domain.activity_capabilities import condition_for, candidate_supports
from app.domain.requirement_contract import compile_requirements, retrieval_tasks, requirement_checks
from app.models.planning_requirements import PlanningRequirement, merge_requirement_patches, apply_requirements_to_intent
from app.models.requirement_snapshot import make_requirement_snapshot, snapshot_request
from app.agents.planner_poi_rules import _expected_hard_keyword_for_item
from app.services.planning_session_store import PlanningSessionStore
from app.services.planning_workflow import PlanningWorkflow


def entry(goal="KTV唱歌", capability="singing", **extra):
    return dict(kind="activity", values=[goal], excluded=[], strength="required", scope="all",
                source_text=goal, verification="place_capability", operator="all",
                capability_map={goal: capability}, **extra)


def stop(**extra):
    return {"item_id": "stop", "activity_type": "play", "venue_name": "测试歌厅",
            "poi_type": "体育休闲服务;娱乐场所;KTV", "poi_id": "B-test", "poi_grounding_status": "locked",
            "venue_address": "测试路1号", "venue_location": {"longitude": 118.8, "latitude": 32},
            "start_time": "14:00", "end_time": "15:00", **extra}


class CapabilityProtocolTests(unittest.TestCase):
    def test_paraphrases_share_the_same_contract_not_a_new_alias(self):
        for wording in ("KTV唱歌", "想放开嗓子唱个够", "两个人轮流点歌", "找个地方一展歌喉"):
            with self.subTest(wording=wording):
                request = {"requirements": {"activity": entry(wording)}}
                intent = apply_requirements_to_intent({"hard_activity_keywords": [wording]}, request)
                self.assertEqual(intent["hard_activity_keywords"], ["KTV"])
                self.assertEqual(retrieval_tasks(intent["requirement_contract"])[0]["query"], "KTV")
                self.assertEqual(_expected_hard_keyword_for_item(stop(), intent), "KTV")
                result = requirement_checks({"timeline": [stop()]}, request)[0]
                self.assertEqual(result["status"], "satisfied")
                self.assertEqual(result["evidence"][0]["condition"]["capability_id"], "singing")

    def test_query_name_address_prose_and_generated_tags_are_not_category_evidence(self):
        req = {"requirements": {"activity": entry(search_terms=["KTV唱歌店"] )}}
        impostor = stop(venue_name="KTV旁餐厅", poi_type="餐饮服务;中餐厅", venue_address="KTV楼上",
                        expected_keyword="KTV", tags=["KTV"], description="可以唱歌")
        self.assertEqual(requirement_checks({"timeline": [impostor]}, req)[0]["status"], "unknown")

    def test_capability_still_requires_grounded_scheduled_stop(self):
        req = {"requirements": {"activity": entry()}}
        for change in ({"poi_id": ""}, {"poi_grounding_status": "unresolved"}, {"end_time": "14:00"},
                       {"venue_location": {"longitude": 0, "latitude": 0}}, {"activity_type": "transport"}):
            with self.subTest(change=change):
                self.assertNotEqual(requirement_checks({"timeline": [stop(**change)]}, req)[0]["status"], "satisfied")

    def test_mall_occupant_does_not_prove_shopping_and_park_does_not_prove_climbing(self):
        cases = [(entry("买东西顺便逛一圈", "shopping"), "餐饮服务;咖啡厅"),
                 (entry("爬山", "unsupported"), "风景名胜;公园广场;公园")]
        for requirement, category in cases:
            result = requirement_checks({"timeline": [stop(poi_type=category)]}, {"requirements": {"activity": requirement}})[0]
            self.assertEqual(result["status"], "unknown")

    def test_any_all_and_exclusions_apply_to_semantic_ids(self):
        requirement = entry()
        requirement.update(values=["KTV唱歌", "看看电影"], capability_map={"KTV唱歌": "singing", "看看电影": "cinema"}, operator="any")
        req = {"requirements": {"activity": requirement}}
        self.assertEqual(requirement_checks({"timeline": [stop()]}, req)[0]["status"], "satisfied")
        requirement["operator"] = "all"
        self.assertEqual(requirement_checks({"timeline": [stop()]}, req)[0]["status"], "unknown")
        requirement.update(values=["看看电影"], excluded=["KTV唱歌"])
        self.assertEqual(requirement_checks({"timeline": [stop()]}, req)[0]["status"], "violated")

    def test_unknown_policy_and_orphan_mapping_cannot_be_invented(self):
        with self.assertRaises(ValueError):
            PlanningRequirement.model_validate(entry(capability="anywhere_is_good"))
        invalid = entry(); invalid["values"] = ["潜水"]
        with self.assertRaises(ValueError):
            PlanningRequirement.model_validate(invalid)

    def test_semantically_conflicting_requirements_are_rejected(self):
        invalid = entry()
        invalid.update(excluded=["去一展歌喉"], capability_map={"KTV唱歌": "singing", "去一展歌喉": "singing"})
        with self.assertRaises(ValueError):
            PlanningRequirement.model_validate(invalid)

    def test_unknown_exclusion_is_not_silently_considered_safe(self):
        requirement = entry("不要潜水", "unsupported")
        requirement.update(values=[], excluded=["不要潜水"])
        check = requirement_checks({"timeline": [stop()]}, {"requirements": {"a": requirement}})[0]
        self.assertEqual((check["status"], check["reason"]), ("unknown", "unverified_exclusion"))

    def test_food_capability_requires_provider_category_and_real_meal_stop(self):
        requirement = entry("喝杯咖啡", "cafe")
        requirement["kind"] = "food"
        req = {"requirements": {"coffee": requirement}}
        actual = stop(activity_type="eat", poi_type="餐饮服务;咖啡厅")
        self.assertEqual(requirement_checks({"timeline": [actual]}, req)[0]["status"], "satisfied")
        actual["poi_id"] = ""
        self.assertEqual(requirement_checks({"timeline": [actual]}, req)[0]["status"], "unknown")
        requirement["verification"] = "scheduled_activity"
        with self.assertRaises(ValueError):
            PlanningRequirement.model_validate(requirement)

    def test_ordered_trip_keeps_the_semantic_projection(self):
        req = {"requirements": {"a": entry()}}
        intent = apply_requirements_to_intent({"hard_trip_items": [{"kind": "venue", "keyword": "KTV唱歌"}]}, req)
        self.assertEqual(intent["hard_trip_items"][0]["keyword"], "KTV")

    def test_binding_cannot_retain_hallucinated_provider_category(self):
        from app.agents.planner_poi_rules import _apply_candidate_to_plan_item
        actual = stop()
        actual["venue_type"] = "KTV"
        candidate = {"id": "B-new", "name": "测试场所", "address": "测试路", "location": actual["venue_location"]}
        _apply_candidate_to_plan_item(actual, candidate)
        self.assertEqual(actual["poi_type"], "")
        self.assertEqual(actual["venue_type"], "")
        req = {"requirements": {"a": entry()}}
        self.assertEqual(requirement_checks({"timeline": [actual]}, req)[0]["status"], "unknown")

    def test_changed_goal_drops_old_meaning_unchanged_patch_preserves_it(self):
        existing = {"a": entry()}
        same = merge_requirement_patches(existing, {"a": {"strength": "preferred", "source_text": "只是偏好"}})
        self.assertEqual(same["a"]["capability_map"], existing["a"]["capability_map"])
        changed = merge_requirement_patches(existing, {"a": {"values": ["潜水"], "source_text": "换潜水"}})
        self.assertEqual(changed["a"]["capability_map"], {})

    def test_frozen_snapshot_keeps_interpretation_and_no_mutable_alias(self):
        req = {"requirements": {"a": entry()}}
        snapshot = make_requirement_snapshot(req, {})
        req["requirements"]["a"]["capability_map"]["KTV唱歌"] = "cinema"
        restored = snapshot_request(snapshot)
        self.assertEqual(condition_for(restored["requirements"]["a"], "KTV唱歌")["capability_id"], "singing")

    def test_candidate_selection_and_final_assessment_use_same_policy(self):
        requirement = entry()
        self.assertTrue(candidate_supports(requirement, "KTV唱歌", {"name": "测试", "type": "体育休闲服务;KTV"}))
        self.assertFalse(candidate_supports(requirement, "KTV唱歌", {"name": "KTV", "type": "餐饮服务"}))


class AssistantSemanticBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store = PlanningSessionStore(Path(self.tmp.name) / "sessions.db")
        self.request = {"message": "我和另一半想一展歌喉", "city": "测试城", "date": "2026-10-10", "start_time": "14:00", "duration_hours": 3}
        self.session = self.store.create_session(user_id="synthetic", original_request=self.request)

    def test_facts_and_meaning_are_reviewable_not_just_reply_or_automatic_commit(self):
        requirement = entry("一展歌喉")
        model = Mock(return_value={"reply": "理解为两人，待你确认。", "fact_updates": {"group_size": {
            "value": 2, "source_text": "我和另一半", "certainty": "inferred"}}, "requirement_updates": {"a": requirement}})
        result = PlanningWorkflow(self.store, model).chat(self.session.session_id, "请整理需求")
        draft = result["proposal"]["clarification"]
        self.assertEqual(draft["group_size"], 2)
        self.assertEqual(draft["requirements"]["a"]["capability_map"], {"一展歌喉": "singing"})
        self.assertFalse(self.store.get_session(self.session.session_id).confirmed_constraints)
        self.assertIn("capability_catalog", model.call_args.args[2])

    def test_missing_semantic_mapping_is_repaired_not_silently_literal(self):
        bad = entry("一展歌喉"); bad.pop("capability_map")
        model = Mock(side_effect=[{"reply": "整理了", "requirement_updates": {"a": bad}},
                                 {"reply": "整理了", "requirement_updates": {"a": entry("一展歌喉")}}])
        result = PlanningWorkflow(self.store, model).chat(self.session.session_id, "请整理需求")
        self.assertEqual(model.call_count, 2)
        self.assertEqual(result["proposal"]["clarification"]["requirements"]["a"]["capability_map"], {"一展歌喉": "singing"})

    def test_fabricated_fact_source_and_invalid_types_get_no_state_write(self):
        for fact in ({"value": 2, "source_text": "四位同学"}, {"value": "两位", "source_text": "我和另一半"}):
            model = Mock(return_value={"reply": "猜测", "fact_updates": {"group_size": fact}})
            result = PlanningWorkflow(self.store, model).chat(self.session.session_id, "请整理需求")
            self.assertIsNone(result["proposal"])
            self.assertFalse(self.store.get_session(self.session.session_id).confirmed_constraints)

    def test_pending_frontend_draft_is_base_of_partial_requirement_updates(self):
        requirement = entry("一展歌喉")
        draft = {**self.request, "requirements": {"a": requirement}}
        model = Mock(return_value={"reply": "改为偏好", "requirement_updates": {"a": {"strength": "preferred", "source_text": "不强求唱歌"}}})
        result = PlanningWorkflow(self.store, model).chat(self.session.session_id, "不强求唱歌", ui_context={"draft_request": draft})
        saved = result["proposal"]["clarification"]["requirements"]["a"]
        self.assertEqual(saved["capability_map"], requirement["capability_map"])
        self.assertEqual(saved["strength"], "preferred")


if __name__ == "__main__":
    unittest.main()
