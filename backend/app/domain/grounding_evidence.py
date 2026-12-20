"""Request-local provider evidence retained from post-generation grounding."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .planning_problem import CoordinateSource, PlanningLocation


GroundingEvidenceSource = Literal[
    "amap_rest_grounding",
    "amap_context_candidate",
]
GroundingPlaceCategory = Literal["venue", "restaurant"]


@dataclass(frozen=True, slots=True)
class GroundingPlaceReceipt:
    """One provider-backed endpoint selected during final grounding."""

    candidate_id: str
    category: GroundingPlaceCategory
    location: PlanningLocation
    source: GroundingEvidenceSource = "amap_rest_grounding"

    def __post_init__(self) -> None:
        if not self.candidate_id.startswith("amap:"):
            raise ValueError("grounding receipt requires a normalized Amap ID")
        if self.category not in {"venue", "restaurant"}:
            raise ValueError("grounding receipt requires a supported category")
        if self.location.source != CoordinateSource.PROVIDER_FACT:
            raise ValueError("grounding receipt location must be a provider fact")
