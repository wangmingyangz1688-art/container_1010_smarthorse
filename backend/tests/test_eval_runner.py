import unittest
from unittest.mock import Mock, patch

from app.agents.constraint_shadow_comparison import SelectionComparison
from app.agents.run_state import ConstraintShadowArtifacts
from app.domain.planning_problem import (
    CandidateScore,
    GreedySelection,
    GreedySolveResult,
    PlanningCandidate,
    PlanningProblem,
    PlanningRequirement,
    PlanningWindow,
)
from app.evaluation.models import EvalSuite, FixtureBundle
from app.evaluation.runner import EvaluationRunner, format_markdown_summary
from app.services.run_trace import observed_span


class _FakePlanner:
    def __init__(self):
        self.deadlines = []

    def _collect_planning_context_fast(self, *args, **kwargs):
        raise AssertionError("real fast context must be replaced")

    def _collect_planning_context_parallel(self, *args, **kwargs):
        raise AssertionError("real agent context must be replaced")

    def plan_activity(self, request, progress_callback=None, *, run_state=None):
        mode = request["execution_mode"]
        self.deadlines.append(
            (mode, run_state.control.policy.total_deadline_seconds)
        )
        with observed_span("planner.fake", kind="node"):
            with observed_span(
                "planner.fake.llm",
                kind="llm",
                metadata={
                    "usage_reported": False,
                    "total_tokens": None,
                    "estimated_cost": None,
                },
            ):
                pass
            with observed_span("planner.fake.tool", kind="tool"):
                if mode == "fast":
                    context = self._collect_planning_context_fast()
                else:
                    context = self._collect_planning_context_parallel()
        if progress_callback:
            progress_callback(
                {
                    "type": "progress",
                    "step": 1,
                    "total": 1,
                    "percent": 100,
                }
            )
        candidate = context["poi_candidates"]["venues"][0]
        if mode == "fast":
            problem = PlanningProblem(
                window=PlanningWindow(start_minute=840, end_minute=1080),
                requirements=(
                    PlanningRequirement(
                        requirement_id="required-play",
                        order=0,
                        category="venue",
                    ),
                ),
                candidates=(
                    PlanningCandidate(
                        candidate_id="amap:fixture-park",
                        category="venue",
                    ),
                ),
            )
            solve_result = GreedySolveResult(
                status="feasible",
                selections=(
                    GreedySelection(
                        requirement_id="required-play",
                        candidate_id="amap:fixture-park",
                        score=CandidateScore(
                            candidate_id="amap:fixture-park",
                            total=0,
                            components=(),
                        ),
                    ),
                ),
            )
            run_state.constraint_shadow = ConstraintShadowArtifacts(
                status="evaluated",
                policy_version="fast-shadow-v2",
                problem=problem,
                solve_result=solve_result,
                production_candidate_ids=("amap:fixture-park",),
                selection_matches=True,
                selection_comparison=SelectionComparison(
                    code="EXACT_MATCH",
                    shadow_selection_count=1,
                    production_selection_count=1,
                    overlap_count=1,
                    exact_match=True,
                ),
                mapping_issue_codes=("NO_NUMERIC_DISTANCE_LIMIT",),
            )
        else:
            run_state.constraint_shadow = ConstraintShadowArtifacts(
                status="skipped",
                policy_version="fast-shadow-v2",
                reason_code="STRUCTURED_CANDIDATES_UNAVAILABLE",
            )
        return {
            "plan_id": f"plan-{mode}",
            "timeline": [
                {
                    "name": candidate["name"],
                    "type": "activity",
                    "start_time": "14:00",
                    "end_time": "15:00",
                    "estimated_cost": 0,
                    "location": candidate["location"],
                }
            ],
            "budget_breakdown": {"total": 0},
            "quality_report": {"passed": True, "score": 100},
        }


