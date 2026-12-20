"""Pure route-leg drafts built before any external routing provider call."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Mapping, Optional, Sequence

from .planning_problem import (
    CoordinateSource,
    PlanningLocation,
    PlanningProblem,
)


RouteDraftSource = Literal["production", "shadow"]
RouteDraftStatus = Literal["complete", "partial", "unavailable"]


@dataclass(frozen=True, slots=True)
class RouteEndpoint:
    """Internal endpoint identity plus its validated spatial fact."""

    kind: Literal["origin", "candidate"]
    location: PlanningLocation
    candidate_id: Optional[str] = None

    def __post_init__(self) -> None:
        if self.kind == "origin" and self.candidate_id is not None:
            raise ValueError("origin endpoint must not carry a candidate_id")
        if self.kind == "candidate" and not self.candidate_id:
            raise ValueError("candidate endpoint requires candidate_id")


@dataclass(frozen=True, slots=True)
class RouteLegRequest:
    """One adjacent, executable route query; no provider call is made here."""

    order: int
    origin: RouteEndpoint
    destination: RouteEndpoint

    def __post_init__(self) -> None:
        if self.order < 0:
            raise ValueError("route leg order must be non-negative")


@dataclass(frozen=True, slots=True)
class SelectionRouteDraft:
    """Route readiness for one ordered Production or Shadow selection."""

    source: RouteDraftSource
    status: RouteDraftStatus
    selection_count: int
    located_selection_count: int
    expected_leg_count: int
    ready_leg_count: int
    missing_endpoint_leg_count: int
    origin_available: bool
    supplemental_location_count: int = 0
    legs: tuple[RouteLegRequest, ...] = ()


def build_selection_route_draft(
    problem: PlanningProblem,
    selection_ids: Sequence[str],
    *,
    source: RouteDraftSource,
    supplemental_locations: Optional[Mapping[str, PlanningLocation]] = None,
) -> SelectionRouteDraft:
    """Build adjacent requests from catalog facts plus trusted supplements."""

    ordered_ids = tuple(selection_ids)
    candidates = {
        candidate.candidate_id: candidate for candidate in problem.candidates
    }
    supplements = {
        candidate_id: location
        for candidate_id, location in (supplemental_locations or {}).items()
        if location.source == CoordinateSource.PROVIDER_FACT
    }
    selected_locations: list[Optional[PlanningLocation]] = []
    supplemental_location_count = 0
    for candidate_id in ordered_ids:
        catalog_location = (
            candidates[candidate_id].location
            if candidate_id in candidates
            else None
        )
        location = catalog_location or supplements.get(candidate_id)
        selected_locations.append(location)
        supplemental_location_count += int(
            catalog_location is None and location is not None
        )
    located_selection_count = sum(
        location is not None for location in selected_locations
    )
    expected_leg_count = len(ordered_ids)
    legs: list[RouteLegRequest] = []

    previous = (
        RouteEndpoint(kind="origin", location=problem.origin_location)
        if problem.origin_location is not None
        else None
    )
    for order, (candidate_id, location) in enumerate(
        zip(ordered_ids, selected_locations)
    ):
        current = (
            RouteEndpoint(
                kind="candidate",
                candidate_id=candidate_id,
                location=location,
            )
            if location is not None
            else None
        )
        if previous is not None and current is not None:
            legs.append(
                RouteLegRequest(
                    order=order,
                    origin=previous,
                    destination=current,
                )
            )
        previous = current

    ready_leg_count = len(legs)
    missing_endpoint_leg_count = expected_leg_count - ready_leg_count
    if expected_leg_count and ready_leg_count == expected_leg_count:
        status: RouteDraftStatus = "complete"
    elif ready_leg_count:
        status = "partial"
    else:
        status = "unavailable"

    return SelectionRouteDraft(
        source=source,
        status=status,
        selection_count=len(ordered_ids),
        located_selection_count=located_selection_count,
        expected_leg_count=expected_leg_count,
        ready_leg_count=ready_leg_count,
        missing_endpoint_leg_count=missing_endpoint_leg_count,
        origin_available=problem.origin_location is not None,
        supplemental_location_count=supplemental_location_count,
        legs=tuple(legs),
    )


def project_route_draft(draft: SelectionRouteDraft) -> dict[str, object]:
    """Identity-free projection safe for Trace, evaluation, and probes."""

    return {
        "status": draft.status,
        "selection_count": draft.selection_count,
        "located_selection_count": draft.located_selection_count,
        "expected_leg_count": draft.expected_leg_count,
        "ready_leg_count": draft.ready_leg_count,
        "missing_endpoint_leg_count": draft.missing_endpoint_leg_count,
        "origin_available": draft.origin_available,
        "supplemental_location_count": draft.supplemental_location_count,
    }
