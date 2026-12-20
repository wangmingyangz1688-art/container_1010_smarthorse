"""HTTP workflow contracts on an isolated app, SQLite and offline providers."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import activity, planning_sessions, planning_workflow
from app.services.planning_session_store import PlanningSessionStore

try:
    from .test_planning_workflow import original_plan
    from .trace_isolation import start_trace_isolation
except ImportError:  # unittest discover -s tests
    from test_planning_workflow import original_plan
    from trace_isolation import start_trace_isolation


class PlanningWorkflowRouteTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.store = PlanningSessionStore(Path(temp_dir.name) / "sessions.sqlite3")
        for target in (
            "app.services.planning_session_store.get_planning_session_store",
            "app.services.planning_workflow.get_planning_session_store",
            "app.api.routes.planning_sessions.get_planning_session_store",
        ):
            patcher = patch(target, side_effect=lambda: self.store)
            patcher.start()
            self.addCleanup(patcher.stop)
        start_trace_isolation(self)
        self.llm = Mock(side_effect=AssertionError("Unexpected external model request"))
        self.planner = Mock(spec=["plan_activity"])
        self.planner.plan_activity.side_effect = lambda *args, **kwargs: deepcopy(original_plan())
        self.amap = Mock(side_effect=AssertionError("Unexpected external map request"))
        for target, kwargs in (
            ("app.services.planning_workflow.agent_json", {"new": self.llm}),
            ("app.agents.activity_planner_agent.get_activity_planner", {"return_value": self.planner}),
            ("app.api.routes.activity.get_activity_planner", {"return_value": self.planner}),
            ("app.services.amap_service.get_amap_service", {"new": self.amap}),
        ):
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        app = FastAPI()
        app.include_router(activity.router, prefix="/api")
        app.include_router(planning_sessions.router, prefix="/api")
        app.include_router(planning_workflow.router, prefix="/api")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        response = self.client.post("/api/activity/sessions", json={
            "user_id": "http-user", "original_request": {
                "message": "看展再吃饭", "city": "南京", "start_time": "09:00",
                "duration_hours": 5, "budget_limit": 300,
            },
        })
        self.assertEqual(response.status_code, 201)
        self.session_id = response.json()["data"]["session_id"]
        self.base = f"/api/activity/sessions/{self.session_id}"

    def test_draft_updates_assistant_context_without_persisting_until_confirmation(self):
        self.llm.side_effect = None
        self.llm.return_value = {"reply": "可以", "proposal": None}
        draft = {"message": "想在上海看电影", "city": "上海", "group_size": 4, "execution_mode": "agent"}
        response = self.client.post(self.base + "/assistant", json={"message": "帮我看看", "draft_request": draft})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.llm.call_args.args[2]["current_request"], draft)
        session = self.store.get_session(self.session_id)
        self.assertEqual(session.original_request["city"], "南京")
        self.assertEqual(session.confirmed_constraints, {})
        response = self.client.post(self.base + "/clarification", json={
            "draft_request": draft, "constraints": {"budget_limit": 200}, "feedback_text": "不要太吵",
        })
        self.assertEqual(response.status_code, 200, response.text)
        confirmed = response.json()["data"]["confirmed_constraints"]
        self.assertEqual(confirmed["city"], "上海")
        self.assertEqual(confirmed["group_size"], 4)
        self.assertEqual(confirmed["message"], "想在上海看电影\n用户补充：不要太吵")
        self.planner.plan_activity.assert_not_called()

    def test_result_chat_does_not_override_plan_context_with_draft(self):
        self.initial_version()
        self.llm.side_effect = None
        self.llm.return_value = {"reply": "这是一套南京方案", "proposal": None}
        response = self.client.post(self.base + "/assistant", json={
            "message": "解释方案", "draft_request": {"message": "去上海", "city": "上海"},
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("current_request", self.llm.call_args.args[2])
        self.assertEqual(self.llm.call_args.args[2]["current_plan"]["city"], "南京")

    def test_assistant_group_text_is_reviewable_number_not_422(self):
        self.llm.side_effect = None
        self.llm.return_value = {"reply": "请确认人数", "proposal": {
            "operation": "clarify_request", "derived_constraints": {"group_info": "4人"},
        }}
        response = self.client.post(self.base + "/assistant", json={"message": "我们4人"})
        self.assertEqual(response.status_code, 200, response.text)
        constraints = response.json()["data"]["proposal"]["clarification"]
        self.assertEqual(constraints, {"group_size": 4})
        self.assertEqual(self.store.get_session(self.session_id).confirmed_constraints, {})
        self.assertIsNone(self.store.get_session(self.session_id).pending_change_id)
        self.assertEqual(self.llm.call_count, 1)
        response = self.client.post(self.base + "/clarification", json={"constraints": constraints})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["confirmed_constraints"]["group_size"], 4)
        self.planner.plan_activity.assert_not_called()

    def test_invalid_model_constraints_repaired_once_before_returning(self):
        self.llm.side_effect = [
            {"reply": "收到", "proposal": {"operation": "clarify_request", "derived_constraints": {"group_info": "带老人"}}},
            {"reply": "请确认同行信息", "proposal": {"operation": "clarify_request", "derived_constraints": {"group_info": {"has_elderly": True}}}},
        ]
        response = self.client.post(self.base + "/assistant", json={"message": "带老人"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["proposal"]["clarification"], {"group_info": {"has_elderly": True}})
        self.assertEqual(self.llm.call_count, 2)
        self.assertIn("constraint_schema", self.llm.call_args.args[2])

    def test_repeated_invalid_model_output_asks_instead_of_raw_422(self):
        self.llm.side_effect = None
        self.llm.return_value = {"reply": "收到", "proposal": {
            "operation": "clarify_request", "derived_constraints": {"group_info": "带老人"},
        }}
        response = self.client.post(self.base + "/assistant", json={"message": "带老人"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["data"]["proposal"])
        self.assertNotIn("validation error", response.text)
        self.assertIn("当前方案没有改变", response.json()["data"]["reply"])
        self.assertEqual(self.llm.call_count, 2)
        session = self.store.get_session(self.session_id)
        self.assertEqual(session.confirmed_constraints, {})
        self.assertEqual(len(session.recent_messages), 2)

    def test_after_plan_people_change_requires_confirmation(self):
        version = self.initial_version()
        self.llm.side_effect = None
        self.llm.return_value = {"reply": "请确认调整", "proposal": {
            "operation": "full_replan", "derived_constraints": {"group_info": "4人"},
        }}
        response = self.client.post(self.base + "/assistant", json={"message": "改成4人"})
        self.assertEqual(response.status_code, 200, response.text)
        proposal = response.json()["data"]["proposal"]
        self.assertEqual(proposal["change"]["derived_constraints"], {"group_size": 4})
        self.assertEqual(proposal["phase"], "pending_confirmation")
        self.assertEqual(self.store.get_current_plan_version(self.session_id).version_id, version["version_id"])
        self.planner.plan_activity.assert_not_called()

    def test_repeated_group_clarification_preserves_prior_details(self):
        for data in ({"group_info": {"dietary_restrictions": ["海鲜过敏"]}},
                     {"group_info": {"has_elderly": True}}):
            response = self.client.post(self.base + "/clarification", json={"constraints": data})
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["confirmed_constraints"]["group_info"],
                         {"dietary_restrictions": ["海鲜过敏"], "has_elderly": True})

    def test_single_stop_and_acceptance_cannot_silently_change_global_group(self):
        self.initial_version()
        self.llm.side_effect = None
        for operation in ("replace_item", "accept_plan"):
            with self.subTest(operation=operation):
                self.llm.return_value = {"reply": "请确认", "proposal": {
                    "operation": operation, "target_item_id": "target",
                    "derived_constraints": {"group_size": 4},
                }}
                response = self.client.post(self.base + "/assistant", json={"message": "改成4人"})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIsNone(response.json()["data"]["proposal"])
                self.assertIsNone(self.store.get_session(self.session_id).pending_change_id)
        self.planner.plan_activity.assert_not_called()

    def test_bad_model_target_becomes_clarification_without_execution(self):
        self.initial_version()
        self.llm.side_effect = None
        self.llm.return_value = {"reply": "更换", "proposal": {
            "operation": "replace_item", "target_item_id": "nonexistent",
        }}
        response = self.client.post(self.base + "/assistant", json={"message": "换一家"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["data"]["proposal"])
        self.assertIsNone(self.store.get_session(self.session_id).pending_change_id)
        self.planner.plan_activity.assert_not_called()

    def initial_version(self):
        response = self.client.post(self.base + "/versions", json={"plan": original_plan()})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["data"]

    def proposal(self, version_id, operation="full_replan", **kwargs):
        response = self.client.post(self.base + "/proposals", json={
            "operation": operation, "base_plan_version_id": version_id,
            "feedback_text": "更安静一些", **kwargs,
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["phase"], "pending_confirmation")
        return response.json()["data"]["change"]["change_id"]

    def execute_and_wait(self, change_id):
        path = self.base + f"/changes/{change_id}"
        response = self.client.post(path + "/execute")
        self.assertEqual(response.status_code, 202, response.text)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, response.text)
            state = response.json()["data"]
            if state["phase"] != "running":
                self.assertEqual(state["phase"], "preview", state)
                return state
            time.sleep(0.01)
        self.fail("Workflow did not finish in three seconds")

    def test_stale_version_returns_409_for_proposal_and_locks(self):
        first = self.initial_version()
        response = self.client.post(self.base + "/versions", json={
            "plan": {**original_plan(), "plan_id": "second"},
            "expected_current_version_id": first["version_id"],
        })
        self.assertEqual(response.status_code, 201)
        for suffix, data in (
            ("/proposals", {"operation": "full_replan"}),
            ("/locks", {"item_ids": ["target"]}),
        ):
            with self.subTest(endpoint=suffix):
                response = self.client.post(self.base + suffix, json={
                    **data, "base_plan_version_id": first["version_id"],
                })
                self.assertEqual(response.status_code, 409, response.text)
        self.planner.plan_activity.assert_not_called()

    def test_invalid_requests_return_422_and_missing_session_returns_404(self):
        version = self.initial_version()
        requests = [
            ("/proposals", {"operation": "replace_item", "target_item_id": "missing"}),
            ("/proposals", {"operation": "adjust_budget", "derived_constraints": {"budget_limit": -1}}),
            ("/proposals", {"operation": "adjust_time", "derived_constraints": {"start_time": "25:00"}}),
            ("/proposals", {"operation": "unknown"}),
            ("/locks", {"item_ids": ["inbound"]}),
            ("/assistant", {"message": ""}),
        ]
        for suffix, data in requests:
            with self.subTest(data=data):
                response = self.client.post(self.base + suffix, json={
                    **data, "base_plan_version_id": version["version_id"],
                })
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.client.get("/api/activity/sessions/missing/state").status_code, 404)
        self.assertEqual(self.client.get(self.base + "/changes/missing").status_code, 404)
        self.planner.plan_activity.assert_not_called()

    def test_execute_preview_apply_and_accept_preserve_http_lifecycle(self):
        version = self.initial_version()
        change_id = self.proposal(version["version_id"], "adjust_budget", derived_constraints={"budget_limit": 180})
        self.planner.plan_activity.assert_not_called()
        self.assertEqual(self.client.post(self.base + f"/changes/{change_id}/apply").status_code, 422)
        preview = self.execute_and_wait(change_id)
        self.assertIsNotNone(preview["preview_plan"])
        self.assertEqual(self.store.get_session(self.session_id).current_plan_version, 1)
        response = self.client.post(self.base + f"/changes/{change_id}/apply")
        self.assertEqual(response.status_code, 200, response.text)
        applied = response.json()["data"]
        self.assertEqual(applied["plan"]["plan_version"], 2)
        self.assertEqual(applied["state"]["session"]["confirmed_constraints"]["budget_limit"], 180)
        self.assertIsNone(applied["state"]["pending_change"])
        repeated = self.client.post(self.base + f"/changes/{change_id}/apply")
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.json()["data"]["plan"]["plan_version_id"], applied["plan"]["plan_version_id"])
        accept_id = self.proposal(applied["plan"]["plan_version_id"], "accept_plan")
        self.execute_and_wait(accept_id)
        accepted = self.client.post(self.base + f"/changes/{accept_id}/apply")
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(accepted.json()["data"]["state"]["session"]["status"], "confirmed")
        self.assertEqual(len(self.store.list_plan_versions(self.session_id)), 2)
        self.planner.plan_activity.assert_called_once()

    def test_cancel_preview_preserves_version_and_rejects_late_apply(self):
        version = self.initial_version()
        change_id = self.proposal(version["version_id"])
        self.execute_and_wait(change_id)
        response = self.client.post(self.base + f"/changes/{change_id}/cancel")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["data"]["pending_change"])
        self.assertEqual(response.json()["data"]["plan"]["plan_version_id"], version["version_id"])
        response = self.client.post(self.base + f"/changes/{change_id}/apply")
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(len(self.store.list_plan_versions(self.session_id)), 1)

    def test_session_get_and_state_restore_preview_after_store_reopen(self):
        version = self.initial_version()
        change_id = self.proposal(version["version_id"])
        before = self.execute_and_wait(change_id)
        self.store = PlanningSessionStore(self.store.path)
        session = self.client.get(self.base)
        self.assertEqual(session.status_code, 200, session.text)
        self.assertEqual(session.json()["data"]["current_plan_version"]["version_id"], version["version_id"])
        state = self.client.get(self.base + "/state")
        self.assertEqual(state.status_code, 200, state.text)
        pending = state.json()["data"]["pending_change"]
        self.assertEqual(pending["phase"], "preview")
        self.assertEqual(pending["preview_plan"], before["preview_plan"])
        self.assertEqual(pending["diff"], before["diff"])
        self.planner.plan_activity.assert_called_once()

    def test_assistant_proposal_records_user_message_once_without_execution(self):
        self.initial_version()
        self.llm.side_effect = None
        self.llm.return_value = {
            "reply": "请确认后开始替换。",
            "proposal": {"operation": "replace_item", "target_item_id": "target"},
        }
        message = "请换一家安静的展览馆"
        response = self.client.post(self.base + "/assistant", json={"message": message})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["proposal"]["phase"], "pending_confirmation")
        history = self.store.get_session(self.session_id).recent_messages
        self.assertEqual([m["content"] for m in history if m["role"] == "user"], [message])
        self.assertEqual(len(self.store.list_plan_versions(self.session_id)), 1)
        self.planner.plan_activity.assert_not_called()
        self.amap.assert_not_called()

    def test_initial_sse_complete_persists_plan_in_requested_session(self):
        response = self.client.post("/api/activity/plan/stream", json={
            "message": "看展再吃饭", "city": "南京", "user_id": "http-user",
            "session_id": self.session_id,
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        self.assertEqual([e["type"] for e in events], ["complete"])
        plan = events[0]["data"]
        self.assertEqual(plan["session_id"], self.session_id)
        self.assertEqual(plan["plan_version"], 1)
        reopened = PlanningSessionStore(self.store.path)
        stored = reopened.get_current_plan_version(self.session_id)
        self.assertEqual(stored.version_id, plan["plan_version_id"])
        self.assertEqual(stored.plan["timeline"], plan["timeline"])
        self.assertEqual(stored.run_id, events[0]["run_id"])
        self.assertEqual(self.client.get(self.base + "/state").json()["data"]["plan"]["plan_version_id"], stored.version_id)

    def test_existing_session_initial_requests_return_409(self):
        version = self.initial_version()
        for endpoint in ("/api/activity/plan", "/api/activity/plan/stream"):
            with self.subTest(endpoint=endpoint):
                response = self.client.post(endpoint, json={
                    "message": "再次生成初始方案", "user_id": "http-user",
                    "session_id": self.session_id,
                })
                self.assertEqual(response.status_code, 409, response.text)
                self.assertIn("已有方案", response.json()["detail"])
        self.assertEqual(self.store.get_session(self.session_id).current_plan_version_id, version["version_id"])
        self.assertEqual(len(self.store.list_plan_versions(self.session_id)), 1)
        self.planner.plan_activity.assert_not_called()

    def test_execute_rejects_stale_version_and_requires_confirmed_current_plan(self):
        first = self.initial_version()
        current = self.store.append_plan_version(
            session_id=self.session_id,
            plan={**original_plan(), "plan_id": "current-plan"},
            expected_current_version_id=first["version_id"],
        )
        self.store.update_session_context(self.session_id, status="confirmed")
        response = self.client.post("/api/activity/execute", json={
            "plan_id": first["plan_id"], "action_ids": [],
            "plan": {**first["plan"], "session_id": self.session_id,
                     "plan_version_id": first["version_id"]},
        })
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("方案已经更新", response.json()["detail"])
        payload = {
            "plan_id": current.plan_id, "action_ids": [],
            "plan": {**current.plan, "session_id": self.session_id,
                     "plan_version_id": current.version_id},
        }
        self.store.update_session_context(self.session_id, status="reviewing")
        self.assertEqual(self.client.post("/api/activity/execute", json=payload).status_code, 409)
        self.store.update_session_context(self.session_id, status="confirmed")
        self.assertEqual(self.client.post("/api/activity/execute", json=payload).status_code, 200)
        self.proposal(current.version_id)
        self.store.update_session_context(self.session_id, status="confirmed")
        self.assertEqual(self.client.post("/api/activity/execute", json=payload).status_code, 409)
        self.planner.plan_activity.assert_not_called()

    def test_feedback_records_session_message_without_creating_change(self):
        version = self.initial_version()
        message = "喜欢这里安静的氛围"
        response = self.client.post(self.base + "/feedback", json={
            "message": message, "item_id": "target",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["data"]["recorded"])
        self.store = PlanningSessionStore(self.store.path)
        session = self.client.get(self.base).json()["data"]["session"]
        self.assertEqual(session["recent_messages"], [{
            "role": "user", "content": "关于旧展览馆的反馈：" + message,
        }])
        self.assertIsNone(session["pending_change_id"])
        self.assertEqual(session["current_plan_version_id"], version["version_id"])
        with self.store._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM change_requests").fetchone()[0], 0)
        self.assertEqual(len(self.store.list_plan_versions(self.session_id)), 1)
        self.llm.assert_not_called()
        self.planner.plan_activity.assert_not_called()

    def test_initial_sse_without_session_creates_recoverable_session(self):
        response = self.client.post("/api/activity/plan/stream", json={
            "message": "看展再吃饭", "city": "南京", "user_id": "http-user",
        })
        self.assertEqual(response.status_code, 200, response.text)
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        self.assertEqual(events[-1]["type"], "complete", events)
        plan = events[-1]["data"]
        recovered = self.client.get(f"/api/activity/sessions/{plan['session_id']}/state")
        self.assertEqual(recovered.status_code, 200)
        self.assertEqual(recovered.json()["data"]["session"]["user_id"], "http-user")
        self.assertEqual(recovered.json()["data"]["plan"]["plan_version_id"], plan["plan_version_id"])


if __name__ == "__main__":
    unittest.main()
