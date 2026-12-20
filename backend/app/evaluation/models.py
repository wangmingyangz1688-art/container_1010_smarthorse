"""Versioned schemas for evaluation cases, fixtures, and results."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..models.schemas import ActivityRequest


ExecutionMode = Literal["fast", "agent"]
RunStatus = Literal["success", "degraded", "error"]
ActivityType = Literal["transport", "play", "eat", "extra"]


class EvalActivityRequest(ActivityRequest):
    model_config = ConfigDict(extra="forbid")


class EvalExpected(BaseModel):
    expected_status: RunStatus = "success"
    required_keywords: List[str] = Field(default_factory=list)
    required_activity_types: List[ActivityType] = Field(default_factory=list)
    max_budget: Optional[float] = Field(default=None, ge=0)
    min_grounded_poi_ratio: float = Field(default=0.5, ge=0, le=1)
    require_timeline_feasible: bool = False
    require_validator_pass: bool = False

    @field_validator("required_activity_types")
    @classmethod
    def validate_required_activity_types(
        cls,
        value: List[ActivityType],
    ) -> List[ActivityType]:
        if len(value) != len(set(value)):
            raise ValueError("required_activity_types must not contain duplicates")
        return value


class EvalCase(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    case_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{2,63}$")
    description: str = ""
    tags: List[str] = Field(default_factory=list)
    fixture_id: str
    modes: List[ExecutionMode] = Field(default_factory=lambda: ["fast", "agent"])
    request: EvalActivityRequest
    expected: EvalExpected = Field(default_factory=EvalExpected)

    @field_validator("modes")
    @classmethod
    def validate_modes(cls, value: List[ExecutionMode]) -> List[ExecutionMode]:
        if not value:
            raise ValueError("modes must not be empty")
        if len(value) != len(set(value)):
            raise ValueError("modes must not contain duplicates")
        return value


class EvalSuite(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    suite_id: str
    cases: List[EvalCase]

    @model_validator(mode="after")
    def validate_case_ids(self) -> "EvalSuite":
        case_ids = [case.case_id for case in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("case_id values must be unique")
        return self


class PlanningContextFixture(BaseModel):
    venue_results: str = ""
    restaurant_results: str = ""
    weather_response: str = "[]"
    availability_info: Dict[str, Any] = Field(default_factory=dict)
    poi_candidates: Dict[str, List[Dict[str, Any]]] = Field(default_factory=dict)
    fast_candidate_quality: Dict[str, Any] = Field(default_factory=dict)


class SearchScopeFixture(BaseModel):
    city: str = ""
    district: str = ""


class ToolReplayEntry(BaseModel):
    tool_name: str
    arguments: Dict[str, Any]
    result: Any


class EvalFixture(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    fixture_id: str
    contexts: Dict[ExecutionMode, PlanningContextFixture]
    search_scope: SearchScopeFixture = Field(default_factory=SearchScopeFixture)
    tool_responses: List[ToolReplayEntry] = Field(default_factory=list)
    memory_context: Dict[str, Any] = Field(default_factory=dict)


class FixtureBundle(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    fixtures: List[EvalFixture]

    @model_validator(mode="after")
    def validate_fixture_ids(self) -> "FixtureBundle":
        fixture_ids = [fixture.fixture_id for fixture in self.fixtures]
        if len(fixture_ids) != len(set(fixture_ids)):
            raise ValueError("fixture_id values must be unique")
        return self


class EvalRunResult(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str
    case_id: str
    mode: ExecutionMode
    repetition: int = Field(ge=1)
    case_tags: List[str] = Field(default_factory=list)
    status: RunStatus
    plan_id: Optional[str] = None
    error_code: Optional[str] = None
    duration_ms: float = Field(ge=0)
    metrics: Dict[str, Any]
    replay: Dict[str, Any]
    observability: Dict[str, Any] = Field(default_factory=dict)
    constraint_shadow: Dict[str, Any] = Field(default_factory=dict)
    trace: List[Dict[str, Any]]
    plan: Optional[Dict[str, Any]] = None


class EvalReport(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    suite_id: str
    generated_at: str
    results: List[EvalRunResult]
    aggregates: Dict[ExecutionMode, Dict[str, Any]]
    case_stability: Dict[ExecutionMode, Dict[str, Any]] = Field(
        default_factory=dict
    )
    limitations: List[str] = Field(default_factory=list)
