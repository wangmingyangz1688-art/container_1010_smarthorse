"""Privacy-safe, case-level stability aggregates for repeated evaluations."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Any, Iterable, Mapping

from .models import EvalRunResult


INSUFFICIENT_REPETITIONS = "INSUFFICIENT_REPETITIONS"
STABLE = "STABLE"
VARIABLE = "VARIABLE"


def _evidence_state(result: EvalRunResult) -> str:
    production = (
        "PRODUCTION_ACCEPTED"
        if bool(result.metrics.get("acceptance_passed"))
        else "PRODUCTION_REJECTED"
    )
    shadow_status = result.constraint_shadow.get("solve_status")
    if shadow_status == "feasible":
        shadow = "SHADOW_FEASIBLE"
    elif shadow_status == "infeasible":
        shadow = "SHADOW_INFEASIBLE"
    else:
        shadow = "SHADOW_UNAVAILABLE"
    return f"{production}_{shadow}"


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _string_counts(values: Iterable[Any]) -> dict[str, int]:
    counts = Counter(value for value in values if isinstance(value, str) and value)
    return dict(sorted(counts.items()))


def _run_level_code_counts(
    summaries: Iterable[Mapping[str, Any]],
    field: str,
) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for summary in summaries:
        counts.update(
            {
                code
                for code in summary.get(field, [])
                if isinstance(code, str) and code
            }
        )
    return dict(sorted(counts.items()))


def _acceptance_failures(result: EvalRunResult) -> tuple[str, ...]:
    values = result.metrics.get("acceptance_failures", [])
    if not isinstance(values, list):
        return ()
    return tuple(sorted({value for value in values if isinstance(value, str) and value}))


def _semantic_signature(result: EvalRunResult) -> str:
    """Build an in-memory signature from whitelisted semantic fields only."""

    shadow = result.constraint_shadow
    safe = {
        "production_status": result.status,
        "production_error_code": result.error_code,
        "production_acceptance_passed": bool(
            result.metrics.get("acceptance_passed")
        ),
        "evidence_state": _evidence_state(result),
        "production_acceptance_failures": _acceptance_failures(result),
        "shadow_status": shadow.get("status"),
        "shadow_reason_code": shadow.get("reason_code"),
        "shadow_policy_version": shadow.get("policy_version"),
        "shadow_solve_status": shadow.get("solve_status"),
        "shadow_comparison_code": shadow.get("selection_comparison_code"),
        "shadow_catalog_attribution_code": shadow.get(
            "catalog_attribution_code"
        ),
        "shadow_selection_count": shadow.get("shadow_selection_count"),
        "production_selection_count": shadow.get("production_selection_count"),
        "selection_overlap_count": shadow.get("selection_overlap_count"),
        "production_catalog_member_count": shadow.get(
            "production_catalog_member_count"
        ),
        "production_outside_catalog_count": shadow.get(
            "production_outside_catalog_count"
        ),
        "shadow_category_counts": shadow.get("shadow_category_counts"),
        "production_category_counts": shadow.get(
            "production_category_counts"
        ),
        "category_sequence_matches": shadow.get("category_sequence_matches"),
        "category_comparison_code": shadow.get("category_comparison_code"),
        "shadow_violation_codes": tuple(
            sorted(
                {
                    code
                    for code in shadow.get("violation_codes", [])
                    if isinstance(code, str) and code
                }
            )
        ),
    }
    return json.dumps(safe, ensure_ascii=True, sort_keys=True)


def _aggregate_case(results: list[EvalRunResult]) -> dict[str, Any]:
    ordered = sorted(results, key=lambda result: (result.repetition, result.run_id))
    shadow_summaries = [result.constraint_shadow for result in ordered]
    signatures = Counter(_semantic_signature(result) for result in ordered)
    repetition_count = len({result.repetition for result in ordered})
    semantic_variant_count = len(signatures)
    dominant_variant_count = max(signatures.values(), default=0)

    if repetition_count < 2:
        stability_status = INSUFFICIENT_REPETITIONS
    elif semantic_variant_count == 1:
        stability_status = STABLE
    else:
        stability_status = VARIABLE

    acceptance_pass_count = sum(
        bool(result.metrics.get("acceptance_passed")) for result in ordered
    )
    acceptance_failure_counts: Counter[str] = Counter()
    for result in ordered:
        acceptance_failure_counts.update(_acceptance_failures(result))

    return {
        "case_id": ordered[0].case_id,
        "mode": ordered[0].mode,
        "run_count": len(ordered),
        "repetition_count": repetition_count,
        "stability_status": stability_status,
        "semantic_variant_count": semantic_variant_count,
        "dominant_variant_count": dominant_variant_count,
        "dominant_variant_rate": _rate(dominant_variant_count, len(ordered)),
        "production_status_counts": _string_counts(
            result.status for result in ordered
        ),
        "production_error_code_counts": _string_counts(
            result.error_code for result in ordered
        ),
        "production_acceptance_pass_count": acceptance_pass_count,
        "production_acceptance_rate": _rate(
            acceptance_pass_count,
            len(ordered),
        ),
        "production_failure_code_counts": dict(
            sorted(acceptance_failure_counts.items())
        ),
        "evidence_state_counts": _string_counts(
            _evidence_state(result) for result in ordered
        ),
        "shadow_status_counts": _string_counts(
            summary.get("status") for summary in shadow_summaries
        ),
        "shadow_reason_code_counts": _string_counts(
            summary.get("reason_code") for summary in shadow_summaries
        ),
        "shadow_policy_version_counts": _string_counts(
            summary.get("policy_version") for summary in shadow_summaries
        ),
        "shadow_solve_status_counts": _string_counts(
            summary.get("solve_status") for summary in shadow_summaries
        ),
        "shadow_comparison_code_counts": _string_counts(
            summary.get("selection_comparison_code")
            for summary in shadow_summaries
        ),
        "shadow_catalog_attribution_code_counts": _string_counts(
            summary.get("catalog_attribution_code")
            for summary in shadow_summaries
        ),
        "shadow_category_comparison_code_counts": _string_counts(
            summary.get("category_comparison_code")
            for summary in shadow_summaries
        ),
        "shadow_violation_code_counts": _run_level_code_counts(
            shadow_summaries,
            "violation_codes",
        ),
    }


def aggregate_case_stability(results: Iterable[EvalRunResult]) -> dict[str, Any]:
    """Aggregate repeated runs by case and mode without exposing plan identity."""

    grouped: dict[tuple[str, str], list[EvalRunResult]] = defaultdict(list)
    for result in results:
        grouped[(result.case_id, result.mode)].append(result)

    output: dict[str, Any] = {}
    for mode in ("fast", "agent"):
        cases = [
            _aggregate_case(group)
            for (case_id, group_mode), group in sorted(grouped.items())
            if group_mode == mode
        ]
        status_counts = _string_counts(
            case["stability_status"] for case in cases
        )
        assessable_count = sum(
            case["stability_status"] != INSUFFICIENT_REPETITIONS
            for case in cases
        )
        stable_count = status_counts.get(STABLE, 0)
        evidence_state_counts: Counter[str] = Counter()
        for case in cases:
            evidence_state_counts.update(case["evidence_state_counts"])
        output[mode] = {
            "run_count": sum(case["run_count"] for case in cases),
            "case_count": len(cases),
            "assessable_case_count": assessable_count,
            "stable_case_count": stable_count,
            "variable_case_count": status_counts.get(VARIABLE, 0),
            "insufficient_repetition_case_count": status_counts.get(
                INSUFFICIENT_REPETITIONS,
                0,
            ),
            "stable_case_rate": _rate(stable_count, assessable_count),
            "stability_status_counts": status_counts,
            "evidence_state_counts": dict(sorted(evidence_state_counts.items())),
            "cases": cases,
        }
    return output
