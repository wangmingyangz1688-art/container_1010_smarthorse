"""Typed request-scoped state for one activity-planning run."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import time
from typing import Any, Callable, Dict, List, Literal, Optional

from app.domain.grounding_evidence import GroundingPlaceReceipt
from app.domain.planning_problem import GreedySolveResult, PlanningProblem
from app.domain.route_draft import SelectionRouteDraft
from app.domain.route_evidence import RouteEvidenceBundle
from app.domain.route_quality import RouteQualityComparison

from .constraint_shadow_attribution import SelectionAttribution
from .constraint_shadow_comparison import SelectionComparison
from .run_control import (
    MonotonicClock,
    RunControl,
    RunControlPolicy,
    RunControlSnapshot,
)


ExecutionMode = Literal["fast", "agent"]
PlanGenerationSource = Literal["deterministic_fast", "agent_llm"]
GroundingStrategy = Literal["agent_real_poi"]
PlannerNodeName = Literal[
    "intent_resolution",
    "context_collection",
    "plan_generation",
    "poi_grounding",
    "validation",
    "repair",
]
RunLifecycleStatus = Literal[
    "created",
    "running",
    "success",
    "degraded",
    "error",
]

_TERMINAL_STATUSES = {"success", "degraded", "error"}

# 观测钩子由调用方（PlannerHarness）注入，只接收身份自由的状态投影事件。
# 未注入时状态机行为与历史版本完全一致。
StateObserver = Callable[[Dict[str, Any]], None]


@dataclass(slots=True)
class PreparedPlanningInput:
    """Normalized request facts consumed by Planner nodes."""

    safe_message: str
    city: str
    district: str
    date: str
    start_time: str
    duration_hours: int
    group_type_hint: str
    group_info_hint: Dict[str, Any]
    planning_mode: str
    execution_mode: ExecutionMode
    home_location: Optional[Dict[str, Any]]
    user_id: str
    location_resolved: Dict[str, Any]
    time_intent: Dict[str, Any]


@dataclass(slots=True)
class IntentArtifacts:
    """Typed outer contract produced by the intent-resolution node."""

    parsed_intent: Dict[str, Any]
    scenario: Dict[str, Any]
    memory_context: Dict[str, Any]


@dataclass(slots=True)
class PlanningContextArtifacts:
    """Typed outer contract produced by the context-collection node."""

    venue_results: Any
    restaurant_results: Any
    weather_response: Any
    availability_info: Dict[str, Any]
    poi_candidates: Dict[str, List[Dict[str, Any]]]
    fast_candidate_quality: Dict[str, Any]
    poi_candidate_evidence: Dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class PlanGenerationArtifacts:
    """Typed contract produced before optional post-generation grounding."""

    plan: Dict[str, Any]
    source: PlanGenerationSource
    grounding_required: bool


@dataclass(slots=True)
class GroundingArtifacts:
    """Typed contract produced by the agent-only real-POI grounding node."""

    plan: Dict[str, Any]
    strategy: GroundingStrategy
    provider_receipts: tuple[GroundingPlaceReceipt, ...] = ()


@dataclass(slots=True)
class ValidationArtifacts:
    """Typed contract produced by the existing validate-only node."""

    quality_report: Dict[str, Any]
    llm_quality_report: Dict[str, Any]


RepairStatus = Literal["accepted", "rejected", "skipped", "failed"]


@dataclass(slots=True)
class RepairArtifacts:
    """Identity-free result of one bounded Agent-only repair decision."""

    status: RepairStatus
    policy_version: str
    reason_code: str
    attempt_count: int
    repairable_issue_count: int
    before_error_count: int = 0
    after_error_count: int = 0
    remaining_repairable_issue_count: int = 0


ConstraintShadowStatus = Literal["evaluated", "skipped", "failed"]


@dataclass(frozen=True, slots=True)
class CandidateAdmissionSummary:
    """Identity-free readiness counts for one candidate category."""

    category: str
    candidate_count: int
    grounded_count: int
    missing_provider_id_count: int
    generic_name_count: int
    invalid_coordinates_count: int


@dataclass(frozen=True, slots=True)
class RequirementAdmissionSummary:
    """Identity-free candidate coverage for one ordered requirement."""

    order: int
    category: str
    matching_candidate_count: int
    grounded_matching_candidate_count: int


@dataclass(slots=True)
class ConstraintShadowArtifacts:
    """Request-local result of the non-authoritative planning baseline."""

    status: ConstraintShadowStatus
    policy_version: str
    reason_code: Optional[str] = None
    problem: Optional[PlanningProblem] = None
    solve_result: Optional[GreedySolveResult] = None
    production_candidate_ids: tuple[str, ...] = ()
    selection_matches: Optional[bool] = None
    selection_comparison: Optional[SelectionComparison] = None
    selection_attribution: Optional[SelectionAttribution] = None
    mapping_issue_codes: tuple[str, ...] = ()
    candidate_admission: tuple[CandidateAdmissionSummary, ...] = ()
    requirement_admission: tuple[RequirementAdmissionSummary, ...] = ()
    production_route_draft: Optional[SelectionRouteDraft] = None
    shadow_route_draft: Optional[SelectionRouteDraft] = None
    route_evidence: Optional[RouteEvidenceBundle] = None
    route_quality: Optional[RouteQualityComparison] = None


def resolve_execution_mode(request: dict[str, Any]) -> ExecutionMode:
    """Resolve the effective mode with the Planner's existing compatibility rule."""
    planning_mode = request.get("planning_mode", "detailed")
    default_mode: ExecutionMode = (
        "fast" if planning_mode == "nearby_quick" else "agent"
    )
    requested_mode = request.get("execution_mode")
    if requested_mode in ("fast", "agent"):
        return requested_mode
    return default_mode


