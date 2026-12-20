"""Request-scoped structured trace utilities."""

from __future__ import annotations

import json
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Callable, Dict, Iterator, Optional, TypeVar


_SENSITIVE_KEY_PARTS = (
    "api_key",
    "authorization",
    "contact",
    "cookie",
    "message",
    "password",
    "phone",
    "prompt",
    "secret",
    "token",
)
_SAFE_TOKEN_COUNT_KEYS = {
    "completion_tokens",
    "prompt_tokens",
    "token_count",
    "total_tokens",
}

_T = TypeVar("_T")

# 终态事件名：标识一次运行的结束，也是查看器推导运行状态的锚点。
# 与 trace_registry 的 STORED_EVENT_NAMES 保持一致（此处不反向依赖注册表）。
RUN_SUMMARY_EVENT = "run_finalized"
_CURRENT_RUN_TRACE: ContextVar[Optional["RunTrace"]] = ContextVar(
    "smart_horse_run_trace",
    default=None,
)
_CURRENT_SPAN_ID: ContextVar[Optional[str]] = ContextVar(
    "smart_horse_span_id",
    default=None,
)


def create_run_id() -> str:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return f"run_{timestamp}_{uuid.uuid4().hex[:8]}"


def _sanitize_value(value: Any, depth: int = 0) -> Any:
    if depth >= 4:
        return "[TRUNCATED]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:200]
    if isinstance(value, dict):
        sanitized: Dict[str, Any] = {}
        for raw_key, raw_value in value.items():
            key = str(raw_key)
            lowered = key.lower()
            if lowered in _SAFE_TOKEN_COUNT_KEYS and (
                raw_value is None or isinstance(raw_value, (int, float))
            ):
                sanitized[key] = raw_value
            elif any(part in lowered for part in _SENSITIVE_KEY_PARTS):
                sanitized[key] = "[REDACTED]"
            else:
                sanitized[key] = _sanitize_value(raw_value, depth + 1)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, depth + 1) for item in value[:50]]
    return str(value)[:200]


