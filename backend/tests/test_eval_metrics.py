import unittest
from copy import deepcopy

from app.evaluation.metrics import aggregate_results, evaluate_plan
from app.evaluation.models import EvalCase, EvalRunResult


class EvalMetricTests(unittest.TestCase):
    def setUp(self):
        self.case = EvalCase.model_validate(
            {
                "case_id": "budget_case",
                "fixture_id": "fixture-one",
                "request": {"message": "看电影并吃烧烤"},
                "expected": {
                    "required_keywords": ["电影", "烧烤"],
                    "required_activity_types": ["play", "eat"],
                    "max_budget": 300,
                    "min_grounded_poi_ratio": 1.0,
                    "require_timeline_feasible": True,
                    "require_validator_pass": True,
                },
            }
        )
        self.plan = {
            "plan_id": "plan-1",
            "timeline": [
                {
                    "name": "电影院",
                    "activity_type": "play",
                    "start_time": "14:00",
                    "end_time": "16:00",
                    "estimated_cost": 120,
                    "venue_location": {"longitude": 113.9, "latitude": 22.5},
                },
                {
                    "name": "烧烤店",
                    "activity_type": "eat",
                    "start_time": "16:10",
                    "end_time": "17:30",
                    "estimated_cost": 150,
                    "venue_location": {"longitude": 113.91, "latitude": 22.51},
                },
            ],
            "budget": {"total": 270},
            "quality_report": {"passed": True, "score": 92},
        }

    def test_metrics_apply_structured_expectations(self):
        metrics = evaluate_plan(self.case, self.plan, "success")
        self.assertTrue(metrics["acceptance_passed"])
        self.assertTrue(metrics["timeline_feasible"])
        self.assertEqual(metrics["grounded_poi_ratio"], 1.0)
        self.assertEqual(metrics["activity_type_hits"], {"play": True, "eat": True})
        self.assertEqual(metrics["acceptance_failures"], [])
        self.assertIsNone(metrics["token_count"])

    def test_metrics_report_stable_acceptance_failure_reasons(self):
        plan = deepcopy(self.plan)
        plan["timeline"] = [
            {
                "name": "室内活动",
                "activity_type": "play",
                "start_time": "16:00",
                "end_time": "15:00",
                "estimated_cost": 400,
            }
        ]
        plan["budget"] = {"total": 400}
        plan["quality_report"] = {"passed": False, "score": 50}

        metrics = evaluate_plan(self.case, plan, "degraded")

        self.assertFalse(metrics["acceptance_passed"])
        self.assertEqual(
            metrics["acceptance_failures"],
            [
                "expected_status",
                "required_keywords",
                "required_activity_types",
                "budget_limit",
                "grounded_poi_ratio",
                "timeline_feasibility",
                "validator",
            ],
        )

    def test_timeline_acceptance_is_opt_in_for_v1_cases(self):
        case = self.case.model_copy(deep=True)
        case.expected.require_timeline_feasible = False
        plan = deepcopy(self.plan)
        plan["timeline"][0]["end_time"] = "13:00"

        metrics = evaluate_plan(case, plan, "success")

        self.assertFalse(metrics["timeline_feasible"])
        self.assertNotIn("timeline_feasibility", metrics["acceptance_failures"])
        self.assertTrue(metrics["acceptance_passed"])

    def test_aggregates_keep_fast_and_agent_separate(self):
        metrics = evaluate_plan(self.case, self.plan, "success")
        results = [
            EvalRunResult(
                run_id="run-fast",
                case_id=self.case.case_id,
                mode="fast",
                repetition=1,
                status="success",
                duration_ms=10,
                metrics=metrics,
                replay={},
                trace=[],
            ),
            EvalRunResult(
                run_id="run-agent",
                case_id=self.case.case_id,
                mode="agent",
                repetition=1,
                status="degraded",
                duration_ms=100,
                metrics={
                    **metrics,
                    "acceptance_passed": False,
                    "acceptance_failures": ["budget_limit"],
                    "budget_passed": False,
                },
                replay={},
                trace=[],
            ),
        ]

        aggregates = aggregate_results(results)
        self.assertEqual(aggregates["fast"]["success_rate"], 1.0)
        self.assertEqual(aggregates["agent"]["degraded_rate"], 1.0)
        self.assertEqual(aggregates["fast"]["p95_latency_ms"], 10)
        self.assertEqual(
            aggregates["agent"]["acceptance_failure_counts"]["budget_limit"],
            1,
        )

    def test_observability_aggregate_preserves_partial_usage_as_null(self):
        metrics = evaluate_plan(self.case, self.plan, "success")
        result = EvalRunResult(
            run_id="run-observed",
            case_id=self.case.case_id,
            mode="fast",
            repetition=1,
            status="success",
            duration_ms=50,
            metrics=metrics,
            replay={},
            observability={
                "node": {"call_count": 4},
                "llm": {
                    "call_count": 2,
                    "error_count": 0,
                    "duration_ms": 30,
                    "usage_reported_calls": 1,
                    "token_count": None,
                    "estimated_cost": None,
                },
                "tool": {
                    "call_count": 3,
                    "error_count": 1,
                    "duration_ms": 10,
                },
                "observed_retry_count": 1,
            },
            trace=[],
        )

        aggregate = aggregate_results([result])["fast"]
        observability = aggregate["observability"]
        self.assertEqual(observability["node_call_count"], 4)
        self.assertEqual(observability["llm_call_count"], 2)
        self.assertEqual(observability["tool_session_count"], 3)
        self.assertEqual(observability["tool_error_count"], 1)
        self.assertEqual(observability["observed_retry_count"], 1)
        self.assertEqual(observability["usage_coverage"], 0.5)
        self.assertIsNone(aggregate["token_count"])
        self.assertIsNone(aggregate["estimated_cost"])


if __name__ == "__main__":
    unittest.main()
