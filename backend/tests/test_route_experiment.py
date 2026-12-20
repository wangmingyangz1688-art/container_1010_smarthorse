import json
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from app.evaluation.route_experiment import (
    RouteExperimentRunner,
    RouteExperimentSuite,
    aggregate_route_case_stability,
    aggregate_route_layered_stability,
    format_route_experiment_markdown,
    load_route_experiment_suite,
    rebuild_route_experiment_report,
    write_route_experiment_json,
    write_route_experiment_markdown,
)


ROOT = Path(__file__).resolve().parents[1]
SUITE_PATH = ROOT / "evals" / "cases" / "route_quality_v1.json"


def _suite_payload() -> dict:
    return {
        "schema_version": "1.0",
        "suite_id": "route_suite_test",
        "cases": [
            {
                "schema_version": "1.0",
                "case_id": "private_input_case",
                "tags": ["smoke", "scenario:test"],
                "default_repetitions": 2,
                "request": {
                    "message": "SECRET REQUEST TEXT",
                    "city": "SECRET CITY",
                    "district": "SECRET DISTRICT",
                    "origin_longitude": 113.94,
                    "origin_latitude": 22.51,
                },
            },
            {
                "schema_version": "1.0",
                "case_id": "full_only_case",
                "tags": ["full"],
                "default_repetitions": 2,
                "request": {
                    "message": "ANOTHER SECRET",
                    "city": "PRIVATE CITY",
                    "origin_longitude": 116.397,
                    "origin_latitude": 39.908,
                },
            },
        ],
    }


def _projected_run(number: int, *, outcome: str = "PRODUCTION_DOMINATES") -> dict:
    return {
        "run_number": number,
        "run_id": f"run-{number}",
        "run_status": "success",
        "error_code": None,
        "evidence": {"status": "AVAILABLE", "source_counts": {}},
        "shadow": {
            "status": "evaluated",
            "policy_version": "agent-shadow-v1",
            "solve_status": "feasible",
            "violation_codes": [],
            "requirement_category_counts": {"venue": 1, "restaurant": 1},
            "production_selection_count": 2,
            "production_category_counts": {"venue": 1, "restaurant": 1},
            "shadow_selection_count": 2,
            "shadow_category_counts": {"venue": 1, "restaurant": 1},
            "category_comparison_code": "EXACT_MATCH",
            "category_sequence_matches": True,
            "route_readiness": {
                "production": {"status": "complete"},
                "shadow": {"status": "complete"},
            },
            "route_evidence": {
                "provider_call_count": 2,
                "provider_call_budget": 4,
                "production": {
                    "status": "complete",
                    "expected_leg_count": 2,
                    "ready_leg_count": 2,
                    "successful_leg_count": 2,
                    "failed_leg_count": 0,
                    "budget_skipped_leg_count": 0,
                    "source_counts": {"provider_call": 1},
                    "error_code_counts": {},
                },
                "shadow": {
                    "status": "complete",
                    "expected_leg_count": 2,
                    "ready_leg_count": 2,
                    "successful_leg_count": 2,
                    "failed_leg_count": 0,
                    "budget_skipped_leg_count": 0,
                    "source_counts": {"process_cache_replay": 1},
                    "error_code_counts": {},
                },
            },
            "route_quality": {
                "status": "comparable",
                "reason_code": None,
                "distance_relation": "PRODUCTION_BETTER",
                "duration_relation": "PRODUCTION_BETTER",
                "outcome": outcome,
            },
        },
        "timing": {"deadline_seconds": 240.0, "components": {}},
    }


