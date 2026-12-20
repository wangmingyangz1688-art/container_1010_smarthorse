"""Role-specific context projections for planning agents and HITL flows."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, Optional

from app.domain.planning_session import ChangeRequest, PlanVersion, PlanningSession
from app.models.requirement_snapshot import make_requirement_snapshot


ContextRole = Literal[
    "assistant",
    "initial_planner",
    "item_replacement",
    "validation",
    "memory",
]


@dataclass(frozen=True, slots=True)
class BuiltContext:
    role: ContextRole
    session_id: str
    plan_version_id: Optional[str]
    payload: dict[str, Any]


class PlanningContextBuilder:
    """Build the minimum explicit context needed by one responsibility.

    This class deliberately does not own conversation history. Durable facts
    come from ``PlanningSession``; every call produces a fresh projection.
    """

    @staticmethod
    def _session_facts(session: PlanningSession) -> dict[str, Any]:
        return {
            "session_id": session.session_id,
            "user_id": session.user_id,
            "status": session.status,
            "original_request": deepcopy(session.original_request),
            "requirement_snapshot": make_requirement_snapshot(session.original_request, session.confirmed_constraints),
            "confirmed_constraints": deepcopy(session.confirmed_constraints),
            "locked_item_ids": list(session.locked_item_ids),
            "avoid_poi_ids": list(session.avoid_poi_ids),
        }

    @staticmethod
    def _plan_summary(plan: dict[str, Any]) -> dict[str, Any]:
        return {
            "plan_id": plan.get("plan_id"),
            "city": plan.get("city"),
            "district": plan.get("district"),
            "date": plan.get("date"),
            "start_time": plan.get("start_time"),
            "end_time": plan.get("end_time"),
            "budget": deepcopy(plan.get("budget")),
            "timeline": [
                {
                    "item_id": item.get("item_id"),
                    "order": item.get("order"),
                    "activity_type": item.get("activity_type"),
                    "title": item.get("title"),
                    "venue_name": item.get("venue_name"),
                    "poi_id": item.get("poi_id"),
                    "brief_reason": str(item.get("description") or item.get("reason") or "")[:500],
                    "tags": deepcopy(item.get("tags") or []),
                    "requirement_match_status": item.get("requirement_match_status"),
                    "start_time": item.get("start_time"),
                    "end_time": item.get("end_time"),
                }
                for item in plan.get("timeline", [])
                if isinstance(item, dict)
            ],
        }

    def for_assistant(
        self,
        session: PlanningSession,
        *,
        current_version: Optional[PlanVersion] = None,
        pending_change: Optional[ChangeRequest] = None,
        ui_context: Optional[dict[str, Any]] = None,
        memory_context: Optional[dict[str, Any]] = None,
    ) -> BuiltContext:
        payload = {
            "session": self._session_facts(session),
            "conversation": {
                "summary": session.conversation_summary,
                "recent_messages": deepcopy(session.recent_messages[-12:]),
            },
            "current_plan": (
                self._plan_summary(current_version.plan)
                if current_version is not None
                else None
            ),
            "pending_change": (
                deepcopy(pending_change.to_dict())
                if pending_change is not None
                else None
            ),
            "ui_context": deepcopy(ui_context or {}),
            "memory_context": deepcopy(memory_context or {}),
        }
        return BuiltContext(
            role="assistant",
            session_id=session.session_id,
            plan_version_id=(current_version.version_id if current_version else None),
            payload=payload,
        )

    def for_initial_planner(
        self,
        session: PlanningSession,
        *,
        request: Optional[dict[str, Any]] = None,
        memory_context: Optional[dict[str, Any]] = None,
    ) -> BuiltContext:
        return BuiltContext(
            role="initial_planner",
            session_id=session.session_id,
            plan_version_id=None,
            payload={
                "session": self._session_facts(session),
                "request": deepcopy(request or session.original_request),
                "requirement_snapshot": deepcopy((request or {}).get("requirement_snapshot") or
                    make_requirement_snapshot(session.original_request, session.confirmed_constraints)),
                "conversation": {
                    "summary": "",
                    # Negotiation history contains examples and unaccepted drafts.
                    # The planner consumes only the confirmed request/snapshot.
                    "recent_messages": [],
                },
                "memory_context": deepcopy(memory_context or {}),
            },
        )

    def for_item_replacement(
        self,
        session: PlanningSession,
        current_version: PlanVersion,
        change: ChangeRequest,
        *,
        tool_evidence: Optional[dict[str, Any]] = None,
    ) -> BuiltContext:
        timeline = current_version.plan.get("timeline", [])
        target_index = next(
            (
                index
                for index, item in enumerate(timeline)
                if isinstance(item, dict)
                and item.get("item_id") == change.target_item_id
            ),
            None,
        )
        target = timeline[target_index] if target_index is not None else None
        neighbors = []
        if target_index is not None:
            neighbors = [
                deepcopy(timeline[index])
                for index in (target_index - 1, target_index + 1)
                if 0 <= index < len(timeline) and isinstance(timeline[index], dict)
            ]
        return BuiltContext(
            role="item_replacement",
            session_id=session.session_id,
            plan_version_id=current_version.version_id,
            payload={
                "session": self._session_facts(session),
                "change": deepcopy(change.to_dict()),
                "target_item": deepcopy(target),
                "conversation": {"summary": session.conversation_summary, "recent_messages": deepcopy(session.recent_messages[-8:])},
                "adjacent_items": neighbors,
                "adjacent_activity_items": ([
                    deepcopy(next((timeline[i] for i in indexes if isinstance(timeline[i], dict) and timeline[i].get("activity_type") != "transport"), None))
                    for indexes in (range(target_index - 1, -1, -1), range(target_index + 1, len(timeline)))
                ] if target_index is not None else []),
                "locked_item_ids": list(
                    dict.fromkeys(session.locked_item_ids + change.locked_item_ids)
                ),
                "tool_evidence": deepcopy(tool_evidence or {}),
            },
        )

    def for_validation(
        self,
        session: PlanningSession,
        version: PlanVersion,
        *,
        change: Optional[ChangeRequest] = None,
        evidence: Optional[dict[str, Any]] = None,
    ) -> BuiltContext:
        return BuiltContext(
            role="validation",
            session_id=session.session_id,
            plan_version_id=version.version_id,
            payload={
                "confirmed_constraints": deepcopy(session.confirmed_constraints),
                "plan": deepcopy(version.plan),
                "change_scope": deepcopy(change.to_dict()) if change else None,
                "evidence": deepcopy(evidence or {}),
            },
        )

    def for_memory(
        self,
        session: PlanningSession,
        change: ChangeRequest,
    ) -> BuiltContext:
        return BuiltContext(
            role="memory",
            session_id=session.session_id,
            plan_version_id=change.base_plan_version_id,
            payload={
                "user_id": session.user_id,
                "feedback_text": change.feedback_text,
                "derived_constraints": deepcopy(change.derived_constraints),
                "memory_policy": change.memory_policy,
                "operation": change.operation,
            },
        )
