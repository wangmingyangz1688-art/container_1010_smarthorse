import unittest

from app.agents.planner_harness import PlannerHarness
from app.agents.run_control import (
    RUN_DEADLINE_EXCEEDED_ERROR_CODE,
    RunControlPolicy,
)
from app.agents.run_state import AgentRunState
from app.services.plan_outcome import DEGRADED_ERROR_CODE
from app.services.run_trace import RunTrace, bind_run_trace


class _RecordingPlanner:
    def __init__(self, result=None, error=None, on_run=None):
        self.result = result
        self.error = error
        self.on_run = on_run
        self.requests = []
        self.run_states = []

    def plan_activity(self, request, progress_callback=None, *, run_state=None):
        self.requests.append(request)
        self.run_states.append(run_state)
        if progress_callback is not None:
            progress_callback({"type": "progress", "step": 1})
        if self.error is not None:
            raise self.error
        if self.on_run is not None:
            self.on_run(run_state)
        return self.result


class PlannerHarnessTests(unittest.TestCase):
    def test_success_result_and_progress_callback_are_forwarded_unchanged(self):
        result = {"plan_id": "plan-fast", "is_fallback": False}
        request = {"execution_mode": "fast"}
        planner = _RecordingPlanner(result=result)
        state = AgentRunState.create(run_id="run-fast", request=request)
        progress = []

        actual = PlannerHarness(planner).run(state, request, progress.append)

        self.assertIs(actual, result)
        self.assertIs(planner.requests[0], request)
        self.assertIs(planner.run_states[0], state)
        self.assertEqual(progress, [{"type": "progress", "step": 1}])
        self.assertEqual(state.status, "success")
        self.assertIs(state.result, result)
        self.assertEqual(state.effective_execution_mode, "fast")

    def test_fallback_result_is_recorded_as_degraded_but_still_returned(self):
        result = {
            "is_fallback": True,
            "fallback_reason": "planner_exception",
        }
        planner = _RecordingPlanner(result=result)
        state = AgentRunState.create(
            run_id="run-degraded",
            request={"execution_mode": "agent"},
        )

        actual = PlannerHarness(planner).run(
            state,
            {"execution_mode": "agent"},
        )

        self.assertIs(actual, result)
        self.assertEqual(state.status, "degraded")
        self.assertEqual(state.error_code, DEGRADED_ERROR_CODE)
        self.assertIs(state.result, result)

    def test_exception_is_recorded_and_re_raised_without_translation(self):
        failure = LookupError("planner failed")
        planner = _RecordingPlanner(error=failure)
        state = AgentRunState.create(
            run_id="run-error",
            request={"execution_mode": "agent"},
        )

        with self.assertRaises(LookupError) as raised:
            PlannerHarness(planner).run(
                state,
                {"execution_mode": "agent"},
            )

        self.assertIs(raised.exception, failure)
        self.assertEqual(state.status, "error")
        self.assertEqual(state.error_code, "LookupError")
        self.assertIsNone(state.result)

    def test_separate_runs_do_not_share_state(self):
        planner = _RecordingPlanner(result={"plan_id": "plan-shared"})
        first = AgentRunState.create(
            run_id="run-first",
            request={"execution_mode": "fast"},
        )
        second = AgentRunState.create(
            run_id="run-second",
            request={"execution_mode": "agent"},
        )

        PlannerHarness(planner).run(first, {"execution_mode": "fast"})

        self.assertEqual(first.status, "success")
        self.assertEqual(second.status, "created")
        self.assertNotEqual(first.run_id, second.run_id)
        self.assertNotEqual(
            first.effective_execution_mode,
            second.effective_execution_mode,
        )

    def test_final_control_gate_degrades_expired_success_and_emits_trace_once(self):
        now = [100.0]
        result = {"plan_id": "late-plan", "is_fallback": False}
        planner = _RecordingPlanner(
            result=result,
            on_run=lambda _state: now.__setitem__(0, 105.0),
        )
        state = AgentRunState.create(
            run_id="run-deadline",
            request={"execution_mode": "agent"},
            control_policy=RunControlPolicy(total_deadline_seconds=5.0),
            monotonic_clock=lambda: now[0],
        )
        trace = RunTrace(run_id=state.run_id, log_events=False)

        with bind_run_trace(trace):
            actual = PlannerHarness(planner).run(
                state,
                {"execution_mode": "agent"},
            )

        self.assertIs(actual, result)
        self.assertEqual(state.status, "degraded")
        self.assertEqual(
            state.error_code,
            RUN_DEADLINE_EXCEEDED_ERROR_CODE,
        )
        control_events = [
            event
            for event in trace.snapshot()
            if event["event"] == "run_control_stopped"
        ]
        self.assertEqual(len(control_events), 1)
        event = control_events[0]
        self.assertEqual(event["component"], "planner.control")
        self.assertEqual(
            event["error_code"],
            RUN_DEADLINE_EXCEEDED_ERROR_CODE,
        )
        self.assertEqual(event["metadata"]["execution_mode"], "agent")
        self.assertEqual(event["metadata"]["deadline_seconds"], 5.0)

    def test_control_stop_takes_precedence_over_generic_fallback_code(self):
        result = {
            "is_fallback": True,
            "fallback_reason": "sse_stream_closed",
        }

        def cancel(state):
            state.request_cancel("sse_stream_closed")

        state = AgentRunState.create(
            run_id="run-cancelled-fallback",
            request={"execution_mode": "agent"},
        )
        PlannerHarness(
            _RecordingPlanner(result=result, on_run=cancel)
        ).run(state, {"execution_mode": "agent"})

        self.assertEqual(state.status, "degraded")
        self.assertEqual(state.error_code, "RUN_CANCELLED")


if __name__ == "__main__":
    unittest.main()
