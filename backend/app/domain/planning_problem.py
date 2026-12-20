"""Typed contracts for deterministic constraint-based itinerary planning."""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


ShortText = Annotated[str, Field(min_length=1, max_length=160)]


class _ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )


class MeasurementSource(str, Enum):
    """Provenance for values that must never silently default to zero."""

    PROVIDER_FACT = "provider_fact"
    DETERMINISTIC_ESTIMATE = "deterministic_estimate"
    UNKNOWN = "unknown"


class CoordinateSource(str, Enum):
    """Provenance for a validated point carried into spatial planning."""

    PROVIDER_FACT = "provider_fact"
    REQUEST_FACT = "request_fact"
    EVALUATION_REPLAY = "evaluation_replay"


class PlanningLocation(_ContractModel):
    """Validated coordinates; absence must be represented by ``None``."""

    longitude: float = Field(ge=-180, le=180)
    latitude: float = Field(ge=-90, le=90)
    source: CoordinateSource

    @model_validator(mode="after")
    def reject_zero_placeholder(self) -> "PlanningLocation":
        if self.longitude == 0 and self.latitude == 0:
            raise ValueError("0,0 must not represent an unknown location")
        return self


class MeasuredInt(_ContractModel):
    """A non-negative integer together with its explicit provenance."""

    value: Optional[int] = Field(default=None, ge=0)
    source: MeasurementSource = MeasurementSource.UNKNOWN

    @model_validator(mode="after")
    def validate_value_source_pair(self) -> "MeasuredInt":
        if self.source == MeasurementSource.UNKNOWN and self.value is not None:
            raise ValueError("unknown measurement must not carry a value")
        if self.source != MeasurementSource.UNKNOWN and self.value is None:
            raise ValueError("known measurement must carry a value")
        return self


class PlanningWindow(_ContractModel):
    """Absolute minute window; values above 1440 can represent next day."""

    start_minute: int = Field(ge=0, le=2879)
    end_minute: int = Field(ge=1, le=2880)

    @model_validator(mode="after")
    def validate_order(self) -> "PlanningWindow":
        if self.end_minute <= self.start_minute:
            raise ValueError("end_minute must be after start_minute")
        return self

    @property
    def duration_minutes(self) -> int:
        return self.end_minute - self.start_minute


class PlanningRequirement(_ContractModel):
    """One ordered hard stop requirement in the itinerary."""

    requirement_id: ShortText
    order: int = Field(ge=0)
    category: Annotated[str, Field(max_length=80)] = ""
    required_keyword: Annotated[str, Field(max_length=80)] = ""

    @model_validator(mode="after")
    def validate_match_rule(self) -> "PlanningRequirement":
        if not self.category and not self.required_keyword:
            raise ValueError("requirement needs category or required_keyword")
        return self


class PlanningCandidate(_ContractModel):
    """Normalized candidate consumed by deterministic planners."""

    candidate_id: ShortText
    category: Annotated[str, Field(max_length=80)] = ""
    tags: tuple[ShortText, ...] = ()
    grounded: bool = True
    location: Optional[PlanningLocation] = None
    cost_yuan: MeasuredInt = Field(default_factory=MeasuredInt)
    duration_minutes: MeasuredInt = Field(default_factory=MeasuredInt)
    distance_m: MeasuredInt = Field(default_factory=MeasuredInt)


class PlanningProblem(_ContractModel):
    """A complete, side-effect-free planning problem for one request."""

    window: PlanningWindow
    requirements: tuple[PlanningRequirement, ...] = Field(min_length=1)
    candidates: tuple[PlanningCandidate, ...] = ()
    origin_location: Optional[PlanningLocation] = None
    budget_limit_yuan: Optional[int] = Field(default=None, ge=0)
    max_distance_m: Optional[int] = Field(default=None, ge=0)
    preferred_tags: tuple[ShortText, ...] = ()
    scenario_tags: tuple[ShortText, ...] = ()

    @model_validator(mode="after")
    def validate_stable_identity(self) -> "PlanningProblem":
        requirement_ids = [item.requirement_id for item in self.requirements]
        requirement_orders = [item.order for item in self.requirements]
        candidate_ids = [item.candidate_id for item in self.candidates]
        if len(requirement_ids) != len(set(requirement_ids)):
            raise ValueError("requirement_id values must be unique")
        if len(requirement_orders) != len(set(requirement_orders)):
            raise ValueError("requirement order values must be unique")
        if len(candidate_ids) != len(set(candidate_ids)):
            raise ValueError("candidate_id values must be unique")
        return self


class ConstraintViolation(_ContractModel):
    """Stable explanation for one rejected candidate or missing requirement."""

    code: ShortText
    requirement_id: ShortText
    candidate_id: Optional[ShortText] = None
    detail: Annotated[str, Field(max_length=240)] = ""


class ScoreComponent(_ContractModel):
    """One auditable contribution to a candidate's soft score."""

    code: ShortText
    value: int
    detail: Annotated[str, Field(max_length=240)] = ""


class CandidateScore(_ContractModel):
    """Explainable soft score without pretending unknown facts were observed."""

    candidate_id: ShortText
    total: int
    components: tuple[ScoreComponent, ...]
    unscored_codes: tuple[ShortText, ...] = ()


class GreedySelection(_ContractModel):
    requirement_id: ShortText
    candidate_id: ShortText
    score: CandidateScore


class GreedySolveResult(_ContractModel):
    """Feasible baseline selection or a stable, explainable failure."""

    status: Annotated[str, Field(pattern="^(feasible|infeasible)$")]
    selections: tuple[GreedySelection, ...] = ()
    violations: tuple[ConstraintViolation, ...] = ()
    total_cost_yuan: Optional[int] = None
    total_duration_minutes: int = Field(default=0, ge=0)
    total_distance_m: Optional[int] = None
