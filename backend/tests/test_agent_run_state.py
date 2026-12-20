import unittest

from app.agents.run_control import RunCancelledError, RunControlPolicy
from app.agents.run_state import AgentRunState, resolve_execution_mode


class AgentRunStateTests(unittest.TestCase):
    def test_mode_resolution_preserves_existing_planner_compatibility(self):
        self.assertEqual(resolve_execution_mode({"execution_mode": "fast"}), "fast")
        self.assertEqual(resolve_execution_mode({"execution_mode": "agent"}), "agent")
        self.assertEqual(
            resolve_execution_mode(
                {
                    "planning_mode": "nearby_quick",
                    "execution_mode": "unsupported",
                }
            ),
            "fast",
        )
        self.assertEqual(
            resolve_execution_mode(
                {
                    "planning_mode": "detailed",
                    "execution_mode": "unsupported",
                }
            ),
            "agent",
        )

    def test_state_keeps_an_independent_request_snapshot(self):
        request = {
            "execution_mode": "fast",
            "avoid_places": ["旧地点"],
        }
        state = AgentRunState.create(run_id="run-one", request=request)

        request["avoid_places"].append("新地点")

        self.assertEqual(state.request_snapshot["avoid_places"], ["旧地点"])
        self.assertEqual(state.requested_execution_mode, "fast")
        self.assertEqual(state.effective_execution_mode, "fast")
        self.assertEqual(state.status, "created")
        self.assertFalse(state.is_terminal)

    def test_success_lifecycle_reaches_one_terminal_state(self):
        state = AgentRunState.create(
            run_id="run-success",
            request={"execution_mode": "agent"},
        )
        result = {"plan_id": "plan-success"}

        state.mark_running()
        state.mark_success(result)

        self.assertEqual(state.status, "success")
        self.assertIs(state.result, result)
        self.assertIsNone(state.error_code)
        self.assertTrue(state.is_terminal)
        with self.assertRaises(RuntimeError):
            state.mark_error(error_code="TOO_LATE")

    def test_node_lifecycle_records_order_and_rejects_invalid_transitions(self):
        state = AgentRunState.create(
            run_id="run-nodes",
            request={"execution_mode": "agent"},
        )
        state.mark_running()

        state.mark_node_started("intent_resolution")
        with self.assertRaises(RuntimeError):
            state.mark_node_started("context_collection")
        state.mark_node_completed("intent_resolution")
        state.mark_node_started("context_collection")
        state.mark_node_completed("context_collection")
        state.mark_node_started("plan_generation")
        state.mark_node_completed("plan_generation")
        with self.assertRaises(RuntimeError):
            state.mark_node_started("validation")
        state.mark_node_started("poi_grounding")
        state.mark_node_completed("poi_grounding")
        state.mark_node_started("validation")
        state.mark_node_completed("validation")
        state.mark_node_started("repair")
        state.mark_node_completed("repair")

        self.assertIsNone(state.active_node)
        self.assertEqual(
            state.completed_nodes,
            [
                "intent_resolution",
                "context_collection",
                "plan_generation",
                "poi_grounding",
                "validation",
                "repair",
            ],
        )
        with self.assertRaises(RuntimeError):
            state.mark_node_started("intent_resolution")

    def test_fast_mode_rejects_independent_grounding(self):
        state = AgentRunState.create(
            run_id="run-fast-nodes",
            request={"execution_mode": "fast"},
        )
        state.mark_running()
        state.completed_nodes.extend(
            ["intent_resolution", "context_collection", "plan_generation"]
        )

        with self.assertRaisesRegex(RuntimeError, "only valid for agent"):
            state.mark_node_started("poi_grounding")
        state.mark_node_started("validation")
        state.mark_node_completed("validation")

        self.assertEqual(state.completed_nodes[-1], "validation")
        with self.assertRaisesRegex(RuntimeError, "only valid for agent"):
            state.mark_node_started("repair")

    def test_completed_node_lists_are_isolated_between_runs(self):
        first = AgentRunState.create(
            run_id="run-first-nodes",
            request={"execution_mode": "fast"},
        )
        second = AgentRunState.create(
            run_id="run-second-nodes",
            request={"execution_mode": "fast"},
        )
        first.mark_running()
        first.mark_node_started("intent_resolution")
        first.mark_node_completed("intent_resolution")

        self.assertEqual(first.completed_nodes, ["intent_resolution"])
        self.assertEqual(second.completed_nodes, [])

    def test_run_controls_are_isolated_between_states(self):
        first = AgentRunState.create(
            run_id="run-first-control",
            request={"execution_mode": "fast"},
        )
        second = AgentRunState.create(
            run_id="run-second-control",
            request={"execution_mode": "fast"},
        )

        self.assertTrue(first.request_cancel("client_disconnected"))

        self.assertTrue(first.control_snapshot.stop_requested)
        self.assertFalse(second.control_snapshot.stop_requested)
        with self.assertRaises(RunCancelledError):
            first.checkpoint("intent_resolution")
        second.checkpoint("intent_resolution")

    def test_state_accepts_deterministic_deadline_policy(self):
        now = [10.0]
        state = AgentRunState.create(
            run_id="run-deadline-control",
            request={"execution_mode": "agent"},
            control_policy=RunControlPolicy(total_deadline_seconds=2.0),
            monotonic_clock=lambda: now[0],
        )

        self.assertEqual(state.control_snapshot.deadline_monotonic, 12.0)
        now[0] = 12.0
        with self.assertRaisesRegex(RuntimeError, "RUN_DEADLINE_EXCEEDED"):
            state.checkpoint("intent_resolution")

    def test_degraded_and_error_require_stable_error_codes(self):
        degraded = AgentRunState.create(
            run_id="run-degraded",
            request={"execution_mode": "fast"},
        )
        degraded.mark_running()
        with self.assertRaises(ValueError):
            degraded.mark_degraded({"is_fallback": True}, error_code="")

        failed = AgentRunState.create(
            run_id="run-error",
            request={"execution_mode": "agent"},
        )
        failed.mark_running()
        with self.assertRaises(ValueError):
            failed.mark_error(error_code="")

    def test_run_id_must_not_be_empty(self):
        with self.assertRaises(ValueError):
            AgentRunState.create(
                run_id="",
                request={"execution_mode": "agent"},
            )


if __name__ == "__main__":
    unittest.main()