class RunTrace:
    """Collect ordered events for one request or evaluation attempt.

    ``event_sink`` 为可选的外部出口，由调用方显式注入。评测、probe 等
    批量 Trace 不注入 sink，因此不会被观测查看器捕获。
    """

    def __init__(
        self,
        run_id: Optional[str] = None,
        *,
        log_events: bool = True,
        event_sink: Optional[Callable[[dict], Any]] = None,
    ):
        self.run_id = run_id or create_run_id()
        self.log_events = log_events
        self.event_sink = event_sink
        self._events: list[dict] = []
        self._lock = threading.Lock()
        self._started_at = time.perf_counter()

    def emit(
        self,
        event: str,
        component: str,
        *,
        status: str = "ok",
        plan_id: Optional[str] = None,
        error_code: Optional[str] = None,
        duration_ms: Optional[float] = None,
        metadata: Optional[dict] = None,
    ) -> dict:
        with self._lock:
            trace_event = {
                "run_id": self.run_id,
                "sequence": len(self._events) + 1,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "elapsed_ms": round((time.perf_counter() - self._started_at) * 1000, 3),
                "event": str(event),
                "component": str(component),
                "status": str(status),
            }
            if plan_id:
                trace_event["plan_id"] = str(plan_id)
            if error_code:
                trace_event["error_code"] = str(error_code)
            if duration_ms is not None:
                trace_event["duration_ms"] = round(float(duration_ms), 3)
            if metadata:
                trace_event["metadata"] = _sanitize_value(metadata)
            self._events.append(trace_event)

        if self.log_events:
            print(f"[TRACE] {json.dumps(trace_event, ensure_ascii=False, sort_keys=True)}")
        if self.event_sink is not None:
            try:
                self.event_sink(deepcopy(trace_event))
            except Exception:
                # 观测出口不得影响规划：sink 故障只放弃该事件。
                pass
        return deepcopy(trace_event)

    def snapshot(self) -> list[dict]:
        with self._lock:
            return deepcopy(self._events)

    @contextmanager
    def span(
        self,
        component: str,
        *,
        kind: str = "node",
        metadata: Optional[dict] = None,
    ) -> Iterator[dict]:
        """Record one timed operation without changing its exception semantics."""
        span_id = f"span_{uuid.uuid4().hex[:12]}"
        parent_span_id = (
            _CURRENT_SPAN_ID.get()
            if _CURRENT_RUN_TRACE.get() is self
            else None
        )
        base_metadata = {
            **(metadata or {}),
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "kind": kind,
        }
        self.emit("span_started", component, metadata=base_metadata)
        trace_token = _CURRENT_RUN_TRACE.set(self)
        span_token = _CURRENT_SPAN_ID.set(span_id)
        started_at = time.perf_counter()
        details: dict = {}
        try:
            yield details
        except Exception as exc:
            error_code = getattr(exc, "error_code", type(exc).__name__)
            self.emit(
                "span_completed",
                component,
                status="error",
                error_code=error_code,
                duration_ms=(time.perf_counter() - started_at) * 1000,
                metadata={
                    **base_metadata,
                    **details,
                    "span_id": span_id,
                    "parent_span_id": parent_span_id,
                    "kind": kind,
                },
            )
            raise
        else:
            # 调用方可以在 with 块内把显式失败写进 details（例如工具适配器把
            # ToolResult 的 error_code 回填），异常语义不变但 span 如实记为失败。
            declared_error = details.get("error_code")
            declared_error_code = (
                str(declared_error).strip() if declared_error is not None else ""
            )
            self.emit(
                "span_completed",
                component,
                status="error" if declared_error_code else "ok",
                error_code=declared_error_code or None,
                duration_ms=(time.perf_counter() - started_at) * 1000,
                metadata={
                    **base_metadata,
                    **details,
                    "span_id": span_id,
                    "parent_span_id": parent_span_id,
                    "kind": kind,
                },
            )
        finally:
            _CURRENT_SPAN_ID.reset(span_token)
            _CURRENT_RUN_TRACE.reset(trace_token)

    def observability_summary(self) -> dict:
        """Aggregate completed spans while preserving unknown usage as null."""
        spans = [
            event
            for event in self.snapshot()
            if event.get("event") == "span_completed"
        ]

        def summarize(kind: str) -> dict:
            items = [
                event
                for event in spans
                if event.get("metadata", {}).get("kind") == kind
            ]
            usage_items = [
                event
                for event in items
                if event.get("metadata", {}).get("usage_reported") is True
            ]
            all_usage_reported = bool(items) and len(usage_items) == len(items)
            total_tokens = (
                sum(
                    int(event.get("metadata", {}).get("total_tokens") or 0)
                    for event in usage_items
                )
                if all_usage_reported
                else None
            )
            cost_items = [
                event
                for event in items
                if event.get("metadata", {}).get("estimated_cost") is not None
            ]
            estimated_cost = (
                round(
                    sum(
                        float(event["metadata"]["estimated_cost"])
                        for event in cost_items
                    ),
                    8,
                )
                if items and len(cost_items) == len(items)
                else None
            )
            components: dict[str, dict] = {}
            for event in items:
                component = str(event.get("component", "unknown"))
                aggregate = components.setdefault(
                    component,
                    {"call_count": 0, "error_count": 0, "duration_ms": 0.0},
                )
                aggregate["call_count"] += 1
                aggregate["error_count"] += event.get("status") == "error"
                aggregate["duration_ms"] += float(event.get("duration_ms", 0.0))
            for aggregate in components.values():
                aggregate["duration_ms"] = round(aggregate["duration_ms"], 3)
            return {
                "call_count": len(items),
                "error_count": sum(
                    event.get("status") == "error" for event in items
                ),
                "duration_ms": round(
                    sum(float(event.get("duration_ms", 0.0)) for event in items),
                    3,
                ),
                "usage_reported_calls": len(usage_items),
                "usage_coverage": (
                    round(len(usage_items) / len(items), 4) if items else None
                ),
                "token_count": total_tokens,
                "estimated_cost": estimated_cost,
                "components": components,
            }

        summaries = {
            kind: summarize(kind)
            for kind in ("node", "llm", "tool")
        }
        summaries["observed_retry_count"] = sum(
            int(event.get("metadata", {}).get("observed_retries") or 0)
            for event in spans
        )
        return summaries

    def summary(self) -> dict:
        with self._lock:
            last_event = self._events[-1] if self._events else {}
            return {
                "run_id": self.run_id,
                "event_count": len(self._events),
                "elapsed_ms": round((time.perf_counter() - self._started_at) * 1000, 3),
                "last_event": last_event.get("event", ""),
                "status": last_event.get("status", "unknown"),
            }

    def finalize(self, status: Optional[str] = None) -> dict:
        """收尾一次运行：先发终态事件，再交给 sink 落成一行摘要。

        终态事件是必须的：查看器的运行状态从事件推导，若只写摘要行，
        历史运行会永远停在 running。两个出口都不写入用户消息或地点身份。
        """
        events = self.snapshot()
        anchor = events[-1] if events else {}
        resolved_status = status or _final_status_of(events)
        self.emit(
            RUN_SUMMARY_EVENT,
            "trace.finalize",
            status=resolved_status,
            error_code=_first_error_code(events) or None,
            plan_id=_first_plan_id(events) or None,
            metadata={
                "execution_mode": _mode_of_events(events),
                "completed_nodes": _completed_nodes_of_events(events),
            },
        )
        events = self.snapshot()
        anchor = events[-1] if events else anchor
        summary = {
            "kind": "run_summary",
            "run_id": self.run_id,
            "started_at": events[0].get("timestamp", "") if events else "",
            "execution_mode": _mode_of_events(events),
            "status": resolved_status,
            "final_event": anchor.get("event", ""),
            "error_code": _first_error_code(events),
            "plan_id": _first_plan_id(events),
            "event_count": len(events),
            "error_count": sum(
                1 for event in events if event.get("status") in {"error", "degraded"}
            ),
            "duration_ms": round(
                (time.perf_counter() - self._started_at) * 1000, 3
            ),
            "completed_nodes": _completed_nodes_of_events(events),
        }
        if self.event_sink is not None:
            try:
                self.event_sink(summary)
            except Exception:
                pass
        return summary


