"""Durable business state for multi-turn planning and human approval."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Optional
from uuid import uuid4


SessionStatus = Literal["collecting", "planning", "reviewing", "confirmed", "closed"]
ChangeOperation = Literal[
    "clarify_request",
    "accept_plan",
    "replace_item",
    "full_replan",
    "adjust_time",
    "adjust_budget",
    "cancel_change",
]
ChangeStatus = Literal[
    "draft",
    "pending_confirmation",
    "confirmed",
    "executing",
    "waiting_input",
    "applied",
    "rejected",
    "failed",
    "cancelled",
]
MemoryPolicy = Literal[
    "turn_only",
    "session",
    "long_term_candidate",
    "long_term_confirmed",
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_identifier(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


@dataclass(slots=True)
class PlanningSession:
    session_id: str
    user_id: str
    status: SessionStatus
    original_request: dict[str, Any]
    confirmed_constraints: dict[str, Any] = field(default_factory=dict)
    locked_item_ids: list[str] = field(default_factory=list)
    avoid_poi_ids: list[str] = field(default_factory=list)
    pending_change_id: Optional[str] = None
    current_plan_id: Optional[str] = None
    current_plan_version_id: Optional[str] = None
    current_plan_version: int = 0
    conversation_summary: str = ""
    recent_messages: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PlanVersion:
    version_id: str
    session_id: str
    version_number: int
    plan_id: str
    plan: dict[str, Any]
    parent_version_id: Optional[str] = None
    change_type: str = "initial_plan"
    change_reason: str = ""
    run_id: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ChangeRequest:
    change_id: str
    session_id: str
    operation: ChangeOperation
    status: ChangeStatus
    base_plan_version_id: Optional[str] = None
    target_item_id: Optional[str] = None
    feedback_text: str = ""
    derived_constraints: dict[str, Any] = field(default_factory=dict)
    locked_item_ids: list[str] = field(default_factory=list)
    avoid_poi_ids: list[str] = field(default_factory=list)
    memory_policy: MemoryPolicy = "session"
    requires_confirmation: bool = True
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


ALLOWED_CHANGE_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"pending_confirmation", "cancelled"},
    "pending_confirmation": {"confirmed", "rejected", "cancelled"},
    "confirmed": {"executing", "cancelled"},
    "executing": {"applied", "failed"},
    "failed": {"confirmed", "cancelled"},
    "applied": set(),
    "rejected": set(),
    "cancelled": set(),
}


def validate_change_transition(current: str, target: str) -> None:
    if target not in ALLOWED_CHANGE_TRANSITIONS.get(current, set()):
        raise ValueError(f"invalid change status transition: {current} -> {target}")

