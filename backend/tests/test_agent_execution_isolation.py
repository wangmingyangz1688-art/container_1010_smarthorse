import threading
import unittest
from unittest.mock import Mock, patch

from app.agents.activity_planner_agent import MultiAgentActivityPlanner
from app.agents.planner_harness import PlannerHarness
from app.agents.run_state import AgentRunState


class _RootPlanner:
    def __init__(self):
        self.children = []

    def new_execution_planner(self):
        child = Mock()
        child.plan_activity.return_value = {"plan_id": f"plan-{len(self.children)}"}
        self.children.append(child)
        return child


class AgentExecutionIsolationTests(unittest.TestCase):
    def test_harness_uses_a_fresh_execution_planner_per_run(self):
        planner = _RootPlanner()
        for index in range(2):
            request = {"execution_mode": "agent"}
            state = AgentRunState.create(run_id=f"run-{index}", request=request)
            PlannerHarness(planner).run(state, request)

        self.assertEqual(len(planner.children), 2)
        self.assertIsNot(planner.children[0], planner.children[1])
        self.assertEqual(planner.children[0].plan_activity.call_count, 1)
        self.assertEqual(planner.children[1].plan_activity.call_count, 1)

    def test_execution_factory_recreates_history_bearing_agents(self):
        root = object.__new__(MultiAgentActivityPlanner)
        root.llm = object()
        root._search_cache = {}
        root._search_cache_lock = threading.Lock()
        agents = [Mock(), Mock(), Mock(), Mock()]

        with patch(
            "app.agents.activity_planner_agent.SimpleAgent",
            side_effect=agents,
        ):
            first = root.new_execution_planner()
            second = root.new_execution_planner()

        self.assertIs(first.intent_agent, agents[0])
        self.assertIs(first.planner_agent, agents[1])
        self.assertIs(second.intent_agent, agents[2])
        self.assertIs(second.planner_agent, agents[3])
        self.assertIsNot(first.intent_agent, second.intent_agent)
        self.assertIs(first._search_cache, second._search_cache)


if __name__ == "__main__":
    unittest.main()