def _case_run(case_id: str, repetition: int, pattern: str) -> dict:
    run = _projected_run(repetition)
    run.update({
        "run_id": f"run-{case_id}-{repetition}",
        "case_id": case_id,
        "case_tags": ["full"],
        "repetition": repetition,
        "active_node": None,
        "completed_nodes": [
            "intent_resolution",
            "context_collection",
            "plan_generation",
            "poi_grounding",
            "validation",
        ],
    })
    shadow = run["shadow"]
    if pattern == "planning_deadline":
        run.update({
            "run_status": "degraded",
            "error_code": "RUN_DEADLINE_EXCEEDED",
            "active_node": "plan_generation",
            "completed_nodes": ["intent_resolution", "context_collection"],
            "shadow": {},
        })
    elif pattern == "route_partial":
        shadow["route_evidence"]["shadow"].update({
            "status": "partial",
            "successful_leg_count": 1,
            "failed_leg_count": 1,
            "error_code_counts": {"TOOL_INVALID_RESPONSE": 1},
        })
        shadow["route_quality"].update({
            "status": "not_comparable",
            "reason_code": "SHADOW_ROUTE_INCOMPLETE",
            "distance_relation": None,
            "duration_relation": None,
            "outcome": None,
        })
    elif pattern == "structure_mismatch":
        shadow.update({
            "production_selection_count": 3,
            "production_category_counts": {"venue": 2, "restaurant": 1},
            "shadow_selection_count": 2,
            "category_comparison_code": "PRODUCTION_HAS_EXTRA_CATEGORIES",
            "category_sequence_matches": False,
        })
        shadow["route_quality"].update({
            "status": "not_comparable",
            "reason_code": "EXPECTED_LEG_COUNT_MISMATCH",
            "distance_relation": None,
            "duration_relation": None,
            "outcome": None,
        })
    elif pattern == "structure_mismatch_route_partial":
        run = _case_run(case_id, repetition, "structure_mismatch")
        run["shadow"]["route_evidence"]["shadow"].update({
            "status": "partial",
            "successful_leg_count": 1,
            "failed_leg_count": 1,
        })
    elif pattern == "shadow_infeasible":
        shadow.update({
            "solve_status": "infeasible",
            "violation_codes": ["MISSING_REQUIRED_CANDIDATE"],
            "shadow_selection_count": 1,
            "shadow_category_counts": {"venue": 1},
            "category_comparison_code": None,
            "category_sequence_matches": False,
        })
        shadow["route_evidence"]["shadow"].update({
            "status": "partial",
            "expected_leg_count": 1,
            "ready_leg_count": 1,
            "successful_leg_count": 1,
        })
        shadow["route_quality"].update({
            "status": "not_comparable",
            "reason_code": "EXPECTED_LEG_COUNT_MISMATCH",
            "distance_relation": None,
            "duration_relation": None,
            "outcome": None,
        })
    elif pattern == "near_equivalent":
        shadow["route_quality"].update({
            "distance_relation": "NEAR_EQUIVALENT",
            "duration_relation": "NEAR_EQUIVALENT",
            "outcome": "NEAR_EQUIVALENT",
        })
    return run


def _five_case_runs() -> list[dict]:
    runs = [_case_run("shenzhen", 1, "planning_deadline")]
    runs.extend(_case_run("shenzhen", repetition, "success") for repetition in (2, 3))
    runs.append(_case_run("beijing", 1, "route_partial"))
    runs.extend(
        _case_run("beijing", repetition, "near_equivalent")
        for repetition in (2, 3)
    )
    runs.append(_case_run("shanghai", 1, "structure_mismatch_route_partial"))
    runs.extend(
        _case_run("shanghai", repetition, "structure_mismatch")
        for repetition in (2, 3)
    )
    runs.extend(
        _case_run("guangzhou", repetition, "shadow_infeasible")
        for repetition in (1, 2, 3)
    )
    runs.extend(
        _case_run("chengdu", repetition, "structure_mismatch")
        for repetition in (1, 2, 3)
    )
    return runs


