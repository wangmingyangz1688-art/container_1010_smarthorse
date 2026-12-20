"""HTTP contracts for planning sessions and human-approved changes."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator


ChangeOperation = Literal[
    "clarify_request",
    "accept_plan",
    "replace_item",
    "full_replan",
    "adjust_time",
    "adjust_budget",
    "cancel_change",
]
MemoryPolicy = Literal[
    "turn_only",
    "session",
    "long_term_candidate",
    "long_term_confirmed",
]
ChangeTransition = Literal[
    "pending_confirmation",
    "confirmed",
    "executing",
    "applied",
    "rejected",
    "failed",
    "cancelled",
]
SessionStatus = Literal["collecting", "planning", "reviewing", "confirmed", "closed"]



class PlanningSessionCreate(BaseModel):
    user_id: str = Field(default="demo_user", min_length=1, max_length=128)
    original_request: dict[str, Any] = Field(default_factory=dict)
    confirmed_constraints: dict[str, Any] = Field(default_factory=dict)

class PlanningSessionUpdate(BaseModel):
    status: Optional[SessionStatus] = None
    confirmed_constraints: Optional[dict[str, Any]] = None
    locked_item_ids: Optional[list[str]] = None
    avoid_poi_ids: Optional[list[str]] = None
    conversation_summary: Optional[str] = Field(default=None, max_length=8000)
    recent_messages: Optional[list[dict[str, Any]]] = None



class PlanVersionCreate(BaseModel):
    plan: dict[str, Any]
    parent_version_id: Optional[str] = None
    expected_current_version_id: Optional[str] = None
    change_type: str = Field(default="initial_plan", max_length=64)
    change_reason: str = Field(default="", max_length=2000)
    run_id: Optional[str] = None


class ChangeRequestCreate(BaseModel):
    operation: ChangeOperation
    base_plan_version_id: Optional[str] = None
    target_item_id: Optional[str] = None
    feedback_text: str = Field(default="", max_length=4000)
    derived_constraints: dict[str, Any] = Field(default_factory=dict)
    locked_item_ids: list[str] = Field(default_factory=list)
    avoid_poi_ids: list[str] = Field(default_factory=list)
    memory_policy: MemoryPolicy = "session"
    requires_confirmation: bool = True

    @field_validator("target_item_id")
    @classmethod
    def normalize_target_item_id(cls, value: Optional[str]) -> Optional[str]:
        normalized = (value or "").strip()
        return normalized or None


class ChangeTransitionRequest(BaseModel):
    status: ChangeTransition


class PlanningSessionResponse(BaseModel):
    success: bool = True
    data: dict[str, Any]

