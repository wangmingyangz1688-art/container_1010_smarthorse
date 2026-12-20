import json
import unittest

from app.evaluation.case_stability import aggregate_case_stability
from app.evaluation.models import EvalRunResult


def _result(
    *,
    run_id: str,
    repetition: int,
    case_id: str = "case_one",
    mode: str = "fast",
    status: str = "success",
    acceptance_passed: bool = True,
    acceptance_failures=None,
    shadow=None,
    duration_ms: float = 10,
    plan=None,
) -> EvalRunResult:
    return EvalRunResult(
        run_id=run_id,
        case_id=case_id,
        mode=mode,
        repetition=repetition,
        status=status,
        plan_id=f"plan-{run_id}",
        duration_ms=duration_ms,
        metrics={
            "acceptance_passed": acceptance_passed,
            "acceptance_failures": acceptance_failures or [],
        },
        replay={},
        constraint_shadow=shadow
        or {
            "status": "evaluated",
            "policy_version": "fast-shadow-v2",
            "solve_status": "feasible",
            "selection_comparison_code": "EXACT_MATCH",
            "violation_codes": [],
        },
        trace=[],
        plan=plan,
    )


class EvalCaseStabilityTests(unittest.TestCase):
    def test_repeated_semantics_are_stable_and_ignore_runtime_identity(self):
        results = [
            _result(
                run_id="run-one",
                repetition=1,
                duration_ms=10,
                plan={"place_id": "amap:sensitive-one"},
            ),
            _result(
                run_id="run-two",
                repetition=2,
                duration_ms=9999,
                plan={"place_id": "amap:sensitive-two"},
            ),
            _result(
                run_id="run-three",
                repetition=3,
                duration_ms=42,
                plan={"place_id": "amap:sensitive-three"},
            ),
        ]

        aggregate = aggregate_case_stability(results)
        case = aggregate["fast"]["cases"][0]

        self.assertEqual(case["stability_status"], "STABLE")
        self.assertEqual(case["semantic_variant_count"], 1)
        self.assertEqual(case["dominant_variant_count"], 3)
        self.assertEqual(case["dominant_variant_rate"], 1.0)
        self.assertEqual(aggregate["fast"]["stable_case_rate"], 1.0)
        serialized = json.dumps(aggregate, ensure_ascii=False)
        self.assertNotIn("sensitive-one", serialized)
        self.assertNotIn("run-one", serialized)
        self.assertNotIn("plan-run-one", serialized)

    def test_semantic_changes_are_variable_with_safe_distributions(self):
        results = [
            _result(run_id="run-one", repetition=1),
            _result(
                run_id="run-two",
                repetition=2,
                acceptance_passed=False,
                acceptance_failures=["validator", "validator"],
                shadow={
                    "status": "evaluated",
                    "policy_version": "fast-shadow-v2",
                    "solve_status": "feasible",
                    "selection_comparison_code": "PARTIAL_OVERLAP",
                    "violation_codes": [],
                },
            ),
            _result(
                run_id="run-three",
                repetition=3,
                status="degraded",
                acceptance_passed=False,
                acceptance_failures=["expected_status"],
                shadow={
                    "status": "evaluated",
                    "policy_version": "fast-shadow-v2",
                    "solve_status": "infeasible",
                    "selection_comparison_code": None,
                    "violation_codes": [
                        "BUDGET_EXCEEDED",
                        "BUDGET_EXCEEDED",
                    ],
                },
            ),
        ]

        case = aggregate_case_stability(results)["fast"]["cases"][0]

        self.assertEqual(case["stability_status"], "VARIABLE")
        self.assertEqual(case["semantic_variant_count"], 3)
        self.assertEqual(case["dominant_variant_count"], 1)
        self.assertEqual(case["dominant_variant_rate"], 0.3333)
        self.assertEqual(
            case["production_status_counts"],
            {"degraded": 1, "success": 2},
        )
        self.assertEqual(case["production_acceptance_pass_count"], 1)
        self.assertEqual(case["production_acceptance_rate"], 0.3333)
        self.assertEqual(
            case["production_failure_code_counts"],
            {"expected_status": 1, "validator": 1},
        )
        self.assertEqual(
            case["evidence_state_counts"],
            {
                "PRODUCTION_ACCEPTED_SHADOW_FEASIBLE": 1,
                "PRODUCTION_REJECTED_SHADOW_FEASIBLE": 1,
                "PRODUCTION_REJECTED_SHADOW_INFEASIBLE": 1,
            },
        )
        self.assertEqual(
            case["shadow_solve_status_counts"],
            {"feasible": 2, "infeasible": 1},
        )
        self.assertEqual(
            case["shadow_comparison_code_counts"],
            {"EXACT_MATCH": 1, "PARTIAL_OVERLAP": 1},
        )
        self.assertEqual(
            case["shadow_violation_code_counts"],
            {"BUDGET_EXCEEDED": 1},
        )

    def test_single_repetition_is_insufficient_not_stable(self):
        aggregate = aggregate_case_stability(
            [_result(run_id="run-one", repetition=1)]
        )
        case = aggregate["fast"]["cases"][0]

        self.assertEqual(
            case["stability_status"],
            "INSUFFICIENT_REPETITIONS",
        )
        self.assertEqual(aggregate["fast"]["assessable_case_count"], 0)
        self.assertIsNone(aggregate["fast"]["stable_case_rate"])

    def test_identical_skips_are_stable_and_modes_remain_separate(self):
        skipped = {
            "status": "skipped",
            "policy_version": "fast-shadow-v2",
            "reason_code": "STRUCTURED_CANDIDATES_UNAVAILABLE",
            "violation_codes": [],
        }
        results = [
            _result(
                run_id="agent-one",
                repetition=1,
                mode="agent",
                shadow=skipped,
            ),
            _result(
                run_id="agent-two",
                repetition=2,
                mode="agent",
                shadow=skipped,
            ),
        ]

        aggregate = aggregate_case_stability(results)

        self.assertEqual(aggregate["fast"]["case_count"], 0)
        self.assertEqual(aggregate["agent"]["stable_case_count"], 1)
        self.assertEqual(
            aggregate["agent"]["cases"][0]["shadow_status_counts"],
            {"skipped": 2},
        )
        self.assertEqual(
            aggregate["agent"]["cases"][0]["shadow_reason_code_counts"],
            {"STRUCTURED_CANDIDATES_UNAVAILABLE": 2},
        )
        self.assertEqual(
            aggregate["agent"]["evidence_state_counts"],
            {"PRODUCTION_ACCEPTED_SHADOW_UNAVAILABLE": 2},
        )

    def test_policy_version_change_creates_a_semantic_variant(self):
        v1 = {
            "status": "evaluated",
            "policy_version": "fast-shadow-v1",
            "solve_status": "feasible",
            "selection_comparison_code": "EXACT_MATCH",
            "violation_codes": [],
        }
        v2 = {**v1, "policy_version": "fast-shadow-v2"}

        case = aggregate_case_stability(
            [
                _result(run_id="run-one", repetition=1, shadow=v1),
                _result(run_id="run-two", repetition=2, shadow=v2),
            ]
        )["fast"]["cases"][0]

        self.assertEqual(case["stability_status"], "VARIABLE")
        self.assertEqual(
            case["shadow_policy_version_counts"],
            {"fast-shadow-v1": 1, "fast-shadow-v2": 1},
        )

    def test_selection_count_change_creates_a_semantic_variant(self):
        first = {
            "status": "evaluated",
            "policy_version": "fast-shadow-v2",
            "solve_status": "feasible",
            "selection_comparison_code": "SHADOW_SUBSEQUENCE_OF_PRODUCTION",
            "shadow_selection_count": 1,
            "production_selection_count": 3,
            "selection_overlap_count": 1,
            "violation_codes": [],
        }
        second = {
            **first,
            "shadow_selection_count": 2,
            "selection_overlap_count": 2,
        }

        case = aggregate_case_stability(
            [
                _result(run_id="run-one", repetition=1, shadow=first),
                _result(run_id="run-two", repetition=2, shadow=second),
            ]
        )["fast"]["cases"][0]

        self.assertEqual(case["stability_status"], "VARIABLE")
        self.assertEqual(case["semantic_variant_count"], 2)

    def test_catalog_attribution_change_creates_a_semantic_variant(self):
        first = {
            "status": "evaluated",
            "policy_version": "agent-shadow-v1",
            "solve_status": "feasible",
            "selection_comparison_code": "DISJOINT_SELECTIONS",
            "catalog_attribution_code": (
                "PRODUCTION_OUTSIDE_CONTEXT_CATALOG"
            ),
            "production_catalog_member_count": 0,
            "production_outside_catalog_count": 2,
            "shadow_category_counts": {"restaurant": 1, "venue": 1},
            "production_category_counts": {"restaurant": 1, "venue": 1},
            "category_sequence_matches": True,
            "violation_codes": [],
        }
        second = {
            **first,
            "catalog_attribution_code": (
                "PRODUCTION_PARTIALLY_IN_CONTEXT_CATALOG"
            ),
            "production_catalog_member_count": 1,
            "production_outside_catalog_count": 1,
        }

        case = aggregate_case_stability(
            [
                _result(run_id="run-one", repetition=1, shadow=first),
                _result(run_id="run-two", repetition=2, shadow=second),
            ]
        )["fast"]["cases"][0]

        self.assertEqual(case["stability_status"], "VARIABLE")
        self.assertEqual(case["semantic_variant_count"], 2)
        self.assertEqual(
            case["shadow_catalog_attribution_code_counts"],
            {
                "PRODUCTION_OUTSIDE_CONTEXT_CATALOG": 1,
                "PRODUCTION_PARTIALLY_IN_CONTEXT_CATALOG": 1,
            },
        )

    def test_empty_input_has_explicit_zero_summaries(self):
        aggregate = aggregate_case_stability([])

        self.assertEqual(aggregate["fast"]["run_count"], 0)
        self.assertEqual(aggregate["agent"]["case_count"], 0)
        self.assertIsNone(aggregate["fast"]["stable_case_rate"])


if __name__ == "__main__":
    unittest.main()
