"""Offline conversation -> snapshot -> execution -> approval contracts."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from app.models.requirement_snapshot import make_requirement_snapshot, snapshot_request
from app.services.planning_session_store import PlanningSessionStore, PlanVersionConflict
from app.services.planning_workflow import PlanningWorkflow, prepare_initial_session, persist_initial_plan
try:
    from .test_planning_workflow import original_plan
except ImportError:
    from test_planning_workflow import original_plan


class RequirementUnificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = PlanningSessionStore(Path(temp.name) / "sessions.db")
        self.request = {"message": "一个人看展吃饭", "city": "南京", "group_size": 1}
        self.session = self.store.create_session(user_id="test", original_request=self.request)
        self.version = self.store.append_plan_version(session_id=self.session.session_id, plan=original_plan())

    def proposal(self, **constraints):
        return PlanningWorkflow(self.store).propose(self.session.session_id, {
            "operation": "full_replan", "base_plan_version_id": self.version.version_id,
            "feedback_text": "改到江宁区", "derived_constraints": constraints,
        })["change"]["change_id"]

    def test_snapshot_preserves_cuisine_and_survives_restart(self):
        self.store.merge_requirement_updates(self.session.session_id, {"cuisine": {
            "kind": "food", "values": ["湘菜"], "source_text": "吃湘菜"}})
        change = self.proposal(district="江宁区")
        reopened = PlanningSessionStore(self.store.path)
        frozen = reopened.workflow(change)["checkpoint"]["requirement_snapshot"]
        self.assertEqual(frozen["request"]["district"], "江宁区")
        self.assertEqual(frozen["request"]["requirements"]["cuisine"]["values"], ["湘菜"])
        copied = snapshot_request(frozen)
        copied["requirements"]["cuisine"]["values"] = ["寿司"]
        self.assertEqual(reopened.workflow(change)["checkpoint"]["requirement_snapshot"], frozen)

    def test_changed_requirements_block_stale_execution(self):
        change = self.proposal()
        self.store.update_session_context(self.session.session_id, confirmed_constraints={"group_size": 4})
        with self.assertRaises(PlanVersionConflict):
            self.store.claim_change(change)

    def test_changed_requirements_block_stale_preview_commit(self):
        change = self.proposal()
        self.store.claim_change(change)
        self.store.save_checkpoint(change, {"preview_plan": original_plan()}, "preview")
        self.store.update_session_context(self.session.session_id, confirmed_constraints={"group_size": 4})
        with self.assertRaises(PlanVersionConflict):
            self.store.commit_change(change)
        self.assertEqual(self.store.get_current_plan_version(self.session.session_id).version_id, self.version.version_id)

    def test_checkpoints_cannot_drop_or_overwrite_snapshot(self):
        change = self.proposal()
        self.store.claim_change(change)
        self.store.save_checkpoint(change, {"stage": "search"})
        frozen = self.store.workflow(change)["checkpoint"]["requirement_snapshot"]
        altered = deepcopy(frozen)
        altered["request"]["city"] = "上海"
        with self.assertRaises(ValueError):
            self.store.save_checkpoint(change, {"requirement_snapshot": altered})
        with self.assertRaises(ValueError):
            snapshot_request(altered)

    def test_invalid_field_asks_specific_question_and_continues_after_restart(self):
        invalid = {"reply": "调整", "proposal": {"operation": "full_replan",
            "derived_constraints": {"group_size": "几个人", "district": "江宁区"}}}
        flow = PlanningWorkflow(self.store, Mock(return_value=invalid))
        answer = flow.chat(self.session.session_id, "换到江宁，我们几个人去")
        self.assertIn("一共几个人", answer["reply"])
        self.assertIsNone(answer["proposal"])
        self.assertEqual(self.store.get_session(self.session.session_id).confirmed_constraints, {})
        seen = []
        def model(purpose, prompt, context):
            seen.append(deepcopy(context))
            return {"reply": "按4人、江宁区准备预览", "proposal": {"operation": "full_replan",
                "derived_constraints": {"group_info": "4人", "district": "江宁区"}}}
        reopened = PlanningSessionStore(self.store.path)
        result = PlanningWorkflow(reopened, model).chat(self.session.session_id, "4人")
        self.assertIn("换到江宁", seen[0]["pending_clarification"]["source_text"])
        self.assertEqual(result["proposal"]["change"]["derived_constraints"]["group_size"], 4)
        self.assertIsNone(reopened.clarification(self.session.session_id))
        self.assertIn("换到江宁", result["proposal"]["change"]["feedback_text"])
        self.assertIn("4人", result["proposal"]["change"]["feedback_text"])

    def test_bad_target_does_not_partially_save_other_requirements(self):
        model = Mock(return_value={"reply": "收到", "requirement_updates": {"cuisine": {
            "kind": "food", "values": ["湘菜"], "source_text": "吃湘菜"}},
            "proposal": {"operation": "replace_item", "target_item_id": "imaginary"}})
        result = PlanningWorkflow(self.store, model).chat(self.session.session_id, "吃湘菜")
        self.assertIsNone(result["proposal"])
        self.assertIn("哪一站", result["reply"])
        self.assertEqual(self.store.get_session(self.session.session_id).confirmed_constraints, {})

    def test_partial_requirement_update_preserves_scope_and_exclusions(self):
        self.store.merge_requirement_updates(self.session.session_id, {"cuisine": {
            "kind": "food", "values": ["湘菜"], "excluded": ["淮扬菜"],
            "scope": "after", "source_text": "午餐湘菜不要淮扬菜"}})
        self.store.merge_requirement_updates(self.session.session_id, {"cuisine": {
            "values": ["川菜"], "source_text": "改吃川菜"}})
        value = self.store.get_session(self.session.session_id).confirmed_constraints["requirements"]["cuisine"]
        self.assertEqual(value["scope"], "after")
        self.assertEqual(value["excluded"], ["淮扬菜"])
        self.assertEqual(value["values"], ["川菜"])

    def test_contradictory_requirement_does_not_write(self):
        with self.assertRaises(ValueError):
            self.store.merge_requirement_updates(self.session.session_id, {"cuisine": {
                "kind": "food", "values": ["湘菜"], "excluded": ["湘菜"], "source_text": "湘菜"}})
        self.assertEqual(self.store.get_session(self.session.session_id).confirmed_constraints, {})

    def test_stale_assistant_cannot_create_proposal_using_new_requirements(self):
        revision = make_requirement_snapshot(self.request, {})["revision"]
        self.store.update_session_context(self.session.session_id, confirmed_constraints={"group_size": 4})
        with self.assertRaises(PlanVersionConflict):
            self.store.create_change_request(session_id=self.session.session_id,
                operation="full_replan", base_plan_version_id=self.version.version_id,
                expected_requirement_revision=revision)
        self.assertIsNone(self.store.get_session(self.session.session_id).pending_change_id)

    def test_user_can_cancel_clarification_without_calling_model(self):
        flow = PlanningWorkflow(self.store, Mock(return_value={"reply": "调整", "proposal": {
            "operation": "adjust_budget", "derived_constraints": {"budget_limit": -20}}}))
        flow.chat(self.session.session_id, "预算负20")
        model = Mock(side_effect=AssertionError("must not call model"))
        result = PlanningWorkflow(self.store, model).chat(self.session.session_id, "取消澄清")
        self.assertIsNone(result["proposal"])
        self.assertIsNone(self.store.clarification(self.session.session_id))

    def test_initial_snapshot_uses_confirmed_draft_and_rejects_late_change(self):
        session = self.store.create_session(user_id="test", original_request={"city": "上海"})
        with patch("app.services.planning_workflow.get_planning_session_store", return_value=self.store):
            request = prepare_initial_session({"user_id": "test", "city": "南京", "group_size": 1}, session.session_id)
            self.assertEqual(request["requirement_snapshot"]["request"]["city"], "南京")
            self.store.update_session_context(session.session_id, confirmed_constraints={"city": "北京"})
            with self.assertRaises(PlanVersionConflict):
                persist_initial_plan(request, original_plan())


if __name__ == "__main__":
    unittest.main()
