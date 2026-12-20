import unittest
from types import SimpleNamespace

from app.agents.activity_planner_agent import _run_agent_observed
from app.services.run_trace import RunTrace, bind_run_trace


class _UsageAgent:
    llm = SimpleNamespace(provider="test-provider", model="test-model")

    def __init__(self, response):
        self.response = response

    def run(self, _query):
        return self.response


class PlannerObservabilityTests(unittest.TestCase):
    def test_provider_usage_is_recorded_without_query_content(self):
        response = SimpleNamespace(
            usage={
                "prompt_tokens": 7,
                "completion_tokens": 5,
                "total_tokens": 12,
            }
        )
        trace = RunTrace(log_events=False)

        with bind_run_trace(trace):
            returned = _run_agent_observed(
                _UsageAgent(response),
                "private user prompt",
                component="planner.llm.test",
                purpose="unit_test",
            )

        self.assertIs(returned, response)
        summary = trace.observability_summary()
        self.assertEqual(summary["llm"]["token_count"], 12)
        self.assertEqual(summary["llm"]["usage_coverage"], 1.0)
        serialized = str(trace.snapshot())
        self.assertNotIn("private user prompt", serialized)

    def test_string_response_keeps_usage_unknown(self):
        trace = RunTrace(log_events=False)

        with bind_run_trace(trace):
            _run_agent_observed(
                _UsageAgent("plain response"),
                "private user prompt",
                component="planner.llm.test",
                purpose="unit_test",
            )

        summary = trace.observability_summary()
        self.assertEqual(summary["llm"]["usage_reported_calls"], 0)
        self.assertEqual(summary["llm"]["usage_coverage"], 0.0)
        self.assertIsNone(summary["llm"]["token_count"])
        self.assertIsNone(summary["llm"]["estimated_cost"])


if __name__ == "__main__":
    unittest.main()
