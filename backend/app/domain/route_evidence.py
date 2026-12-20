"""Typed, identity-free results for bounded route fact verification."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Literal, Optional

from .planning_problem import MeasuredInt, MeasurementSource
from .route_draft import RouteDraftSource, RouteDraftStatus


RouteTravelMode = Literal["walking"]
RouteFactSource = Literal[
    "provider_call",
    "same_call_reuse",
    "process_cache_replay",
]
RouteEvidenceStatus = Literal["complete", "partial", "unavailable"]
RouteLegOutcomeStatus = Literal["success", "failed", "budget_skipped"]

ROUTE_CALL_BUDGET_EXHAUSTED = "ROUTE_CALL_BUDGET_EXHAUSTED"


@dataclass(frozen=True, slots=True)
class RouteLegFact:
    """One provider-backed route measurement without endpoint identity."""

    order: int
    travel_mode: RouteTravelMode
    distance_m: MeasuredInt
    duration_seconds: MeasuredInt
    source: RouteFactSource

    def __post_init__(self) -> None:
        if self.order < 0:
            raise ValueError("route fact order must be non-negative")
        for measurement in (self.distance_m, self.duration_seconds):
            if (
                measurement.source != MeasurementSource.PROVIDER_FACT
                or measurement.value is None
                or measurement.value <= 0
            ):
                raise ValueError(
                    "route facts require positive provider measurements"
                )


@dataclass(frozen=True, slots=True)
class RouteLegOutcome:
    """Stable success/failure state for one ready route leg."""

    order: int
    status: RouteLegOutcomeStatus
    fact: Optional[RouteLegFact] = None
    error_code: Optional[str] = None

    def __post_init__(self) -> None:
        if self.status == "success":
            if self.fact is None or self.error_code is not None:
                raise ValueError("successful route outcome requires only a fact")
        elif self.fact is not None or not self.error_code:
            raise ValueError("unsuccessful route outcome requires only an error")


@dataclass(frozen=True, slots=True)
class SelectionRouteAssessment:
    """Bounded route evidence for one Production or Shadow selection."""

    source: RouteDraftSource
    draft_status: RouteDraftStatus
    status: RouteEvidenceStatus
    expected_leg_count: int
    ready_leg_count: int
    successful_leg_count: int
    failed_leg_count: int
    budget_skipped_leg_count: int
    outcomes: tuple[RouteLegOutcome, ...] = ()
    total_distance_m: Optional[int] = None
    total_duration_seconds: Optional[int] = None


@dataclass(frozen=True, slots=True)
class RouteEvidenceBundle:
    """The two assessments produced by one bounded execution session."""

    travel_mode: RouteTravelMode
    provider_call_budget: int
    provider_call_count: int
    production: Optional[SelectionRouteAssessment]
    shadow: Optional[SelectionRouteAssessment]

    def __post_init__(self) -> None:
        if self.provider_call_budget < 0:
            raise ValueError("provider_call_budget must be non-negative")
        if not 0 <= self.provider_call_count <= self.provider_call_budget:
            raise ValueError("provider_call_count exceeds its budget")


def project_route_assessment(
    assessment: Optional[SelectionRouteAssessment],
) -> dict[str, object]:
    """Return a coordinate- and identity-free assessment projection."""

    if assessment is None:
        return {}
    source_counts = Counter(
        outcome.fact.source
        for outcome in assessment.outcomes
        if outcome.fact is not None
    )
    error_code_counts = Counter(
        outcome.error_code
        for outcome in assessment.outcomes
        if outcome.error_code
    )
    return {
        "draft_status": assessment.draft_status,
        "status": assessment.status,
        "expected_leg_count": assessment.expected_leg_count,
        "ready_leg_count": assessment.ready_leg_count,
        "successful_leg_count": assessment.successful_leg_count,
        "failed_leg_count": assessment.failed_leg_count,
        "budget_skipped_leg_count": assessment.budget_skipped_leg_count,
        "source_counts": dict(sorted(source_counts.items())),
        "error_code_counts": dict(sorted(error_code_counts.items())),
    }


def project_route_evidence(
    bundle: Optional[RouteEvidenceBundle],
) -> dict[str, object]:
    """Project one bounded session through the public diagnostic allowlist."""

    if bundle is None:
        return {}
    return {
        "travel_mode": bundle.travel_mode,
        "provider_call_budget": bundle.provider_call_budget,
        "provider_call_count": bundle.provider_call_count,
        "production": project_route_assessment(bundle.production),
        "shadow": project_route_assessment(bundle.shadow),
    }
