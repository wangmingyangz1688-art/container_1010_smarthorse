"""Feedback contexts stay separate from negotiation and cannot execute plan changes."""
from .memory_write_store import get_memory_write_store


def session_feedback(workflow, session_id, data):
    session = workflow.store.get_session(session_id)
    version = workflow.store.get_current_plan_version(session_id)
    store = get_memory_write_store()
    parent_id = data.get("parent_event_id")
    if parent_id:
        parent = store.event(parent_id,session.user_id,session_id)
        if parent["source"] not in {"feedback","feedback_reply"}:
            raise ValueError("只能补充地点反馈，不能绑定普通聊天事件")
        context = dict(parent["context"])
        scenario = parent["scenario"]
    else:
        if not version or data.get("plan_version_id") != version.version_id:
            raise ValueError("方案版本已变化，请刷新后评价当前地点")
        item = next((i for i in version.plan.get("timeline",[]) if i.get("item_id") == data.get("item_id") and i.get("activity_type") != "transport"),None)
        if not item:
            raise ValueError("请选择当前方案中的活动地点")
        scenario = (version.plan.get("scenario") or {}).get("primary", "unknown")
        context = {"item_id":item["item_id"],"plan_version_id":version.version_id,
                   "target_name":item.get("venue_name") or item.get("title"),
                   "target_type":"restaurant" if item.get("activity_type") == "eat" else "venue",
                   "attitude":data.get("attitude","comment"),"experience":"recommendation"}
    context["reuse"] = data.get("reuse","unspecified")
    result = store.record(user_id=session.user_id,session_id=session_id,source_key=data["request_id"],scenario=scenario,
                         source="feedback_reply" if parent_id else "feedback",text=data.get("message", ""),context=context,parent_id=parent_id)
    return {**result,"context":context,"invitation":"愿意的话，可以说说原因；跳过也没关系。"}


def capture_chat(workflow, session_id, message, request_id):
    session = workflow.store.get_session(session_id)
    version = workflow.store.get_current_plan_version(session_id)
    scenario = ((version.plan.get("scenario") or {}).get("primary") if version else None) or "unknown"
    return get_memory_write_store().record(user_id=session.user_id,session_id=session_id,source_key=request_id,
        scenario=scenario,source="chat",text=message,context={"plan_version_id":version.version_id if version else None})
