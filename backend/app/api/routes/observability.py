"""只读 Trace 观测接口。

设计边界：

- 全部为 GET，不提供任何写入、删除或触发规划的入口；
- 默认关闭（``TRACE_VIEWER_ENABLED=false``），关闭时返回 404；
- 令牌只走 ``X-Trace-Viewer-Token`` Header，URL 不携带任何凭证；
- 出口再执行一次字段白名单，不只依赖上游脱敏；
- ``/viewer`` 能力位无需令牌，只返回一个布尔值，供前端决定是否显示入口。
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Query

from ...config import get_settings
from ...services.trace_registry import get_trace_store
from ...services.trace_viewer_access import (
    TraceViewerAccessError,
    authorize_trace_viewer_access,
)

router = APIRouter(prefix="/observability", tags=["Trace 观测"])

# 出口白名单：事件字段与 metadata 字段各一份，避免上游未来新增字段
# 自动出现在只读接口上。
_RESPONSE_EVENT_FIELDS = (
    "sequence",
    "timestamp",
    "elapsed_ms",
    "event",
    "component",
    "status",
    "error_code",
    "duration_ms",
)
_RESPONSE_METADATA_ALLOWLIST = frozenset(
    {
        "active_node",
        "attempt",
        "candidate_count",
        "completed_nodes",
        "error_category",
        "error_codes",
        "event_type",
        "evidence_status",
        "execution_mode",
        "grounded_count",
        "invalid_coordinates_count",
        "issue_count",
        "kind",
        "llm_quality_enabled",
        "mapping_issue_codes",
        "mode",
        "node",
        "node_index",
        "node_total",
        "observed_retries",
        "operation",
        "outcome",
        "parent_span_id",
        "parsed_count",
        "passed",
        "percent",
        "policy_version",
        "provider",
        "reason_code",
        "requirement_count",
        "retryable",
        "score",
        "scope",
        "selection_comparison_code",
        "selection_count",
        "selection_matches",
        "skipped_nodes",
        "solve_status",
        "source_counts",
        "span_id",
        "step",
        "strategy",
        "timeout_seconds",
        "tool_error_code",
        "tool_error_detail",
        "total",
        "transport",
        "violation_codes",
        "warning_count",
    }
)


_TERMINAL_EVENT_NAMES = frozenset({"run_started", "run_completed", "run_finalized"})


def require_trace_viewer_access(
    x_trace_viewer_token: Optional[str] = Header(
        default=None,
        alias="X-Trace-Viewer-Token",
    ),
) -> None:
    settings = get_settings()
    try:
        authorize_trace_viewer_access(
            enabled=settings.trace_viewer_enabled,
            expected_token=settings.trace_viewer_token,
            provided_token=x_trace_viewer_token,
        )
    except TraceViewerAccessError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _project_metadata(metadata: Any) -> Dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    return {
        key: value
        for key, value in metadata.items()
        if key in _RESPONSE_METADATA_ALLOWLIST
    }


def _project_event(event: dict) -> dict:
    projected = {key: event.get(key) for key in _RESPONSE_EVENT_FIELDS}
    projected["metadata"] = _project_metadata(event.get("metadata"))
    return projected


def _project_run(run: dict) -> dict:
    return {
        "run_id": run.get("run_id", ""),
        "started_at": run.get("started_at", ""),
        "execution_mode": run.get("execution_mode", ""),
        "status": run.get("status", ""),
        "final_event": run.get("final_event", ""),
        "error_code": run.get("error_code", ""),
        "plan_id": run.get("plan_id", ""),
        "event_count": run.get("event_count", 0),
        "error_count": run.get("error_count", 0),
        "duration_ms": run.get("duration_ms"),
        "completed_nodes": list(run.get("completed_nodes") or []),
        # 归档只影响默认列表，运行本身仍可被按 run_id 读取
        "archived": bool(run.get("archived")),
    }


@router.get(
    "/viewer",
    summary="Trace 查看器能力位",
    description="只返回一个布尔值，供前端决定是否显示 Trace 入口，不泄漏运行数据。",
)
async def viewer_capability() -> dict:
    settings = get_settings()
    return {
        "enabled": bool(settings.trace_viewer_enabled),
        "privacy_contract": "identity_free_scalars_only",
    }


@router.get(
    "/runs",
    summary="列出最近的运行摘要",
    description="按开始时间倒序返回脱敏的运行摘要；需要 X-Trace-Viewer-Token。",
)
async def list_runs(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    include_archived: bool = Query(
        False,
        description="是否连同已归档（超出保留上限）的运行一起返回",
    ),
    x_trace_viewer_token: Optional[str] = Header(
        default=None,
        alias="X-Trace-Viewer-Token",
    ),
) -> dict:
    require_trace_viewer_access(x_trace_viewer_token)
    store = get_trace_store()
    runs = store.list_runs(
        limit=limit,
        offset=offset,
        include_archived=include_archived,
    )
    return {
        "runs": [_project_run(run) for run in runs],
        "dropped_event_count": store.dropped_event_count,
        "privacy_contract": "identity_free_scalars_only",
    }


@router.get(
    "/runs/{run_id}",
    summary="读取一次运行的完整事件",
    description="返回该 run 的脱敏事件序列与已算好的结构摘要；需要 X-Trace-Viewer-Token。",
)
async def get_run(
    run_id: str,
    x_trace_viewer_token: Optional[str] = Header(
        default=None,
        alias="X-Trace-Viewer-Token",
    ),
) -> dict:
    require_trace_viewer_access(x_trace_viewer_token)
    payload = get_trace_store().get_run(run_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    events = [_project_event(event) for event in payload.get("events", [])]
    return {
        "run": _project_run(payload),
        "events": events,
        "derived": build_derived(payload, events),
        "privacy_contract": "identity_free_scalars_only",
    }


@router.get(
    "/runs/{run_id}/events",
    summary="增量读取事件",
    description="只返回 sequence 大于 after_seq 的事件，供前端轮询；需要 X-Trace-Viewer-Token。",
)
async def get_run_events(
    run_id: str,
    after_seq: int = Query(0, ge=0),
    x_trace_viewer_token: Optional[str] = Header(
        default=None,
        alias="X-Trace-Viewer-Token",
    ),
) -> dict:
    require_trace_viewer_access(x_trace_viewer_token)
    store = get_trace_store()
    if store.get_run(run_id) is None:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    events = store.get_events_after(run_id, after_sequence=after_seq)
    return {"events": [_project_event(event) for event in events]}


def build_derived(payload: dict, events: List[dict]) -> Dict[str, Any]:
    """在服务端算一次语义，避免前端再实现一套"什么算错误"。"""
    error_codes: Dict[str, int] = {}
    error_details: Dict[str, int] = {}
    by_provider: Dict[str, Dict[str, int]] = {}
    failed_durations: List[float] = []
    node_timeline: List[dict] = []
    started_spans: Dict[str, dict] = {}
    open_spans: List[str] = []

    for event in events:
        metadata = event.get("metadata") or {}
        name = event.get("event")
        # 终态事件描述运行结局，不重复计入错误直方图，
        # 否则一次失败会被数成两次。
        if (
            event.get("status") in {"error", "degraded"}
            and name not in _TERMINAL_EVENT_NAMES
        ):
            code = event.get("error_code") or "UNCLASSIFIED"
            error_codes[code] = error_codes.get(code, 0) + 1
            detail = metadata.get("tool_error_detail")
            if isinstance(detail, str) and detail:
                error_details[detail] = error_details.get(detail, 0) + 1
            if isinstance(event.get("duration_ms"), (int, float)):
                failed_durations.append(float(event["duration_ms"]))
            provider = metadata.get("provider")
            operation = metadata.get("operation")
            if isinstance(provider, str) and provider:
                bucket = by_provider.setdefault(provider, {})
                key = str(operation or "unknown")
                bucket[key] = bucket.get(key, 0) + 1
        if name == "span_started":
            span_id = metadata.get("span_id")
            if isinstance(span_id, str):
                started_spans[span_id] = event
                open_spans.append(span_id)
        elif name == "span_completed":
            span_id = metadata.get("span_id")
            if isinstance(span_id, str) and span_id in started_spans:
                started_spans.pop(span_id, None)
                if span_id in open_spans:
                    open_spans.remove(span_id)
        elif name in {"node_started", "node_completed", "node_rejected"}:
            node_timeline.append(
                {
                    "event": name,
                    "node": metadata.get("node"),
                    "elapsed_ms": event.get("elapsed_ms"),
                    "status": event.get("status"),
                    "error_code": event.get("error_code", ""),
                }
            )

    dangling = [
        {
            "span_id": span_id,
            "component": started_spans[span_id].get("component", ""),
        }
        for span_id in open_spans
    ]
    return {
        "error_code_histogram": error_codes,
        # 安全子分类：把 TOOL_UNAVAILABLE 细化为具体原因，不改变对外错误码
        "error_detail_histogram": error_details,
        "failed_provider_operations": by_provider,
        "failed_call_count": len(failed_durations),
        "average_failed_duration_ms": (
            round(sum(failed_durations) / len(failed_durations), 3)
            if failed_durations
            else None
        ),
        "node_timeline": node_timeline,
        "dangling_spans": dangling,
        "retryable_failure_count": sum(
            1
            for event in events
            if event.get("status") in {"error", "degraded"}
            and (event.get("metadata") or {}).get("retryable") is True
        ),
        "observed_retry_count": sum(
            int((event.get("metadata") or {}).get("observed_retries") or 0)
            for event in events
        ),
    }