def _mode_of_events(events: list[dict]) -> str:
    for event in events:
        metadata = event.get("metadata")
        if isinstance(metadata, dict):
            mode = metadata.get("execution_mode")
            if isinstance(mode, str) and mode:
                return mode
    return ""


def _completed_nodes_of_events(events: list[dict]) -> list[str]:
    completed: list[str] = []
    for event in events:
        if event.get("event") != "node_completed":
            continue
        metadata = event.get("metadata")
        node = metadata.get("node") if isinstance(metadata, dict) else None
        if isinstance(node, str) and node and node not in completed:
            completed.append(node)
    return completed


def _first_error_code(events: list[dict]) -> str:
    for event in reversed(events):
        code = event.get("error_code")
        if isinstance(code, str) and code:
            return code
    return ""


def _first_plan_id(events: list[dict]) -> str:
    for event in reversed(events):
        plan_id = event.get("plan_id")
        if isinstance(plan_id, str) and plan_id:
            return plan_id
    return ""


def _final_status_of(events: list[dict]) -> str:
    for event in reversed(events):
        name = event.get("event")
        status = event.get("status")
        if name == "run_exception" or status == "error":
            return "error"
        if name == "run_control_stopped":
            return "degraded"
        if name == "run_finalized":
            return str(status or "success")
        if name == "run_completed":
            return "degraded" if status == "degraded" else "success"
    return "unknown"


def get_current_run_trace() -> Optional[RunTrace]:
    return _CURRENT_RUN_TRACE.get()


@contextmanager
def bind_run_trace(trace: RunTrace) -> Iterator[RunTrace]:
    trace_token = _CURRENT_RUN_TRACE.set(trace)
    span_token = _CURRENT_SPAN_ID.set(None)
    try:
        yield trace
    finally:
        _CURRENT_SPAN_ID.reset(span_token)
        _CURRENT_RUN_TRACE.reset(trace_token)


@contextmanager
def observed_span(
    component: str,
    *,
    kind: str = "node",
    metadata: Optional[dict] = None,
) -> Iterator[dict]:
    trace = get_current_run_trace()
    if trace is None:
        yield {}
        return
    with trace.span(component, kind=kind, metadata=metadata) as details:
        yield details


def propagate_run_trace(callback: Callable[..., _T]) -> Callable[..., _T]:
    """Capture the active run/span for manually-created worker threads."""
    trace = _CURRENT_RUN_TRACE.get()
    parent_span_id = _CURRENT_SPAN_ID.get()

    @wraps(callback)
    def wrapped(*args: Any, **kwargs: Any) -> _T:
        if trace is None:
            return callback(*args, **kwargs)
        trace_token = _CURRENT_RUN_TRACE.set(trace)
        span_token = _CURRENT_SPAN_ID.set(parent_span_id)
        try:
            return callback(*args, **kwargs)
        finally:
            _CURRENT_SPAN_ID.reset(span_token)
            _CURRENT_RUN_TRACE.reset(trace_token)

    return wrapped