class RouteExperimentTests(unittest.TestCase):
    def test_public_suite_is_versioned_and_has_smoke_and_full_cases(self):
        suite = load_route_experiment_suite(SUITE_PATH)

        self.assertEqual(suite.schema_version, "1.0")
        self.assertEqual(len(suite.cases), 5)
        self.assertEqual(sum("smoke" in case.tags for case in suite.cases), 3)
        self.assertTrue(all(case.default_repetitions == 3 for case in suite.cases))

    def test_suite_rejects_duplicates_missing_smoke_and_invalid_origins(self):
        duplicate_ids = _suite_payload()
        duplicate_ids["cases"][1]["case_id"] = "private_input_case"
        with self.assertRaises(ValidationError):
            RouteExperimentSuite.model_validate(duplicate_ids)

        missing_smoke = _suite_payload()
        missing_smoke["cases"][0]["tags"] = ["full"]
        with self.assertRaises(ValidationError):
            RouteExperimentSuite.model_validate(missing_smoke)

        invalid_origin = _suite_payload()
        invalid_origin["cases"][0]["request"]["origin_longitude"] = 0
        invalid_origin["cases"][0]["request"]["origin_latitude"] = 0
        with self.assertRaises(ValidationError):
            RouteExperimentSuite.model_validate(invalid_origin)

        unsafe_tag = _suite_payload()
        unsafe_tag["cases"][0]["tags"] = ["smoke", "private location"]
        with self.assertRaises(ValidationError):
            RouteExperimentSuite.model_validate(unsafe_tag)

    def test_runner_filters_profile_forwards_inputs_and_keeps_report_private(self):
        calls = []

        def fake_probe(**kwargs):
            calls.append(kwargs)
            return {
                "runs": [_projected_run(number) for number in range(1, kwargs["runs"] + 1)]
            }

        report = RouteExperimentRunner(fake_probe).run(
            RouteExperimentSuite.model_validate(_suite_payload()),
            profile="smoke",
        )
        serialized = json.dumps(report, ensure_ascii=False)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["message"], "SECRET REQUEST TEXT")
        self.assertEqual(calls[0]["runs"], 2)
        self.assertEqual(len(report["results"]), 2)
        self.assertEqual(report["aggregates"]["comparable_rate"], 1.0)
        self.assertEqual(report["aggregates"]["provider_call_utilization"], 0.5)
        self.assertEqual(report["case_stability"]["stable_case_count"], 1)
        self.assertEqual(report["tag_slices"][0]["run_count"], 2)
        for secret in (
            "SECRET REQUEST TEXT",
            "SECRET CITY",
            "SECRET DISTRICT",
            "113.94",
            "22.51",
        ):
            self.assertNotIn(secret, serialized)

    def test_runner_rejects_invalid_repetition_and_probe_shape(self):
        suite = RouteExperimentSuite.model_validate(_suite_payload())
        runner = RouteExperimentRunner(lambda **_kwargs: {"runs": []})

        with self.assertRaises(ValueError):
            runner.run(suite, repetitions=0)
        with self.assertRaises(ValueError):
            runner.run(suite, repetitions=6)
        with self.assertRaisesRegex(ValueError, "invalid run count"):
            runner.run(suite, repetitions=1)

    def test_stability_distinguishes_stable_variable_and_insufficient(self):
        runs = []
        for case_id, outcomes in (
            ("stable", ["PRODUCTION_DOMINATES", "PRODUCTION_DOMINATES"]),
            ("variable", ["PRODUCTION_DOMINATES", "SHADOW_DOMINATES"]),
            ("single", ["EQUIVALENT"]),
        ):
            for repetition, outcome in enumerate(outcomes, start=1):
                runs.append({
                    **_projected_run(repetition, outcome=outcome),
                    "case_id": case_id,
                    "repetition": repetition,
                })

        aggregate = aggregate_route_case_stability(runs)

        self.assertEqual(aggregate["stable_case_count"], 1)
        self.assertEqual(aggregate["variable_case_count"], 1)
        self.assertEqual(aggregate["insufficient_repetition_case_count"], 1)

    def test_layered_stability_separates_five_observed_failure_patterns(self):
        layered = aggregate_route_layered_stability(_five_case_runs())

        self.assertEqual(
            layered["analysis_policy_version"], "route-layered-stability-v1"
        )
        self.assertEqual(layered["funnel"], {
            "total_run_count": 15,
            "planning_success_count": 14,
            "shadow_feasible_count": 11,
            "selection_structure_comparable_count": 5,
            "route_pair_complete_count": 4,
            "quality_comparable_count": 4,
            "planning_success_rate": 0.9333,
            "quality_comparable_rate": 0.2667,
        })
        self.assertEqual(layered["primary_exclusion_counts"], {
            "PLANNING_NOT_SUCCESSFUL": 1,
            "SHADOW_NOT_FEASIBLE": 3,
            "SELECTION_STRUCTURE_MISMATCH": 6,
            "ROUTE_EVIDENCE_INCOMPLETE": 1,
            "QUALITY_GATE_REJECTED": 0,
            "COMPARABLE": 4,
        })
        cases = {case["case_id"]: case for case in layered["cases"]}
        self.assertEqual(cases["shenzhen"]["planning"]["stability_status"], "VARIABLE")
        self.assertEqual(
            cases["shenzhen"]["selection_structure"]["stability_status"], "STABLE"
        )
        self.assertEqual(cases["shenzhen"]["route_evidence"]["stability_status"], "STABLE")
        self.assertEqual(cases["shenzhen"]["route_evidence"]["assessed_run_count"], 2)
        self.assertEqual(
            cases["shenzhen"]["conditional_quality"]["stability_status"], "STABLE"
        )
        self.assertEqual(
            cases["beijing"]["route_evidence"]["stability_status"], "VARIABLE"
        )
        self.assertEqual(
            cases["beijing"]["conditional_quality"]["outcome_counts"],
            {"NEAR_EQUIVALENT": 2},
        )
        self.assertEqual(
            cases["shanghai"]["selection_structure"]["stability_status"], "STABLE"
        )
        self.assertEqual(
            cases["shanghai"]["route_evidence"]["stability_status"], "VARIABLE"
        )
        self.assertEqual(
            cases["guangzhou"]["selection_structure"]["solve_status_counts"],
            {"infeasible": 3},
        )
        self.assertEqual(
            cases["chengdu"]["selection_structure"]["stability_status"], "STABLE"
        )
        for case_id in ("shanghai", "guangzhou", "chengdu"):
            self.assertEqual(
                cases[case_id]["conditional_quality"]["stability_status"],
                "NO_COMPARABLE_RUNS",
            )

    def test_route_layer_ignores_provider_cache_source_variance(self):
        first = _case_run("cache_case", 1, "success")
        second = _case_run("cache_case", 2, "success")
        second["shadow"]["route_evidence"]["production"]["source_counts"] = {
            "process_cache_replay": 1
        }
        second["shadow"]["route_evidence"]["shadow"]["source_counts"] = {
            "provider_call": 1
        }

        case = aggregate_route_layered_stability([first, second])["cases"][0]

        self.assertEqual(case["route_evidence"]["stability_status"], "STABLE")

    def test_rebuild_preserves_results_and_recomputes_derived_fields(self):
        runs = _five_case_runs()
        report = {
            "schema_version": "1.0",
            "suite_id": "route_suite_test",
            "profile": "full",
            "generated_at": "2026-08-14T00:00:00+00:00",
            "results": runs,
            "aggregates": {"stale": True},
            "case_stability": {"stale": True},
            "privacy_contract": "identity_free_route_relations_only",
            "limitations": ["Existing limitation."],
        }
        original = json.dumps(runs, ensure_ascii=True, sort_keys=True)

        rebuilt = rebuild_route_experiment_report(report)

        self.assertEqual(
            json.dumps(rebuilt["results"], ensure_ascii=True, sort_keys=True), original
        )
        self.assertEqual(rebuilt["aggregates"]["run_count"], 15)
        self.assertEqual(
            rebuilt["layered_stability"]["funnel"]["quality_comparable_count"], 4
        )
        self.assertIn("summarized_at", rebuilt)
        self.assertEqual(rebuilt["limitations"], ["Existing limitation."])

    def test_rebuild_rejects_private_fields_and_duplicate_run_ids(self):
        run = _case_run("private_case", 1, "success")
        base = {
            "schema_version": "1.0",
            "suite_id": "route_suite_test",
            "profile": "full",
            "generated_at": "now",
            "privacy_contract": "identity_free_route_relations_only",
            "results": [run],
        }
        private = json.loads(json.dumps(base))
        private["results"][0]["city"] = "private"
        with self.assertRaisesRegex(ValueError, "private route experiment field"):
            rebuild_route_experiment_report(private)

        duplicate = json.loads(json.dumps(base))
        duplicate["results"].append({**duplicate["results"][0], "repetition": 2})
        with self.assertRaisesRegex(ValueError, "run_id"):
            rebuild_route_experiment_report(duplicate)

    def test_markdown_and_json_writers_emit_safe_aggregate_report(self):
        report = RouteExperimentRunner(
            lambda **kwargs: {
                "runs": [_projected_run(number) for number in range(1, kwargs["runs"] + 1)]
            }
        ).run(RouteExperimentSuite.model_validate(_suite_payload()))

        markdown = format_route_experiment_markdown(report)
        self.assertIn("## Comparability Funnel", markdown)
        self.assertIn("## Layered Case Stability", markdown)
        self.assertIn("## Case Stability", markdown)
        self.assertIn("## Tag Slices", markdown)
        self.assertIn("PRODUCTION_DOMINATES", markdown)

        with tempfile.TemporaryDirectory() as directory:
            json_path = Path(directory) / "report.json"
            markdown_path = Path(directory) / "report.md"
            write_route_experiment_json(report, json_path)
            write_route_experiment_markdown(report, markdown_path)
            self.assertEqual(json.loads(json_path.read_text("utf-8"))["schema_version"], "1.0")
            self.assertEqual(markdown_path.read_text("utf-8"), markdown)


if __name__ == "__main__":
    unittest.main()
