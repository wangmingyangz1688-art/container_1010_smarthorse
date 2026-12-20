"""User-facing negotiation, previews and explicit approval endpoints."""
from __future__ import annotations

import asyncio
from typing import Optional, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.models.planning_session_schemas import ChangeRequestCreate
from app.models.schemas import ActivityRequest
from app.services.planning_session_store import (
    PlanningSessionNotFound, ChangeRequestNotFound, PlanVersionConflict,
)
from app.services.planning_workflow import PlanningWorkflow, plan_with_identity, validate_constraints
from app.models.planning_constraints import merge_constraints
from app.services.assistant_errors import AssistantModelError, log_failure

router = APIRouter(prefix="/activity/sessions", tags=["规划协商"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    selected_item_id: Optional[str] = None
    draft_request: Optional[ActivityRequest] = None
    request_id: Optional[str] = Field(default=None, max_length=100)


class ClarificationRequest(BaseModel):
    constraints: dict = Field(default_factory=dict)
    draft_request: Optional[ActivityRequest] = None
    feedback_text: str = Field(default="", max_length=2000)


class RouteInputRequest(BaseModel):
    model_config = {"extra": "forbid"}
    departure_policy: Optional[Literal["address", "omit"]] = None
    return_policy: Optional[Literal["address", "omit"]] = None
    departure_address: Optional[str] = Field(default=None, min_length=2, max_length=300)
    return_address: Optional[str] = Field(default=None, min_length=2, max_length=300)
    departure_mode: Optional[Literal["walking", "driving"]] = None
    return_mode: Optional[Literal["walking", "driving"]] = None


class FeedbackRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    item_id: Optional[str] = None


class LockRequest(BaseModel):
    item_ids: list[str]
    base_plan_version_id: str


async def call(operation, *args, **kwargs):
    try:
        return {"success": True, "data": await asyncio.to_thread(operation, *args, **kwargs)}
    except (PlanningSessionNotFound, ChangeRequestNotFound) as exc:
        raise HTTPException(404, "会话或修改不存在") from exc
    except PlanVersionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except AssistantModelError as exc:
        error_id = log_failure(exc, exc.code)
        raise HTTPException(503, {"code": exc.code, "message": str(exc),
                                  "retryable": exc.retryable, "error_id": error_id}) from exc
    except Exception as exc:
        error_id = log_failure(exc, "ASSISTANT_INTERNAL_ERROR")
        raise HTTPException(503, {"code": "ASSISTANT_INTERNAL_ERROR",
                                  "message": "协商处理发生内部错误，需求草稿和已有方案已保留。请联系管理员并提供错误编号：" + error_id,
                                  "retryable": False, "error_id": error_id}) from exc


@router.get("/{session_id}/state")
async def state(session_id: str):
    return await call(PlanningWorkflow().snapshot, session_id)


@router.post("/{session_id}/assistant")
async def assistant(session_id: str, request: ChatRequest):
    # Capture only user text; a memory failure must not break the existing dialogue.
    from app.services.memory_feedback import capture_chat
    try:
        await asyncio.to_thread(capture_chat, PlanningWorkflow(), session_id, request.message, request.request_id)
    except Exception:
        import logging
        logging.getLogger(__name__).warning("Chat memory capture deferred; planning remains available")
    return await call(PlanningWorkflow().chat, session_id, request.message, {
        "selected_item_id": request.selected_item_id,
        "draft_request": request.draft_request.model_dump(exclude_unset=True) if request.draft_request else None,
    })


@router.post("/{session_id}/clarification")
async def clarification(session_id: str, request: ClarificationRequest):
    def update():
        workflow = PlanningWorkflow()
        session = workflow.store.get_session(session_id)
        if session.current_plan_version_id:
            raise PlanVersionConflict("已有方案，请通过修改请求调整")
        # Only explicit confirmation persists the latest editable page draft.
        draft = request.draft_request.model_dump(exclude_unset=True) if request.draft_request else {}
        for key in ("user_id", "session_id"):
            draft.pop(key, None)
        constraints = merge_constraints(session.confirmed_constraints, draft, validate_constraints(request.constraints))
        if request.feedback_text:
            workflow.store.append_messages(session_id, [{"role": "user", "content": request.feedback_text}])
            constraints["message"] = draft.get("message", session.original_request.get("message", "")) + "\n用户补充：" + request.feedback_text
        workflow.store.update_session_context(session_id, confirmed_constraints=constraints)
        return {"confirmed_constraints": constraints}
    return await call(update)


@router.post("/{session_id}/feedback")
async def feedback(session_id: str, request: FeedbackRequest):
    def remember():
        workflow = PlanningWorkflow()
        session = workflow.store.get_session(session_id)
        version = workflow.store.get_current_plan_version(session_id)
        target = next((i for i in (version.plan.get("timeline", []) if version else [])
                       if i.get("item_id") == request.item_id), None)
        if request.item_id and not target:
            raise ValueError("反馈的目标站点不存在")
        name = (target or {}).get("venue_name", "")
        workflow.store.append_messages(session.session_id, [{"role": "user", "content": f"关于{name}的反馈：{request.message}"}])
        return {"recorded": True}
    return await call(remember)


@router.post("/{session_id}/locks")
async def locks(session_id: str, request: LockRequest):
    def update():
        workflow = PlanningWorkflow()
        version = workflow.store.get_current_plan_version(session_id)
        if not version or request.base_plan_version_id != version.version_id:
            raise PlanVersionConflict("方案已更新，请刷新后操作")
        valid = {i["item_id"] for i in version.plan.get("timeline", []) if i.get("activity_type") != "transport"}
        if not set(request.item_ids) <= valid:
            raise ValueError("锁定列表包含未知站点")
        session = workflow.store.get_session(session_id)
        if session.pending_change_id:
            raise PlanVersionConflict("请先完成或取消待处理修改，再调整锁定站点")
        workflow.store.update_session_context(session_id, locked_item_ids=request.item_ids)
        return workflow.snapshot(session_id)
    return await call(update)


@router.post("/{session_id}/proposals")
async def propose(session_id: str, request: ChangeRequestCreate):
    return await call(PlanningWorkflow().propose, session_id, request.model_dump())


@router.get("/{session_id}/changes/{change_id}")
async def change(session_id: str, change_id: str):
    return await call(PlanningWorkflow().change_snapshot, session_id, change_id)


@router.post("/{session_id}/changes/{change_id}/execute", status_code=202)
async def execute(session_id: str, change_id: str):
    return await call(PlanningWorkflow().start, session_id, change_id)


@router.post("/{session_id}/changes/{change_id}/route-input", status_code=202)
async def route_input(session_id: str, change_id: str, request: RouteInputRequest):
    def resume():
        workflow = PlanningWorkflow()
        workflow.change_snapshot(session_id, change_id)
        choices = request.model_dump(exclude_none=True)
        if not choices:
            raise ValueError("请先选择交通方式或补充地点")
        workflow.store.supply_route_input(change_id, choices)
        return workflow.start(session_id, change_id)
    return await call(resume)


@router.post("/{session_id}/changes/{change_id}/apply")
async def apply(session_id: str, change_id: str):
    def commit():
        workflow = PlanningWorkflow()
        workflow.change_snapshot(session_id, change_id)
        version_id = workflow.store.commit_change(change_id)
        return {"plan": plan_with_identity(workflow.store.get_plan_version(version_id)), "state": workflow.snapshot(session_id)}
    return await call(commit)


@router.post("/{session_id}/changes/{change_id}/cancel")
async def cancel(session_id: str, change_id: str):
    def stop():
        workflow = PlanningWorkflow()
        workflow.change_snapshot(session_id, change_id)
        workflow.store.cancel_workflow(change_id)
        return workflow.snapshot(session_id)
    return await call(stop)
