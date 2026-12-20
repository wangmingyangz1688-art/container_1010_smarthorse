"""A thin lifecycle harness around the existing activity Planner."""

from __future__ import annotations

from typing import Any, Callable, Optional

from .run_control import RunControlInterrupted, RunControlSnapshot
from ..domain.plan_identity import ensure_timeline_item_ids
from .run_state import AgentRunState
from ..services.plan_outcome import DEGRADED_ERROR_CODE, is_degraded_plan
from ..services.run_trace import get_current_run_trace


ProgressCallback = Callable[[dict], None]


class PlannerHarness:
    """Track one run's lifecycle without changing Planner behavior."""

    def __init__(self, planner: Any):
        self._planner = planner

    def run(
        self,
        state: AgentRunState,
        request: dict,
        progress_callback: Optional[ProgressCallback] = None,
    ) -> Any:
        self._bind_trace_observer(state)
        state.mark_running()
        run_planner = self._execution_planner()
        try:
            result = (
                run_planner.plan_activity(
                    request,
                    progress_callback,
                    run_state=state,
                )
                if progress_callback is not None
                else run_planner.plan_activity(request, run_state=state)
            )
        except Exception as exc:
            state.mark_error(error_code=type(exc).__name__)
            raise

        control_snapshot = self._refresh_control(state)
        if not isinstance(result, dict):
            state.mark_error(error_code="INVALID_PLAN_RESULT")
            return result
        ensure_timeline_item_ids(result)
        from ..services.memory_read import POLICY, finalize_memory
        if (result.get("memory_context") or {}).get("policy_version") == POLICY:
            result["memory_context"] = finalize_memory(result["memory_context"], result)
        if control_snapshot.stop_requested:
            self._emit_control_stopped(state, control_snapshot)
            state.mark_degraded(
                result,
                error_code=(
                    control_snapshot.error_code or DEGRADED_ERROR_CODE
                ),
            )
            return result
        if is_degraded_plan(result):
            state.mark_degraded(result, error_code=DEGRADED_ERROR_CODE)
        else:
            state.mark_success(result)
        return result

    def _execution_planner(self) -> Any:
        """Fork only planners that expose the execution-isolation contract."""

        factory = getattr(self._planner, "new_execution_planner", None)
        if callable(factory):
            return factory()
        return self._planner

    def _bind_trace_observer(self, state: AgentRunState) -> None:
        """把状态机的每次转换送进当前绑定的 Trace。

        事件仍然是非 span 事件族，因此不改变 observability_summary() 的
        node/llm/tool 计数口径；只投影身份自由的状态标量。
        """
        trace = get_current_run_trace()
        if trace is None:
            return

        def observer(event: dict) -> None:
            metadata = event.get("metadata") or {}
            trace.emit(
                event.get("event", "run_state_changed"),
                event.get("component", "run_state"),
                status=event.get("status", "ok"),
                error_code=event.get("error_code"),
                metadata=metadata,
            )

        state.set_observer(observer)

    @staticmethod
    def _refresh_control(state: AgentRunState) -> RunControlSnapshot:
        """Materialize a deadline reached just before terminal classification."""
        try:
            state.checkpoint(state.active_node)
        except RunControlInterrupted:
            pass
        return state.control_snapshot

    @staticmethod
    def _emit_control_stopped(
        state: AgentRunState,
        snapshot: RunControlSnapshot,
    ) -> None:
        trace = get_current_run_trace()
        if trace is None:
            return
        trace.emit(
            "run_control_stopped",
            "planner.control",
            status="degraded",
            error_code=snapshot.error_code,
            metadata={
                "active_node": state.active_node,
                "completed_nodes": list(state.completed_nodes),
                "execution_mode": state.effective_execution_mode,
                "reason": snapshot.reason,
                "deadline_seconds": (
                    state.control.policy.total_deadline_seconds
                ),
            },
        )
