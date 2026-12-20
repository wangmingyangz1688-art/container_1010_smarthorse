"""Pure, identity-free comparison of two complete route assessments."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from .route_evidence import SelectionRouteAssessment


ROUTE_QUALITY_POLICY_VERSION = "walking-route-quality-v1"
ROUTE_DISTANCE_ABSOLUTE_TOLERANCE_M = 100
ROUTE_DURATION_ABSOLUTE_TOLERANCE_SECONDS = 60
ROUTE_RELATIVE_TOLERANCE = 0.05

RouteQualityStatus = Literal["comparable", "not_comparable"]
RouteQualityReason = Literal[
    "PRODUCTION_ROUTE_INCOMPLETE",
    "SHADOW_ROUTE_INCOMPLETE",
    "NO_ROUTE_LEGS",
    "EXPECTED_LEG_COUNT_MISMATCH",
    "CATEGORY_SEQUENCE_UNAVAILABLE",
    "CATEGORY_SEQUENCE_MISMATCH",
    "ROUTE_TOTALS_UNAVAILABLE",
]
RouteMetricRelation = Literal[
    "SHADOW_BETTER",
    "PRODUCTION_BETTER",
    "WITHIN_TOLERANCE",
]
RouteQualityOutcome = Literal[
    "SHADOW_DOMINATES",
    "PRODUCTION_DOMINATES",
    "NEAR_EQUIVALENT",
    "TRADEOFF",
]


@dataclass(frozen=True, slots=True)
class RouteQualityComparison:
    """Versioned comparison; exact totals remain request-local only."""

    status: RouteQualityStatus
    policy_version: str = ROUTE_QUALITY_POLICY_VERSION
    reason_code: Optional[RouteQualityReason] = None
    distance_relation: Optional[RouteMetricRelation] = None
    duration_relation: Optional[RouteMetricRelation] = None
    outcome: Optional[RouteQualityOutcome] = None
    distance_difference_m: Optional[int] = None
    duration_difference_seconds: Optional[int] = None
    distance_relative_difference: Optional[float] = None
    duration_relative_difference: Optional[float] = None

    def __post_init__(self) -> None:
        comparable_fields = (
            self.distance_relation,
            self.duration_relation,
            self.outcome,
            self.distance_difference_m,
            self.duration_difference_seconds,
            self.distance_relative_difference,
            self.duration_relative_difference,
        )
        if self.status == "comparable":
            if self.reason_code is not None or any(
                value is None for value in comparable_fields
            ):
                raise ValueError(
                    "comparable route quality requires complete comparison fields"
                )
        elif self.reason_code is None or any(
            value is not None for value in comparable_fields
        ):
            raise ValueError(
                "not-comparable route quality requires only a reason code"
            )


def compare_route_quality(
    production: Optional[SelectionRouteAssessment],
    shadow: Optional[SelectionRouteAssessment],
    *,
    category_sequence_matches: Optional[bool],
) -> RouteQualityComparison:
    """Compare like-for-like complete routes with materiality thresholds."""

    if production is None or production.status != "complete":
        return _not_comparable("PRODUCTION_ROUTE_INCOMPLETE")
    if shadow is None or shadow.status != "complete":
        return _not_comparable("SHADOW_ROUTE_INCOMPLETE")
    if production.expected_leg_count <= 0 or shadow.expected_leg_count <= 0:
        return _not_comparable("NO_ROUTE_LEGS")
    if production.expected_leg_count != shadow.expected_leg_count:
        return _not_comparable("EXPECTED_LEG_COUNT_MISMATCH")
    if category_sequence_matches is None:
        return _not_comparable("CATEGORY_SEQUENCE_UNAVAILABLE")
    if category_sequence_matches is not True:
        return _not_comparable("CATEGORY_SEQUENCE_MISMATCH")

    totals = (
        production.total_distance_m,
        shadow.total_distance_m,
        production.total_duration_seconds,
        shadow.total_duration_seconds,
    )
    if any(value is None or value <= 0 for value in totals):
        return _not_comparable("ROUTE_TOTALS_UNAVAILABLE")

    production_distance = int(production.total_distance_m)
    shadow_distance = int(shadow.total_distance_m)
    production_duration = int(production.total_duration_seconds)
    shadow_duration = int(shadow.total_duration_seconds)
    distance_relation, distance_difference, distance_relative = _compare_metric(
        production_distance,
        shadow_distance,
        absolute_tolerance=ROUTE_DISTANCE_ABSOLUTE_TOLERANCE_M,
    )
    duration_relation, duration_difference, duration_relative = _compare_metric(
        production_duration,
        shadow_duration,
        absolute_tolerance=ROUTE_DURATION_ABSOLUTE_TOLERANCE_SECONDS,
    )
    outcome = _overall_outcome(distance_relation, duration_relation)
    return RouteQualityComparison(
        status="comparable",
        distance_relation=distance_relation,
        duration_relation=duration_relation,
        outcome=outcome,
        distance_difference_m=distance_difference,
        duration_difference_seconds=duration_difference,
        distance_relative_difference=distance_relative,
        duration_relative_difference=duration_relative,
    )


def project_route_quality(
    comparison: Optional[RouteQualityComparison],
) -> dict[str, object]:
    """Project only policy and qualitative relations, never exact route totals."""

    if comparison is None:
        return {}
    return {
        "status": comparison.status,
        "policy_version": comparison.policy_version,
        "reason_code": comparison.reason_code,
        "distance_relation": comparison.distance_relation,
        "duration_relation": comparison.duration_relation,
        "outcome": comparison.outcome,
    }


def _not_comparable(reason: RouteQualityReason) -> RouteQualityComparison:
    return RouteQualityComparison(
        status="not_comparable",
        reason_code=reason,
    )


def _compare_metric(
    production: int,
    shadow: int,
    *,
    absolute_tolerance: int,
) -> tuple[RouteMetricRelation, int, float]:
    difference = shadow - production
    absolute_difference = abs(difference)
    relative_difference = absolute_difference / production
    if (
        absolute_difference < absolute_tolerance
        or relative_difference < ROUTE_RELATIVE_TOLERANCE
    ):
        relation: RouteMetricRelation = "WITHIN_TOLERANCE"
    elif difference < 0:
        relation = "SHADOW_BETTER"
    else:
        relation = "PRODUCTION_BETTER"
    return relation, difference, round(relative_difference, 6)


def _overall_outcome(
    distance: RouteMetricRelation,
    duration: RouteMetricRelation,
) -> RouteQualityOutcome:
    relations = {distance, duration}
    if relations == {"WITHIN_TOLERANCE"}:
        return "NEAR_EQUIVALENT"
    if "SHADOW_BETTER" in relations and "PRODUCTION_BETTER" in relations:
        return "TRADEOFF"
    if "SHADOW_BETTER" in relations:
        return "SHADOW_DOMINATES"
    if "PRODUCTION_BETTER" in relations:
        return "PRODUCTION_DOMINATES"
    return "NEAR_EQUIVALENT"
