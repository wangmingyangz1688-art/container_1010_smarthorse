"""Durable workflow regressions; all provider and model calls stay offline."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.models.schemas import POIInfo
from app.services.planning_session_store import PlanVersionConflict, PlanningSessionStore
from app.services.planning_workflow import PlanningWorkflow


def original_plan():
    def stop(item_id, name, start, end, longitude, activity_type="play"):
        return {
            "item_id": item_id, "activity_type": activity_type,
            "title": name, "venue_name": name, "poi_id": "poi-" + item_id,
            "venue_address": "南京市鼓楼区测试路1号",
            "venue_location": {"longitude": longitude, "latitude": 32.06},
            "start_time": start, "end_time": end, "estimated_cost": 30,
            "description": "保留的活动说明", "poi_grounding_status": "locked",
        }

    def leg(item_id, start, end):
        return {
            "item_id": item_id, "activity_type": "transport", "title": "步行",
            "start_time": start, "end_time": end, "transportation": "步行",
            "estimated_cost": 0, "travel_minutes": 10,
        }

    timeline = [
        stop("before", "清晨公园", "09:00", "10:00", 118.78),
        leg("inbound", "10:00", "10:10"),
        stop("target", "旧展览馆", "10:10", "12:00", 118.79),
        leg("outbound", "12:00", "12:10"),
        stop("after", "午间餐厅", "12:10", "13:10", 118.80, "eat"),
    ]
    for order, item in enumerate(timeline, 1):
        item["order"] = order
    timeline[2].update(
        expected_keyword="美术馆", hard_requirement="美术馆", description="旧展览馆限时特展旧说明",
        image_url="https://example.invalid/old-image.jpg", booking_url="old-ticket-url",
        tags=["旧场馆专属标签"],
    )
    return {
        "plan_id": "initial-plan", "city": "南京", "date": "2026-09-26",
        "start_time": "09:00", "end_time": "13:10", "timeline": timeline,
        "parsed_intent": {"group_size": 1}, "budget": {"total_estimated": 90},
        "executable_actions": [
            {"action_id": "old-ticket", "action_type": "buy_ticket", "item_id": "target",
             "description": "旧展览馆购票", "params": {"venue_name": "旧展览馆"}},
            {"action_id": "keep-meal", "action_type": "book_restaurant", "item_id": "after",
             "description": "预约午间餐厅", "params": {"restaurant_name": "午间餐厅"}},
        ],
        "share_message": "旧展览馆限时特展", "overall_tips": "旧展览馆购票提醒",
        "availability_snapshot": {"old-ticket": True},
        "exception_strategies": ["旧展览馆闭馆后去别处"],
    }


class PlanningWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = PlanningSessionStore(Path(self.temp_dir.name) / "sessions.sqlite3")
        self.request = {
            "message": "看展再吃饭", "city": "南京", "district": "鼓楼区",
            "date": "2026-09-26", "start_time": "09:00", "duration_hours": 5,
            "budget_limit": 300,
        }
        self.session = self.store.create_session(
            user_id="test-user", original_request=self.request,
            confirmed_constraints={"city": "南京"},
        )
        self.version = self.store.append_plan_version(
            session_id=self.session.session_id, plan=original_plan(),
        )
        self.llm = Mock(side_effect=AssertionError("Unexpected LLM call"))
        self.workflow = PlanningWorkflow(self.store, llm_call=self.llm)

    def change(self, operation="replace_item", **kwargs):
        return self.store.create_change_request(
            session_id=self.session.session_id, operation=operation,
            base_plan_version_id=self.version.version_id,
            target_item_id="target" if operation == "replace_item" else None,
            feedback_text="换一家安静些的展览馆", **kwargs,
        )

    def preview(self, operation="replace_item"):
        change = self.change(operation)
        self.assertTrue(self.store.claim_change(change.change_id))
        plan = deepcopy(self.version.plan)
        plan["plan_id"] = "preview-plan"
        plan["timeline"][2]["venue_name"] = "新展览馆"
        checkpoint = {
            "preview_plan": plan, "constraint_updates": {"budget_limit": 200},
            "diff": [{"item_id": "target"}], "stage": "修改预览已就绪",
            "warnings": ["开放时间需确认"],
        }
        self.assertTrue(self.store.save_checkpoint(change.change_id, checkpoint, "preview"))
        return change, checkpoint

    def assert_original_current(self):
        current = self.store.get_current_plan_version(self.session.session_id)
        self.assertEqual(current.version_id, self.version.version_id)
        self.assertEqual(current.plan, self.version.plan)
        self.assertEqual(len(self.store.list_plan_versions(self.session.session_id)), 1)

    def test_concurrent_claim_across_store_instances_succeeds_once(self):
        change = self.change()
        stores = [PlanningSessionStore(self.store.path) for _ in range(6)]
        barrier = threading.Barrier(len(stores))

        def claim(store):
            barrier.wait(timeout=5)
            return store.claim_change(change.change_id)

        with ThreadPoolExecutor(max_workers=len(stores)) as executor:
            results = list(executor.map(claim, stores))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 5)
        self.assertEqual(self.store.get_change_request(change.change_id).status, "executing")

    def test_stale_base_rejected_by_proposal_and_claim(self):
        change = self.change()
        second = self.store.append_plan_version(
            session_id=self.session.session_id,
            plan={"plan_id": "newer", "timeline": []},
            expected_current_version_id=self.version.version_id,
        )
        with self.assertRaises(PlanVersionConflict):
            self.store.claim_change(change.change_id)
        self.store.cancel_workflow(change.change_id)
        with self.assertRaises(PlanVersionConflict):
            self.workflow.propose(self.session.session_id, {
                "operation": "full_replan", "base_plan_version_id": self.version.version_id,
            })
        self.assertEqual(self.store.get_current_plan_version(self.session.session_id).version_id, second.version_id)

    def test_cancel_preview_preserves_plan_and_prevents_late_worker_writes(self):
        change, checkpoint = self.preview()
        self.store.cancel_workflow(change.change_id)
        self.assertFalse(self.store.save_checkpoint(change.change_id, checkpoint, "preview"))
        with self.assertRaises(ValueError):
            self.store.commit_change(change.change_id)
        self.assert_original_current()
        self.assertIsNone(self.store.get_session(self.session.session_id).pending_change_id)
        self.assertEqual(self.store.workflow(change.change_id)["phase"], "cancelled")

    def test_commit_is_idempotent_and_updates_version_constraints_and_status(self):
        change, _ = self.preview()
        version_id = self.store.commit_change(change.change_id)
        reopened = PlanningSessionStore(self.store.path)
        self.assertEqual(reopened.commit_change(change.change_id), version_id)
        versions = reopened.list_plan_versions(self.session.session_id)
        self.assertEqual(len(versions), 2)
        current = reopened.get_current_plan_version(self.session.session_id)
        self.assertEqual(current.parent_version_id, self.version.version_id)
        self.assertEqual(current.version_number, 2)
        self.assertEqual(current.plan["timeline"][2]["venue_name"], "新展览馆")
        session = reopened.get_session(self.session.session_id)
        self.assertEqual(session.confirmed_constraints, {"city": "南京", "budget_limit": 200})
        self.assertIsNone(session.pending_change_id)
        self.assertEqual(reopened.get_change_request(change.change_id).status, "applied")
        self.assertEqual(reopened.workflow(change.change_id)["phase"], "applied")

    def test_commit_rolls_back_all_writes_when_final_status_update_fails(self):
        change, _ = self.preview()
        with self.store._connect() as db:
            db.execute("""CREATE TRIGGER reject_apply BEFORE UPDATE OF status ON change_requests
                WHEN NEW.status = 'applied' BEGIN SELECT RAISE(ABORT, 'injected failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected failure"):
            self.store.commit_change(change.change_id)
        self.assert_original_current()
        session = self.store.get_session(self.session.session_id)
        self.assertEqual(session.confirmed_constraints, {"city": "南京"})
        self.assertEqual(session.pending_change_id, change.change_id)
        self.assertEqual(self.store.get_change_request(change.change_id).status, "executing")
        self.assertEqual(self.store.workflow(change.change_id)["phase"], "preview")
        with self.store._connect() as db:
            db.execute("DROP TRIGGER reject_apply")
        self.assertIsNotNone(self.store.commit_change(change.change_id))
        self.assertEqual(len(self.store.list_plan_versions(self.session.session_id)), 2)

    def test_stale_preview_cannot_overwrite_newer_plan(self):
        change, _ = self.preview()
        second = self.store.append_plan_version(
            session_id=self.session.session_id, plan={"plan_id": "newer", "timeline": []},
            expected_current_version_id=self.version.version_id,
        )
        with self.assertRaises(PlanVersionConflict):
            self.store.commit_change(change.change_id)
        self.assertEqual(self.store.get_current_plan_version(self.session.session_id).version_id, second.version_id)
        self.assertEqual(len(self.store.list_plan_versions(self.session.session_id)), 2)

    def test_reopened_store_restores_preview_without_recomputing(self):
        change, checkpoint = self.preview()
        reopened = PlanningSessionStore(self.store.path)
        workflow = PlanningWorkflow(reopened, llm_call=self.llm)
        result = workflow.snapshot(self.session.session_id)
        pending = result["pending_change"]
        self.assertEqual(pending["change"]["change_id"], change.change_id)
        self.assertEqual(pending["phase"], "preview")
        self.assertEqual(pending["preview_plan"], checkpoint["preview_plan"])
        self.assertEqual(pending["diff"], checkpoint["diff"])
        self.assertEqual(pending["warnings"], checkpoint["warnings"])
        self.assertEqual(result["plan"]["plan_version_id"], self.version.version_id)
        self.llm.assert_not_called()

    def test_accept_plan_confirms_existing_version_without_appending(self):
        change = self.change("accept_plan")
        self.store.claim_change(change.change_id)
        self.workflow.run(change.change_id)
        self.assert_original_current()
        self.assertEqual(self.store.commit_change(change.change_id), self.version.version_id)
        self.assertEqual(self.store.commit_change(change.change_id), self.version.version_id)
        self.assert_original_current()
        self.assertEqual(self.store.get_session(self.session.session_id).status, "confirmed")
        self.llm.assert_not_called()

    def replacement_providers(self):
        poi = POIInfo(
            id="new-poi", name="南京静观美术馆", type="科教文化服务;美术馆",
            typecode="140400", address="南京市鼓楼区新街路8号",
            location={"longitude": 118.795, "latitude": 32.06}, city="南京市", district="鼓楼区",
        )
        amap = Mock(spec=["search_poi", "complete_agent_search_pois", "search_poi_rest",
                          "_poi_has_planning_evidence", "plan_route_by_coordinates", "plan_route"])
        amap.search_poi.return_value = [poi]
        amap.complete_agent_search_pois.side_effect = lambda pois, **kwargs: list(pois)
        amap.search_poi_rest.return_value = []
        amap.plan_route_by_coordinates.side_effect = [
            SimpleNamespace(success=True, data={"duration_seconds": 15 * 60}),
            SimpleNamespace(success=True, data={"duration_seconds": 20 * 60}),
        ]
        self.llm.side_effect = [
            {"keyword": "展览馆"},
            {"poi_id": "new-poi", "reason": "候选位于鼓楼区，适合本次看展安排", "estimated_cost": 20},
        ]
        return amap

    def test_real_replacement_preserves_other_stops_and_identity_without_old_ticket_copy(self):
        change = self.change()
        self.store.update_session_context(self.session.session_id, locked_item_ids=["before", "after"])
        self.store.claim_change(change.change_id)
        amap = self.replacement_providers()
        with patch("app.services.amap_service.get_amap_service", return_value=amap):
            self.workflow.run(change.change_id)
        result = self.workflow.change_snapshot(self.session.session_id, change.change_id)
        self.assertEqual(result["phase"], "preview", result["error"])
        preview = result["preview_plan"]
        self.assert_original_current()
        self.assertEqual(preview["timeline"][0], self.version.plan["timeline"][0])
        self.assertEqual(preview["timeline"][4], self.version.plan["timeline"][4])
        self.assertEqual([i["item_id"] for i in preview["timeline"]],
                         [i["item_id"] for i in self.version.plan["timeline"]])
        replacement = preview["timeline"][2]
        self.assertEqual(replacement["poi_id"], "new-poi")
        self.assertEqual(replacement["venue_name"], "南京静观美术馆")
        self.assertEqual(replacement["start_time"], "10:15")
        self.assertEqual(replacement["end_time"], "11:50")
        for stale in ("旧展览馆", "旧场馆专属标签", "old-ticket", "old-image", "old-ticket-url"):
            self.assertNotIn(stale, json.dumps(preview, ensure_ascii=False))
        self.assertEqual(preview["executable_actions"], [self.version.plan["executable_actions"][1]])
        self.assertIn("quality_report", preview)
        self.assertEqual(amap.plan_route_by_coordinates.call_count, 2)
        self.assertEqual(amap.plan_route_by_coordinates.call_args_list[0].args,
                         (118.78, 32.06, 118.795, 32.06))
        self.assertEqual(amap.plan_route_by_coordinates.call_args_list[1].args,
                         (118.795, 32.06, 118.80, 32.06))
        amap.search_poi.assert_called_once_with("展览馆", "南京", raise_on_error=True)
        amap.search_poi_rest.assert_not_called()
        self.assertEqual(self.llm.call_count, 2)

    def test_replacement_preserves_original_expected_keyword_and_hard_requirement(self):
        change = self.change()
        self.store.claim_change(change.change_id)
        amap = self.replacement_providers()
        with patch("app.services.amap_service.get_amap_service", return_value=amap):
            self.workflow.run(change.change_id)
        state = self.store.workflow(change.change_id)
        self.assertEqual(state["phase"], "preview", state["error"])
        original = self.version.plan["timeline"][2]
        replacement = state["checkpoint"]["preview_plan"]["timeline"][2]
        self.assertNotEqual(state["checkpoint"]["search_keyword"], original["expected_keyword"])
        self.assertEqual(replacement["expected_keyword"], original["expected_keyword"])
        self.assertEqual(replacement["hard_requirement"], original["hard_requirement"])
        self.assert_original_current()

    def test_recovery_detects_reused_pid_and_preserves_checkpoint(self):
        change = self.change()
        with patch("app.services.planning_workflow_store.process_identity", return_value="boot:old-worker"):
            self.assertTrue(self.store.claim_change(change.change_id))
        checkpoint = {"search_keyword": "美术馆", "candidates": [{"id": "saved-candidate"}],
                      "stage": "正在选择替代站点"}
        self.assertTrue(self.store.save_checkpoint(change.change_id, checkpoint))
        before = self.store.workflow(change.change_id)
        self.assertEqual(before["owner_identity"], "boot:old-worker")
        reopened = PlanningSessionStore(self.store.path)
        with patch("app.services.planning_workflow_store.os.kill") as probe, patch(
            "app.services.planning_workflow_store.process_identity", return_value="boot:new-worker"
        ) as identity:
            state = reopened.recover_interrupted_change(change.change_id)
        probe.assert_called_once_with(before["owner_pid"], 0)
        identity.assert_called_once_with(before["owner_pid"])
        self.assertEqual(state["owner_pid"], before["owner_pid"])
        self.assertEqual(state["phase"], "failed")
        self.assertEqual(state["checkpoint"], before["checkpoint"])
        for key, value in checkpoint.items():
            self.assertEqual(state["checkpoint"][key], value)
        self.assertIn("requirement_snapshot", state["checkpoint"])
        self.assertIn("服务中断", state["error"])
        self.assertEqual(reopened.get_change_request(change.change_id).status, "failed")
        self.assert_original_current()

    def test_route_failure_preserves_original_and_retry_reuses_saved_search(self):
        change = self.change()
        self.store.claim_change(change.change_id)
        amap = self.replacement_providers()
        amap.plan_route_by_coordinates.side_effect = [SimpleNamespace(success=False, data=None, retryable=False, error_code="TOOL_INVALID_RESPONSE")]
        with patch("app.services.amap_service.get_amap_service", return_value=amap):
            self.workflow.run(change.change_id)
        state = self.store.workflow(change.change_id)
        self.assertEqual(state["phase"], "failed")
        self.assertIn("路线查询失败", state["error"])
        self.assertNotIn("preview_plan", state["checkpoint"])
        self.assert_original_current()
        self.assertTrue(self.store.claim_change(change.change_id))
        amap.plan_route_by_coordinates.side_effect = [
            SimpleNamespace(success=True, data={"duration_seconds": 600}),
            SimpleNamespace(success=True, data={"duration_seconds": 600}),
        ]
        with patch("app.services.amap_service.get_amap_service", return_value=amap):
            self.workflow.run(change.change_id)
        self.assertEqual(self.store.workflow(change.change_id)["phase"], "preview")
        self.assertEqual(self.llm.call_count, 2)
        amap.search_poi.assert_called_once()
        self.assert_original_current()

    def test_no_evidenced_candidate_preserves_original(self):
        change = self.change()
        self.store.claim_change(change.change_id)
        amap = self.replacement_providers()
        amap.search_poi.return_value = []
        with patch("app.services.amap_service.get_amap_service", return_value=amap):
            self.workflow.run(change.change_id)
        self.assertEqual(self.store.workflow(change.change_id)["phase"], "failed")
        self.assert_original_current()
        self.assertEqual(amap.search_poi_rest.call_count, 2)
        amap.plan_route_by_coordinates.assert_not_called()

    def test_assistant_question_only_records_conversation(self):
        self.llm.side_effect = None
        self.llm.return_value = {"reply": "交通时间来自路线查询。", "proposal": None}
        with patch.object(self.workflow, "run") as run, patch.object(self.workflow, "start") as start:
            answer = self.workflow.chat(self.session.session_id, "为什么这段交通需要十分钟？")
        self.assertIsNone(answer["proposal"])
        self.assert_original_current()
        session = self.store.get_session(self.session.session_id)
        self.assertIsNone(session.pending_change_id)
        self.assertEqual([message["role"] for message in session.recent_messages], ["user", "assistant"])
        with self.store._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM change_requests").fetchone()[0], 0)
        run.assert_not_called()
        start.assert_not_called()

    def test_assistant_proposal_requires_explicit_confirmation_before_execution(self):
        self.llm.side_effect = None
        self.llm.return_value = {
            "reply": "可以替换这一站，请确认修改。",
            "proposal": {"operation": "replace_item", "target_item_id": "target"},
        }
        with patch.object(self.workflow, "run") as run, patch.object(self.workflow, "start") as start:
            answer = self.workflow.chat(self.session.session_id, "请换一家安静的展览馆")
        self.assertEqual(answer["proposal"]["change"]["status"], "pending_confirmation")
        self.assertEqual(answer["proposal"]["phase"], "pending_confirmation")
        self.assert_original_current()
        run.assert_not_called()
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
