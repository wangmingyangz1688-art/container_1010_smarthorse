import asyncio
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from app.api.routes import activity
from app.models.schemas import ActivityRequest, ExecutionRequest
from app.services.plan_outcome import DEGRADED_ERROR_CODE
from app.services.planning_session_store import PlanningSessionStore

# 隔离工具放在同目录；discover 与包导入两种加载方式都要能用
try:
    from .trace_isolation import start_trace_isolation
except ImportError:  # pragma: no cover - discover 方式加载时
    from trace_isolation import start_trace_isolation


class _FallbackPlanner:
    def plan_activity(self, _request, _progress_callback=None, *, run_state=None):
        return {
            "is_fallback": True,
            "fallback_reason": "planner_exception",
            "executable_actions": [{"action_id": "unsafe-fallback"}],
        }


class _SuccessPlanner:
    def plan_activity(self, _request, progress_callback=None, *, run_state=None):
        if progress_callback:
            progress_callback(
                {
                    "type": "progress",
                    "step": 1,
                    "total": 1,
                    "percent": 100,
                    "message": "planning",
                }
            )
        return {"plan_id": "plan-success", "is_fallback": False}


class _ControlledStopPlanner:
    def plan_activity(self, _request, progress_callback=None, *, run_state=None):
        run_state.request_cancel("test_control_stop")
        return {"plan_id": "must-not-deliver", "is_fallback": False}


class _BlockingProgressPlanner:
    def __init__(self):
        self.release = threading.Event()
        self.run_state = None

    def plan_activity(self, _request, progress_callback=None, *, run_state=None):
        self.run_state = run_state
        progress_callback(
            {
                "type": "progress",
                "step": 1,
                "total": 2,
                "percent": 50,
                "message": "blocking",
            }
        )
        self.release.wait(timeout=2)
        return {"plan_id": "plan-after-close", "is_fallback": False}


async def _consume_stream(response) -> str:
    chunks = []
    async for chunk in response.body_iterator:
        chunks.append(chunk.decode() if isinstance(chunk, bytes) else chunk)
    return "".join(chunks)


async def _close_stream_after_first_event(response, planner):
    iterator = response.body_iterator
    await anext(iterator)
    await iterator.aclose()
    snapshot_after_close = planner.run_state.control_snapshot
    planner.release.set()
    for _ in range(100):
        if planner.run_state.is_terminal:
            break
        await asyncio.sleep(0.01)
    return snapshot_after_close


def _parse_sse_events(body: str) -> list[dict]:
    return [
        json.loads(line.removeprefix("data: "))
        for line in body.splitlines()
        if line.startswith("data: ")
    ]