class EvalRunnerTests(unittest.TestCase):
    def test_repetitions_produce_assessable_case_stability(self):
        suite = EvalSuite.model_validate(
            {
                "suite_id": "repeat-suite",
                "cases": [
                    {
                        "case_id": "repeat_case",
                        "fixture_id": "fixture-one",
                        "tags": ["smoke"],
                        "modes": ["fast"],
                        "request": {"message": "去公园"},
                    }
                ],
            }
        )
        fixtures = FixtureBundle.model_validate(
            {
                "fixtures": [
                    {
                        "fixture_id": "fixture-one",
                        "contexts": {"fast": {}, "agent": {}},
                    }
                ]
            }
        )
        configured = Mock()
        configured.get_planner_run_deadline_seconds.return_value = 12.0

        with patch(
            "app.evaluation.runner.get_settings",
            return_value=configured,
        ):
            report = EvaluationRunner(_FakePlanner(), suite, fixtures).run(
                modes=("fast",),
                profile="smoke",
                repetitions=2,
            )

        self.assertEqual([result.repetition for result in report.results], [1, 2])
        stability = report.case_stability["fast"]
        self.assertEqual(stability["run_count"], 2)
        self.assertEqual(stability["case_count"], 1)
        self.assertEqual(stability["assessable_case_count"], 1)
        self.assertEqual(stability["stable_case_count"], 1)
        self.assertEqual(stability["stable_case_rate"], 1.0)
        self.assertEqual(stability["cases"][0]["stability_status"], "STABLE")

    def test_runner_produces_separate_mode_results_and_trace(self):
        suite = EvalSuite.model_validate(
            {
                "suite_id": "runner-suite",
                "cases": [
                    {
                        "case_id": "park_case",
                        "fixture_id": "fixture-one",
                        "tags": ["smoke", "scenario:park"],
                        "request": {"message": "去公园"},
                        "expected": {
                            "required_keywords": ["公园"],
                            "min_grounded_poi_ratio": 1.0,
                            "require_timeline_feasible": True,
                            "require_validator_pass": True,
                        },
                    }
                ],
            }
        )
        context = {
            "poi_candidates": {
                "venues": [
                    {
                        "name": "深圳湾公园",
                        "location": {"longitude": 113.95, "latitude": 22.49},
                    }
                ],
                "restaurants": [],
            }
        }
        fixtures = FixtureBundle.model_validate(
            {
                "fixtures": [
                    {
                        "fixture_id": "fixture-one",
                        "contexts": {"fast": context, "agent": context},
                    }
                ]
            }
        )

        progress = []
        planner = _FakePlanner()
        configured = Mock()
        configured.get_planner_run_deadline_seconds.side_effect = {
            "fast": 12.0,
            "agent": 24.0,
        }.get
        with patch(
            "app.evaluation.runner.get_settings",
            return_value=configured,
        ):
            report = EvaluationRunner(planner, suite, fixtures).run(
                profile="smoke",
                progress_callback=progress.append,
            )

        self.assertEqual(len(report.results), 2)
        self.assertEqual(
            [event["event"] for event in progress],
            [
                "started",
                "planner_progress",
                "completed",
                "started",
                "planner_progress",
                "completed",
            ],
        )
        self.assertEqual(progress[-1]["completed"], 2)
        self.assertEqual(progress[-1]["total"], 2)
        self.assertTrue(
            all(
                result.case_tags == ["smoke", "scenario:park"]
                for result in report.results
            )
        )
        self.assertEqual(
            report.aggregates["fast"]["tag_slices"]["scenario:park"]["run_count"],
            1,
        )
        self.assertEqual({result.mode for result in report.results}, {"fast", "agent"})
        self.assertEqual(len({result.run_id for result in report.results}), 2)
        self.assertTrue(
            all(result.status == "success" for result in report.results),
            [
                (result.mode, result.status, result.error_code)
                for result in report.results
            ],
        )
        self.assertEqual(
            planner.deadlines,
            [("fast", 12.0), ("agent", 24.0)],
        )
        self.assertTrue(
            all(result.observability["node"]["call_count"] == 1 for result in report.results)
        )
        self.assertTrue(
            all(result.observability["llm"]["call_count"] == 1 for result in report.results)
        )
        self.assertTrue(
            all(result.observability["tool"]["call_count"] == 1 for result in report.results)
        )
        self.assertTrue(
            all(result.metrics["token_count"] is None for result in report.results)
        )
        fast_result = next(result for result in report.results if result.mode == "fast")
        agent_result = next(result for result in report.results if result.mode == "agent")
        self.assertEqual(fast_result.constraint_shadow["solve_status"], "feasible")
        self.assertTrue(fast_result.constraint_shadow["selection_matches"])
        self.assertEqual(
            fast_result.constraint_shadow["selection_comparison_code"],
            "EXACT_MATCH",
        )
        self.assertNotIn("fixture-park", str(fast_result.constraint_shadow))
        self.assertEqual(agent_result.constraint_shadow["status"], "skipped")
        self.assertEqual(
            report.aggregates["fast"]["constraint_shadow"]["feasible_rate"],
            1.0,
        )
        self.assertIsNone(
            report.aggregates["agent"]["constraint_shadow"]["feasible_rate"]
        )
        self.assertEqual(
            report.aggregates["fast"]["tag_slices"]["scenario:park"]
            ["constraint_shadow"]["selection_match_rate"],
            1.0,
        )
        self.assertTrue(
            all(result.trace[-1]["event"] == "run_completed" for result in report.results)
        )
        self.assertTrue(
            all(
                result.trace[-1]["metadata"]["acceptance_failures"] == []
                for result in report.results
            )
        )
        summary = format_markdown_summary(report)
        self.assertIn("| fast | 1 |", summary)
        self.assertIn("## Metric Rates", summary)
        self.assertIn("## Observability", summary)
        self.assertIn("| fast | 1 | 1 | 0 | 1 | 0 | 0 | 0.0 |", summary)
        self.assertIn("## Constraint Shadow", summary)
        self.assertIn("| fast | 1 | 1 | 1 | 0 | 0 | 1.0 | 1.0 | 1 | 1.0 |", summary)
        self.assertIn("| agent | 1 | 1 | 0 | 1 | 0 | 0.0 | None | 0 | None |", summary)
        self.assertIn("| fast | policy | fast-shadow-v2 | 1 |", summary)
        self.assertIn("| fast | comparison | EXACT_MATCH | 1 |", summary)
        self.assertIn(
            "| agent | reason | STRUCTURED_CANDIDATES_UNAVAILABLE | 1 |",
            summary,
        )
        self.assertIn("## Case Stability", summary)
        self.assertIn("| fast | 1 | 1 | 0 | 0 | 0 | 1 | None |", summary)
        self.assertIn("| agent | 1 | 1 | 0 | 0 | 0 | 1 | None |", summary)
        self.assertIn("### Stability Evidence States", summary)
        self.assertIn(
            "| fast | PRODUCTION_ACCEPTED_SHADOW_FEASIBLE | 1 |",
            summary,
        )
        self.assertIn(
            "| agent | PRODUCTION_ACCEPTED_SHADOW_UNAVAILABLE | 1 |",
            summary,
        )
        self.assertIn("### Variable Cases", summary)
        self.assertIn("| none | none | 0 | 0 | None | None | none |", summary)
        self.assertEqual(
            report.case_stability["fast"]["cases"][0]["stability_status"],
            "INSUFFICIENT_REPETITIONS",
        )
        self.assertIn("## Tag Slices", summary)
        self.assertIn("| fast | scenario:park | 1 | 1.0 | 1.0 |", summary)
        self.assertIn("| fast | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 |", summary)
        self.assertIn("| fast | none | 0 |", summary)

        variable_case = report.case_stability["fast"]["cases"][0]
        variable_case.update(
            {
                "stability_status": "VARIABLE",
                "semantic_variant_count": 2,
                "dominant_variant_rate": 0.5,
                "production_acceptance_rate": 1.0,
                "shadow_comparison_code_counts": {
                    "EXACT_MATCH": 1,
                    "PARTIAL_OVERLAP": 1,
                },
            }
        )

        variable_summary = format_markdown_summary(report)

        self.assertIn(
            "| fast | park_case | 1 | 2 | 0.5 | 1.0 | "
            "EXACT_MATCH:1, PARTIAL_OVERLAP:1 |",
            variable_summary,
        )


if __name__ == "__main__":
    unittest.main()
