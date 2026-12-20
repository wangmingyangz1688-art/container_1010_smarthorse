"""Planning-session API used by the future conversational HITL assistant."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ...models.planning_session_schemas import (
    ChangeRequestCreate,
    ChangeTransitionRequest,
    PlanningSessionCreate,
    PlanningSessionUpdate,
    PlanningSessionResponse,
    PlanVersionCreate,
)
from ...services.planning_session_store import (
    ChangeRequestNotFound,
    PlanVersionConflict,
    PlanningSessionNotFound,
    get_planning_session_store,
)


router = APIRouter(prefix="/activity/sessions", tags=["规划会话"])


def _not_found(exc: Exception) -> HTTPException:
    return HTTPException(status_code=404, detail=str(exc))


@router.post("", response_model=PlanningSessionResponse, status_code=201)
async def create_planning_session(request: PlanningSessionCreate):
    session = get_planning_session_store().create_session(
        user_id=request.user_id,
        original_request=request.original_request,
        confirmed_constraints=request.confirmed_constraints,
    )
    return PlanningSessionResponse(data=session.to_dict())


@router.get("/{session_id}", response_model=PlanningSessionResponse)
async def get_planning_session(session_id: str):
    store = get_planning_session_store()
    try:
        session = store.get_session(session_id)
        current = store.get_current_plan_version(session_id)
    except PlanningSessionNotFound as exc:
        raise _not_found(exc) from exc
    return PlanningSessionResponse(
        data={
            "session": session.to_dict(),
            "current_plan_version": current.to_dict() if current else None,
        }
    )
@router.patch("/{session_id}", response_model=PlanningSessionResponse)
async def update_planning_session(
    session_id: str,
    request: PlanningSessionUpdate,
):
    try:
        session = get_planning_session_store().update_session_context(
            session_id,
            status=request.status,
            confirmed_constraints=request.confirmed_constraints,
            locked_item_ids=request.locked_item_ids,
            avoid_poi_ids=request.avoid_poi_ids,
            conversation_summary=request.conversation_summary,
            recent_messages=request.recent_messages,
        )
    except PlanningSessionNotFound as exc:
        raise _not_found(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return PlanningSessionResponse(data=session.to_dict())




@router.get("/{session_id}/versions", response_model=PlanningSessionResponse)
async def list_plan_versions(session_id: str):
    try:
        versions = get_planning_session_store().list_plan_versions(session_id)
    except PlanningSessionNotFound as exc:
        raise _not_found(exc) from exc
    return PlanningSessionResponse(data={"versions": [item.to_dict() for item in versions]})


@router.post(
    "/{session_id}/versions",
    response_model=PlanningSessionResponse,
    status_code=201,
)
async def append_plan_version(session_id: str, request: PlanVersionCreate):
    try:
        version = get_planning_session_store().append_plan_version(
            session_id=session_id,
            plan=request.plan,
            parent_version_id=request.parent_version_id,
            expected_current_version_id=request.expected_current_version_id,
            change_type=request.change_type,
            change_reason=request.change_reason,
            run_id=request.run_id,
        )
    except PlanningSessionNotFound as exc:
        raise _not_found(exc) from exc
    except PlanVersionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return PlanningSessionResponse(data=version.to_dict())


@router.post(
    "/{session_id}/changes",
    response_model=PlanningSessionResponse,
    status_code=201,
)
async def create_change_request(session_id: str, request: ChangeRequestCreate):
    try:
        change = get_planning_session_store().create_change_request(
            session_id=session_id,
            operation=request.operation,
            base_plan_version_id=request.base_plan_version_id,
            target_item_id=request.target_item_id,
            feedback_text=request.feedback_text,
            derived_constraints=request.derived_constraints,
            locked_item_ids=request.locked_item_ids,
            avoid_poi_ids=request.avoid_poi_ids,
            memory_policy=request.memory_policy,
            requires_confirmation=request.requires_confirmation,
        )
    except PlanningSessionNotFound as exc:
        raise _not_found(exc) from exc
    except PlanVersionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return PlanningSessionResponse(data=change.to_dict())


@router.post(
    "/{session_id}/changes/{change_id}/transition",
    response_model=PlanningSessionResponse,
)
async def transition_change_request(
    session_id: str,
    change_id: str,
    request: ChangeTransitionRequest,
):
    store = get_planning_session_store()
    try:
        current = store.get_change_request(change_id)
        if current.session_id != session_id:
            raise ChangeRequestNotFound(change_id)
        change = store.transition_change(change_id, request.status)
    except ChangeRequestNotFound as exc:
        raise _not_found(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return PlanningSessionResponse(data=change.to_dict())
