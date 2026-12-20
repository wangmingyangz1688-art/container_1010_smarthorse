"""Identity-safe diagnostics for the explicit live Repair canary probe."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Optional, Protocol

from app.services.run_trace import RunTrace, bind_run_trace

from .planner_repair import REPAIR_POLICY_VERSION, project_repair_artifacts
from .run_control import RunControlInterrupted, RunControlPolicy
from .run_state import (
    AgentRunState,
    GroundingArtifacts,
    PlanGenerationArtifacts,
    ValidationArtifacts,
)


SAFE_CATEGORIES = {"venue", "restaurant"}
SAFE_SEVERITIES = {"error", "warning", "info"}
SAFE_VALIDATION_CATEGORIES = {
    "budget",
    "composition",
    "copy_safety",
    "execution",
    "fallback",
    "geo",
    "hard_requirement",
    "scenario_match",
    "structure",
    "time",
}
CONTROLLED_SCENARIO = "controlled_missing_hard_requirement"


class RepairProbePlanner(Protocol):
    """Narrow Planner surface used only by the explicit probe."""

    def _validate_plan_rules(
        self,
        plan: dict[str, Any],
        request: dict[str, Any],
        parsed_intent: dict[str, Any],
    ) -> dict[str, Any]: ...

    def _run_repair_node(
        self,
        prepared: Any,
        intent_artifacts: Any,
        context_artifacts: Any,
        plan: dict[str, Any],
        validation_artifacts: ValidationArtifacts,
        *,
        request: dict[str, Any],
        run_state: Optional[AgentRunState] = None,
    ) -> Any: ...


@dataclass(frozen=True, slots=True)
class ControlledOmission:
    """One copied plan with exactly one required category removed."""

    plan: dict[str, Any]
    target_category: str
    removed_node_count: int


def _timeline_category(item: Any) -> Optional[str]:
    if not isinstance(item, dict):
        return None
    activity_type = str(item.get("activity_type") or "")
    if activity_type == "transport":
        return None
    return "restaurant" if activity_type == "eat" else "venue"


def timeline_category_counts(plan: Optional[dict[str, Any]]) -> dict[str, int]:
    """Count semantic timeline categories without exposing node contents."""

    if not isinstance(plan, dict):
        return {}
    return dict(
        sorted(
            Counter(
                category
                for category in (
                    _timeline_category(item)
                    for item in plan.get("timeline", [])
                )
                if category in SAFE_CATEGORIES
            ).items()
        )
    )


def project_validation_report(report: Any) -> dict[str, Any]:
    """Project only stable rule counts; never include issue messages."""

    if not isinstance(report, dict):
        return {
            "available": False,
            "passed": None,
            "issue_count": 0,
            "severity_counts": {},
            "category_counts": {},
            "hard_requirement_error_count": 0,
        }
    issues = [item for item in report.get("issues", []) if isinstance(item, dict)]
    severity_counts = Counter()
    category_counts = Counter()
    hard_requirement_error_count = 0
    for item in issues:
        severity = str(item.get("severity") or "")
        category = str(item.get("category") or "")
        safe_severity = severity if severity in SAFE_SEVERITIES else "other"
        safe_category = (
            category if category in SAFE_VALIDATION_CATEGORIES else "other"
        )
        severity_counts[safe_severity] += 1
        category_counts[safe_category] += 1
        if severity == "error" and category == "hard_requirement":
            hard_requirement_error_count += 1
    return {
        "available": True,
        "passed": bool(report.get("passed")),
        "issue_count": len(issues),
        "severity_counts": dict(sorted(severity_counts.items())),
        "category_counts": dict(sorted(category_counts.items())),
        "hard_requirement_error_count": hard_requirement_error_count,
    }


def project_natural_diagnostics(state: AgentRunState) -> dict[str, Any]:
    """Separate semantic nodes, grounded receipts, and rule diagnostics."""

    plan = state.grounding.plan if state.grounding is not None else None
    receipts = (
        state.grounding.provider_receipts
        if state.grounding is not None
        else ()
    )
    grounded_counts = dict(
        sorted(
            Counter(
                receipt.category
                for receipt in receipts
                if receipt.category in SAFE_CATEGORIES
            ).items()
        )
    )
    report = state.validation.quality_report if state.validation else None
    return {
        "timeline_category_counts": timeline_category_counts(plan),
        "grounded_receipt_category_counts": grounded_counts,
        "validation": project_validation_report(report),
    }


def build_controlled_omission(
    plan: dict[str, Any],
    parsed_intent: dict[str, Any],
) -> Optional[ControlledOmission]:
    """Remove one singly-required category from a deep-copied plan."""

    requirements = Counter(
        str(item.get("kind") or "")
        for item in parsed_intent.get("hard_trip_items", [])
        if isinstance(item, dict)
        and str(item.get("kind") or "") in SAFE_CATEGORIES
    )
    timeline_counts = timeline_category_counts(plan)
    target = next(
        (
            category
            for category in ("restaurant", "venue")
            if requirements.get(category) == 1
            and timeline_counts.get(category, 0) > 0
        ),
        None,
    )
    if target is None:
        return None

    copied = deepcopy(plan)
    timeline = copied.get("timeline")
    if not isinstance(timeline, list):
        return None
    retained = [item for item in timeline if _timeline_category(item) != target]
    removed_count = len(timeline) - len(retained)
    if removed_count <= 0:
        return None
    copied["timeline"] = retained
    return ControlledOmission(
        plan=copied,
        target_category=target,
        removed_node_count=removed_count,
    )


def _timing_projection(trace: RunTrace) -> dict[str, dict[str, Any]]:
    allowed = {
        "planner.repair",
        "planner.llm.repair",
        "planner.repair_grounding",
        "planner.repair_validator",
    }
    result: dict[str, dict[str, Any]] = {}
    for event in trace.snapshot():
        component = str(event.get("component") or "")
        if event.get("event") != "span_completed" or component not in allowed:
            continue
        item = result.setdefault(
            component,
            {"call_count": 0, "error_count": 0, "duration_ms": 0.0},
        )
        item["call_count"] += 1
        item["error_count"] += int(event.get("status") == "error")
        item["duration_ms"] += float(event.get("duration_ms") or 0.0)
    for item in result.values():
        item["duration_ms"] = round(item["duration_ms"], 3)
    return dict(sorted(result.items()))


def _skipped(reason_code: str) -> dict[str, Any]:
    return {
        "scenario": CONTROLLED_SCENARIO,
        "status": "skipped",
        "reason_code": reason_code,
        "deadline_scope": "isolated_probe",
        "natural_plan_unchanged": True,
        "precondition": project_validation_report(None),
        "repair": {},
        "timing": {},
    }


def run_controlled_repair_canary(
    planner: RepairProbePlanner,
    natural_state: AgentRunState,
    request: dict[str, Any],
    *,
    repair_enabled: bool,
    total_deadline_seconds: Optional[float],
) -> dict[str, Any]:
    """Run an isolated, explicitly synthetic live Repair attempt.

    The natural plan is copied and never replaced. This proves the real Repair
    call path, not organic production repair frequency or end-to-end latency.
    """

    if not repair_enabled:
        return _skipped("REPAIR_CANARY_DISABLED")
    if natural_state.status != "success":
        return _skipped("NATURAL_RUN_NOT_SUCCESSFUL")
    if (
        natural_state.prepared_input is None
        or natural_state.intent_artifacts is None
        or natural_state.planning_context is None
        or natural_state.grounding is None
    ):
        return _skipped("NATURAL_ARTIFACTS_UNAVAILABLE")

    natural_plan = natural_state.grounding.plan
    natural_snapshot = deepcopy(natural_plan)
    omission = build_controlled_omission(
        natural_plan,
        natural_state.intent_artifacts.parsed_intent,
    )
    if omission is None:
        return _skipped("CONTROLLED_OMISSION_UNAVAILABLE")

    try:
        before_report = planner._validate_plan_rules(
            omission.plan,
            request,
            natural_state.intent_artifacts.parsed_intent,
        )
    except Exception:
        result = _skipped("CONTROLLED_PRECONDITION_VALIDATION_FAILED")
        result.update(
            {
                "status": "failed",
                "target_category": omission.target_category,
                "removed_node_count": omission.removed_node_count,
                "natural_plan_unchanged": natural_plan == natural_snapshot,
            }
        )
        return result
    precondition = project_validation_report(before_report)
    if precondition["hard_requirement_error_count"] <= 0:
        result = _skipped("HARD_REQUIREMENT_PRECONDITION_NOT_DETECTED")
        result.update(
            {
                "target_category": omission.target_category,
                "removed_node_count": omission.removed_node_count,
                "natural_plan_unchanged": natural_plan == natural_snapshot,
                "precondition": precondition,
            }
        )
        return result

    trace = RunTrace(log_events=False)
    controlled_state = AgentRunState.create(
        run_id=trace.run_id,
        request=request,
        control_policy=RunControlPolicy(
            total_deadline_seconds=total_deadline_seconds,
        ),
    )
    controlled_state.mark_running()
    controlled_state.prepared_input = deepcopy(natural_state.prepared_input)
    controlled_state.intent_artifacts = deepcopy(natural_state.intent_artifacts)
    controlled_state.planning_context = deepcopy(natural_state.planning_context)
    controlled_state.plan_generation = PlanGenerationArtifacts(
        plan=deepcopy(omission.plan),
        source="agent_llm",
        grounding_required=True,
    )
    controlled_state.grounding = GroundingArtifacts(
        plan=deepcopy(omission.plan),
        strategy="agent_real_poi",
        provider_receipts=(),
    )
    controlled_state.validation = ValidationArtifacts(
        quality_report=deepcopy(before_report),
        llm_quality_report={"enabled": False},
    )
    controlled_state.completed_nodes.extend(
        [
            "intent_resolution",
            "context_collection",
            "plan_generation",
            "poi_grounding",
            "validation",
        ]
    )
    controlled_plan = omission.plan
    try:
        with bind_run_trace(trace):
            artifacts = planner._run_repair_node(
                controlled_state.prepared_input,
                controlled_state.intent_artifacts,
                controlled_state.planning_context,
                controlled_plan,
                controlled_state.validation,
                request=request,
                run_state=controlled_state,
            )
        controlled_state.mark_success(controlled_plan)
    except RunControlInterrupted:
        return {
            **_skipped("CONTROLLED_REPAIR_INTERRUPTED"),
            "status": "failed",
            "controlled_run_id": controlled_state.run_id,
            "target_category": omission.target_category,
            "removed_node_count": omission.removed_node_count,
            "natural_plan_unchanged": natural_plan == natural_snapshot,
            "precondition": precondition,
            "timing": _timing_projection(trace),
        }
    except Exception:
        return {
            **_skipped("CONTROLLED_REPAIR_PROBE_FAILED"),
            "status": "failed",
            "controlled_run_id": controlled_state.run_id,
            "target_category": omission.target_category,
            "removed_node_count": omission.removed_node_count,
            "natural_plan_unchanged": natural_plan == natural_snapshot,
            "precondition": precondition,
            "timing": _timing_projection(trace),
        }

    return {
        "scenario": CONTROLLED_SCENARIO,
        "status": "completed",
        "reason_code": None,
        "deadline_scope": "isolated_probe",
        "controlled_run_id": controlled_state.run_id,
        "policy_version": REPAIR_POLICY_VERSION,
        "target_category": omission.target_category,
        "removed_node_count": omission.removed_node_count,
        "natural_plan_unchanged": natural_plan == natural_snapshot,
        "precondition": precondition,
        "repair": project_repair_artifacts(artifacts),
        "completed_nodes": list(controlled_state.completed_nodes),
        "timing": _timing_projection(trace),
    }
