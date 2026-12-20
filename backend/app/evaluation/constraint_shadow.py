"""Safe evaluation projections and aggregates for constraint shadow runs."""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable, Mapping, Optional

from ..agents.run_state import ConstraintShadowArtifacts
from ..domain.route_draft import project_route_draft
from ..domain.route_evidence import project_route_evidence
from ..domain.route_quality import project_route_quality


def project_constraint_shadow(
    artifacts: Optional[ConstraintShadowArtifacts],
) -> dict[str, Any]:
    """Project request-local artifacts without exposing candidate identity data."""

    if artifacts is None:
        return {}

    problem = artifacts.problem
    solve_result = artifacts.solve_result
    comparison = artifacts.selection_comparison
    attribution = artifacts.selection_attribution
    return {
        "status": artifacts.status,
        "policy_version": artifacts.policy_version,
        "reason_code": artifacts.reason_code,
        "requirement_count": len(problem.requirements) if problem else 0,
        "candidate_count": len(problem.candidates) if problem else 0,
        "solve_status": solve_result.status if solve_result else None,
        "selection_count": len(solve_result.selections) if solve_result else 0,
        "selection_matches": artifacts.selection_matches,
        "selection_comparison_code": comparison.code if comparison else None,
        "shadow_selection_count": (
            comparison.shadow_selection_count if comparison else 0
        ),
        "production_selection_count": (
            comparison.production_selection_count
            if comparison
            else len(artifacts.production_candidate_ids)
        ),
        "selection_overlap_count": comparison.overlap_count if comparison else 0,
        "catalog_attribution_code": (
            attribution.catalog_attribution_code if attribution else None
        ),
        "production_catalog_member_count": (
            attribution.production_catalog_member_count if attribution else 0
        ),
        "production_outside_catalog_count": (
            attribution.production_outside_catalog_count if attribution else 0
        ),
        "shadow_category_counts": (
            dict(attribution.shadow_category_counts) if attribution else {}
        ),
        "production_category_counts": (
            dict(attribution.production_category_counts) if attribution else {}
        ),
        "category_sequence_matches": (
            attribution.category_sequence_matches if attribution else None
        ),
        "category_comparison_code": (
            attribution.category_comparison_code if attribution else None
        ),
        "violation_codes": (
            sorted({violation.code for violation in solve_result.violations})
            if solve_result
            else []
        ),
        "mapping_issue_codes": sorted(set(artifacts.mapping_issue_codes)),
        "candidate_admission": [
            {
                "category": item.category,
                "candidate_count": item.candidate_count,
                "grounded_count": item.grounded_count,
                "missing_provider_id_count": item.missing_provider_id_count,
                "generic_name_count": item.generic_name_count,
                "invalid_coordinates_count": item.invalid_coordinates_count,
            }
            for item in artifacts.candidate_admission
        ],
        "requirement_admission": [
            {
                "order": item.order,
                "category": item.category,
                "matching_candidate_count": item.matching_candidate_count,
                "grounded_matching_candidate_count": (
                    item.grounded_matching_candidate_count
                ),
            }
            for item in artifacts.requirement_admission
        ],
        "route_readiness": {
            "production": (
                project_route_draft(artifacts.production_route_draft)
                if artifacts.production_route_draft
                else {}
            ),
            "shadow": (
                project_route_draft(artifacts.shadow_route_draft)
                if artifacts.shadow_route_draft
                else {}
            ),
        },
        "route_evidence": project_route_evidence(artifacts.route_evidence),
        "route_quality": project_route_quality(artifacts.route_quality),
    }


def _rate(numerator: int, denominator: int) -> Optional[float]:
    return round(numerator / denominator, 4) if denominator else None


def _code_counts(
    summaries: Iterable[Mapping[str, Any]],
    field: str,
) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for summary in summaries:
        codes = {
            code
            for code in summary.get(field, [])
            if isinstance(code, str) and code
        }
        counts.update(codes)
    return dict(sorted(counts.items()))


def aggregate_constraint_shadows(
    summaries: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Aggregate safe summaries with explicit, non-misleading denominators."""

    items = [dict(summary) for summary in summaries]
    reported = [summary for summary in items if summary]
    evaluated = [
        summary for summary in reported if summary.get("status") == "evaluated"
    ]
    skipped = [summary for summary in reported if summary.get("status") == "skipped"]
    failed = [summary for summary in reported if summary.get("status") == "failed"]
    feasible = [
        summary for summary in evaluated if summary.get("solve_status") == "feasible"
    ]
    infeasible = [
        summary for summary in evaluated if summary.get("solve_status") == "infeasible"
    ]
    comparable = [
        summary
        for summary in evaluated
        if isinstance(summary.get("selection_matches"), bool)
    ]
    matching = [
        summary for summary in comparable if summary["selection_matches"] is True
    ]

    policy_counts = Counter(
        version
        for version in (summary.get("policy_version") for summary in reported)
        if isinstance(version, str) and version
    )
    reason_counts = Counter(
        reason
        for reason in (summary.get("reason_code") for summary in reported)
        if isinstance(reason, str) and reason
    )

    return {
        "run_count": len(items),
        "reported_count": len(reported),
        "evaluated_count": len(evaluated),
        "skipped_count": len(skipped),
        "failed_count": len(failed),
        "evaluation_rate": _rate(len(evaluated), len(items)),
        "feasible_count": len(feasible),
        "infeasible_count": len(infeasible),
        "feasible_rate": _rate(len(feasible), len(evaluated)),
        "comparable_count": len(comparable),
        "selection_match_count": len(matching),
        "selection_match_rate": _rate(len(matching), len(comparable)),
        "policy_version_counts": dict(sorted(policy_counts.items())),
        "reason_code_counts": dict(sorted(reason_counts.items())),
        "violation_code_counts": _code_counts(evaluated, "violation_codes"),
        "mapping_issue_code_counts": _code_counts(
            evaluated,
            "mapping_issue_codes",
        ),
        "selection_comparison_code_counts": dict(
            sorted(
                Counter(
                    code
                    for code in (
                        summary.get("selection_comparison_code")
                        for summary in evaluated
                    )
                    if isinstance(code, str) and code
                ).items()
            )
        ),
        "catalog_attribution_code_counts": dict(
            sorted(
                Counter(
                    code
                    for code in (
                        summary.get("catalog_attribution_code")
                        for summary in evaluated
                    )
                    if isinstance(code, str) and code
                ).items()
            )
        ),
        "category_comparison_code_counts": dict(
            sorted(
                Counter(
                    code
                    for code in (
                        summary.get("category_comparison_code")
                        for summary in evaluated
                    )
                    if isinstance(code, str) and code
                ).items()
            )
        ),
    }