@dataclass(slots=True)
class AgentRunState:
    """Minimal typed state owned by one request, never by the shared Planner."""

    run_id: str
    request_snapshot: Dict[str, Any]
    requested_execution_mode: Optional[str]
    effective_execution_mode: ExecutionMode
    control: RunControl = field(default_factory=RunControl, repr=False)
    status: RunLifecycleStatus = "created"
    result: Optional[Dict[str, Any]] = None
    error_code: Optional[str] = None
    prepared_input: Optional[PreparedPlanningInput] = None
    intent_artifacts: Optional[IntentArtifacts] = None
    planning_context: Optional[PlanningContextArtifacts] = None
    plan_generation: Optional[PlanGenerationArtifacts] = None
    grounding: Optional[GroundingArtifacts] = None
    validation: Optional[ValidationArtifacts] = None
    repair: Optional[RepairArtifacts] = None
    constraint_shadow: Optional[ConstraintShadowArtifacts] = None
    active_node: Optional[PlannerNodeName] = None
    completed_nodes: List[PlannerNodeName] = field(default_factory=list)
    observer: Optional[StateObserver] = field(default=None, repr=False)

    @classmethod
    def create(
        cls,
        *,
        run_id: str,
        request: dict[str, Any],
        control_policy: Optional[RunControlPolicy] = None,
        monotonic_clock: MonotonicClock = time.monotonic,
    ) -> "AgentRunState":
        if not run_id:
            raise ValueError("run_id must not be empty")
        requested_mode = request.get("execution_mode")
        return cls(
            run_id=run_id,
            request_snapshot=deepcopy(request),
            requested_execution_mode=(
                str(requested_mode) if requested_mode is not None else None
            ),
            effective_execution_mode=resolve_execution_mode(request),
            control=RunControl(
                policy=control_policy,
                monotonic_clock=monotonic_clock,
            ),
        )

    @property
    def is_terminal(self) -> bool:
        return self.status in _TERMINAL_STATUSES

    def set_observer(self, observer: Optional[StateObserver]) -> None:
        """Attachment point for the injected observability hook."""
        self.observer = observer

    def _notify(self, event: dict[str, Any]) -> None:
        """观测不得影响状态机：钩子故障只放弃该事件。"""
        observer = self.observer
        if observer is None:
            return
        try:
            observer(event)
        except Exception:
            pass

    @property
    def control_snapshot(self) -> RunControlSnapshot:
        return self.control.snapshot()

    def request_cancel(self, reason: str) -> bool:
        return self.control.request_cancel(reason)

    def checkpoint(self, node: Optional[PlannerNodeName] = None) -> None:
        self.control.checkpoint(node)

    def remaining_seconds(self) -> Optional[float]:
        return self.control.remaining_seconds()

    def mark_running(self) -> None:
        self._require_status("created")
        self.status = "running"
        self._notify(
            {
                "event": "run_state_changed",
                "component": "run_state",
                "metadata": {
                    "execution_mode": self.effective_execution_mode,
                    "status": "running",
                },
            }
        )

    def mark_success(self, result: dict[str, Any]) -> None:
        self._finish("success", result=result)

    def mark_degraded(
        self,
        result: dict[str, Any],
        *,
        error_code: str,
    ) -> None:
        if not error_code:
            raise ValueError("degraded state requires an error_code")
        self._finish("degraded", result=result, error_code=error_code)

    def mark_error(self, *, error_code: str) -> None:
        if not error_code:
            raise ValueError("error state requires an error_code")
        self._finish("error", error_code=error_code)

    def mark_node_started(self, node: PlannerNodeName) -> None:
        self._require_status("running")
        if self.active_node is not None:
            self._reject_node(node, "NODE_ALREADY_ACTIVE")
            raise RuntimeError(
                f"cannot start node {node}: node {self.active_node} is active"
            )
        if node in self.completed_nodes:
            self._reject_node(node, "NODE_ALREADY_COMPLETED")
            raise RuntimeError(f"cannot restart completed node {node}")
        if (
            node in {"poi_grounding", "repair"}
            and self.effective_execution_mode != "agent"
        ):
            self._reject_node(node, "NODE_MODE_NOT_SUPPORTED")
            raise RuntimeError(f"{node} is only valid for agent mode")
        missing_dependencies = [
            dependency
            for dependency in self._node_dependencies(node)
            if dependency not in self.completed_nodes
        ]
        if missing_dependencies:
            self._reject_node(node, "NODE_DEPENDENCY_MISSING")
            raise RuntimeError(
                f"cannot start node {node}: missing dependencies "
                f"{missing_dependencies}"
            )
        self.active_node = node
        self._notify(
            {
                "event": "node_started",
                "component": "run_state",
                "metadata": {
                    "node": node,
                    "execution_mode": self.effective_execution_mode,
                    "node_index": len(self.completed_nodes) + 1,
                    "node_total": self._node_total(),
                },
            }
        )

    def mark_node_completed(self, node: PlannerNodeName) -> None:
        self._require_status("running")
        if self.active_node != node:
            raise RuntimeError(
                f"cannot complete node {node}: active node is {self.active_node}"
            )
        self.completed_nodes.append(node)
        self.active_node = None
        self._notify(
            {
                "event": "node_completed",
                "component": "run_state",
                "metadata": {
                    "node": node,
                    "execution_mode": self.effective_execution_mode,
                    "node_index": len(self.completed_nodes),
                    "completed_nodes": list(self.completed_nodes),
                },
            }
        )

    def _node_total(self) -> int:
        """本次运行实际会走的节点数（agent 含 grounding，repair 另行判定）。"""
        return 5 if self.effective_execution_mode == "agent" else 4

    def _reject_node(self, node: PlannerNodeName, reason_code: str) -> None:
        """被拒绝的状态转换同样必须可见，否则并发/顺序问题无法排查。"""
        self._notify(
            {
                "event": "node_rejected",
                "component": "run_state",
                "status": "error",
                "error_code": reason_code,
                "metadata": {
                    "node": node,
                    "execution_mode": self.effective_execution_mode,
                    "reason_code": reason_code,
                    "status": self.status,
                },
            }
        )

    def _node_dependencies(self, node: PlannerNodeName) -> List[PlannerNodeName]:
        dependencies: Dict[PlannerNodeName, List[PlannerNodeName]] = {
            "intent_resolution": [],
            "context_collection": ["intent_resolution"],
            "plan_generation": ["context_collection"],
            "poi_grounding": ["plan_generation"],
            "validation": (
                ["plan_generation", "poi_grounding"]
                if self.effective_execution_mode == "agent"
                else ["plan_generation"]
            ),
            "repair": ["validation"],
        }
        return dependencies[node]

    def _finish(
        self,
        status: Literal["success", "degraded", "error"],
        *,
        result: Optional[dict[str, Any]] = None,
        error_code: Optional[str] = None,
    ) -> None:
        self._require_status("running")
        self.status = status
        self.result = result
        self.error_code = error_code
        self._notify(
            {
                "event": "run_state_changed",
                "component": "run_state",
                "status": status,
                "error_code": error_code,
                "metadata": {
                    "status": status,
                    "execution_mode": self.effective_execution_mode,
                    "completed_nodes": list(self.completed_nodes),
                    "active_node": self.active_node,
                },
            }
        )

    def _require_status(self, expected: RunLifecycleStatus) -> None:
        if self.status != expected:
            raise RuntimeError(
                f"invalid AgentRunState transition: expected {expected}, "
                f"found {self.status}"
            )