class DegradedRouteTests(unittest.TestCase):
    def setUp(self):
        # 直接调用路由函数不会经过 API 层 mock，因此必须显式关闭观测出口，
        # 否则开发机 .env 打开 TRACE_VIEWER_ENABLED 时，测试会把伪造的运行
        # 写进真实观测库（详见 tests/trace_isolation.py）。
        start_trace_isolation(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.session_store = PlanningSessionStore(Path(temp_dir.name) / "sessions.sqlite3")
        session_patch = patch(
            "app.services.planning_workflow.get_planning_session_store",
            return_value=self.session_store,
        )
        session_patch.start()
        self.addCleanup(session_patch.stop)
        self.request = ActivityRequest(message="测试降级语义")

    def test_non_stream_fallback_returns_503_without_plan(self):
        with patch.object(
            activity,
            "get_activity_planner",
            return_value=_FallbackPlanner(),
        ):
            response = asyncio.run(activity.plan_activity(self.request))

        payload = json.loads(response.body)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(payload["success"])
        self.assertTrue(payload["run_id"].startswith("run_"))
        self.assertNotEqual(payload["run_id"], DEGRADED_ERROR_CODE)
        self.assertEqual(payload["error_code"], DEGRADED_ERROR_CODE)
        self.assertNotIn("data", payload)

    def test_api_run_state_uses_mode_specific_configured_deadline(self):
        configured = unittest.mock.Mock()
        configured.get_planner_run_deadline_seconds.side_effect = {
            "fast": 12.0,
            "agent": 24.0,
        }.get

        with patch.object(activity, "get_settings", return_value=configured):
            fast = activity._create_agent_run_state(
                run_id="run-fast-policy",
                request={"execution_mode": "fast"},
            )
            agent = activity._create_agent_run_state(
                run_id="run-agent-policy",
                request={"execution_mode": "agent"},
            )

        self.assertEqual(
            fast.control.policy.total_deadline_seconds,
            12.0,
        )
        self.assertEqual(
            agent.control.policy.total_deadline_seconds,
            24.0,
        )
        self.assertEqual(
            configured.get_planner_run_deadline_seconds.call_args_list,
            [unittest.mock.call("fast"), unittest.mock.call("agent")],
        )

    def test_stream_fallback_emits_error_without_complete(self):
        with patch.object(
            activity,
            "get_activity_planner",
            return_value=_FallbackPlanner(),
        ):
            response = asyncio.run(activity.plan_activity_stream(self.request))
            body = asyncio.run(_consume_stream(response))
        events = _parse_sse_events(body)

        self.assertIn(f'"error_code": "{DEGRADED_ERROR_CODE}"', body)
        self.assertIn('"type": "error"', body)
        self.assertNotIn('"type": "complete"', body)
        self.assertNotIn("unsafe-fallback", body)
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["run_id"].startswith("run_"))

    def test_non_stream_success_associates_run_and_plan(self):
        with patch.object(
            activity,
            "get_activity_planner",
            return_value=_SuccessPlanner(),
        ):
            response = asyncio.run(activity.plan_activity(self.request))

        self.assertTrue(response.success)
        self.assertEqual(response.data["plan_id"], "plan-success")
        self.assertTrue(response.data["run_id"].startswith("run_"))

    def test_non_stream_control_stop_keeps_generic_degraded_contract(self):
        with patch.object(
            activity,
            "get_activity_planner",
            return_value=_ControlledStopPlanner(),
        ):
            response = asyncio.run(activity.plan_activity(self.request))

        payload = json.loads(response.body)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(payload["error_code"], DEGRADED_ERROR_CODE)
        self.assertNotIn("RUN_CANCELLED", response.body.decode())
        self.assertNotIn("test_control_stop", response.body.decode())
        self.assertNotIn("must-not-deliver", response.body.decode())

    def test_stream_success_uses_one_run_id_through_complete(self):
        with patch.object(
            activity,
            "get_activity_planner",
            return_value=_SuccessPlanner(),
        ):
            response = asyncio.run(activity.plan_activity_stream(self.request))
            body = asyncio.run(_consume_stream(response))

        events = _parse_sse_events(body)
        self.assertEqual(
            [event["type"] for event in events],
            ["progress", "complete"],
        )
        run_ids = {event["run_id"] for event in events}
        self.assertEqual(len(run_ids), 1)
        complete = events[-1]
        self.assertEqual(complete["data"]["plan_id"], "plan-success")

    def test_stream_close_requests_cooperative_run_cancellation(self):
        planner = _BlockingProgressPlanner()
        with patch.object(
            activity,
            "get_activity_planner",
            return_value=planner,
        ):
            response = asyncio.run(activity.plan_activity_stream(self.request))
            snapshot = asyncio.run(
                _close_stream_after_first_event(response, planner)
            )

        self.assertTrue(snapshot.stop_requested)
        self.assertEqual(snapshot.error_code, "RUN_CANCELLED")
        self.assertEqual(snapshot.reason, "sse_stream_closed")

    def test_execute_route_never_logs_raw_contact_phone(self):
        raw_phone = "13800138000"
        request = ExecutionRequest(
            plan_id="plan-log-test",
            plan={"executable_actions": []},
            action_ids=[],
            contact_name="测试联系人",
            contact_phone=raw_phone,
        )
        output = io.StringIO()

        with redirect_stdout(output):
            response = asyncio.run(activity.execute_actions(request))

        self.assertTrue(response.success)
        self.assertNotIn(raw_phone, output.getvalue())
        self.assertNotIn("测试联系人", output.getvalue())
        self.assertIn("138****8000", output.getvalue())


if __name__ == "__main__":
    unittest.main()
