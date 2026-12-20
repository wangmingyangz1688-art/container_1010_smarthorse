"""Session-owned memory writes/review; no model or planning calls on feedback."""
from typing import Literal, Optional
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field
from .planning_workflow import call
from app.services.planning_workflow import PlanningWorkflow
from app.services.memory_feedback import session_feedback
from app.services.memory_write_store import get_memory_write_store

router = APIRouter(prefix="/activity/sessions", tags=["偏好记忆写入"])


class FeedbackWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1,max_length=100)
    item_id: Optional[str] = None
    plan_version_id: Optional[str] = None
    parent_event_id: Optional[str] = None
    attitude: Literal["like","dislike","comment"] = "comment"
    message: str = Field(default="",max_length=4000)
    reuse: Literal["unspecified","once"] = "unspecified"


class MemoryDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["confirm","reject","delete"]
    replace_ids: list[str] = Field(default_factory=list,max_length=8)


@router.post("/{session_id}/memory-feedback")
async def feedback(session_id: str, body: FeedbackWrite):
    return await call(session_feedback,PlanningWorkflow(),session_id,body.model_dump())


@router.get("/{session_id}/memory-feedback/{event_id}")
async def status(session_id: str, event_id: str):
    def read():
        session = PlanningWorkflow().store.get_session(session_id)
        return get_memory_write_store().event_status(event_id,session.user_id,session_id)
    return await call(read)


@router.get("/{session_id}/memories")
async def memories(session_id: str):
    def read():
        session = PlanningWorkflow().store.get_session(session_id)
        return {"preferences":get_memory_write_store().preferences(session.user_id)}
    return await call(read)


@router.post("/{session_id}/memories/{memory_id}/decision")
async def decision(session_id: str, memory_id: str, body: MemoryDecision):
    def update():
        session = PlanningWorkflow().store.get_session(session_id)
        return get_memory_write_store().decide(session.user_id,memory_id,body.action,body.replace_ids)
    return await call(update)
