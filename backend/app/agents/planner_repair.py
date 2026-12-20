"""Bounded, fail-closed policy helpers for Agent plan repair canaries."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional, Protocol

from app.domain.grounding_evidence import GroundingPlaceReceipt

from ..services.run_trace import get_current_run_trace
from .planner_repair_patch import (
    PATCH_SCHEMA_VERSION,
    apply_repair_patch,
    combine_receipts,
    merge_grounded_patch_node,
    normalize_repair_patch,
    safe_plan_for_patch,
    target_only_intent,
)
from .run_control import RunControlInterrupted
from .run_state import (
    AgentRunState,
    ConstraintShadowArtifacts,
    GroundingArtifacts,
    IntentArtifacts,
    PlanningContextArtifacts,
    PreparedPlanningInput,
    RepairArtifacts,
    ValidationArtifacts,
)


REPAIR_POLICY_VERSION = "agent-hard-requirement-patch-v2"
REPAIRABLE_CATEGORY = "hard_requirement"

REPAIR_AGENT_PROMPT = """你是活动方案最小补丁生成器，只为一个明确缺失的硬需求提出一个新节点。

约束：
1. 只输出 target_kind、target_keyword、node 三个顶层字段的 JSON 对象。
2. target_kind/target_keyword 必须原样复制 required_trip_items 中一个确实缺失的项目。
3. node 只能描述一个新增节点，不得返回完整方案、完整 timeline 或 executable_actions。
4. 餐饮节点必须使用 activity_type=eat，活动节点必须使用 activity_type=play。
5. node 必须包含 title、start_time、end_time、activity_type。
6. 不得输出 POI ID、商户地址、坐标、价格、库存或预约成功状态；真实地点由系统 Grounding。
7. 不得修改或复制原方案中已经存在的节点。
"""


@dataclass(frozen=True, slots=True)
class RepairDecision:
    """Identity-free decision derived from one rule-validator report."""

    should_attempt: bool
    repairable_issue_count: int
    error_count: int
    error_categories: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RepairAcceptance:
    """Fail-closed acceptance result for one repaired proposal."""

    accepted: bool
    reason_code: str
    before_error_count: int
    after_error_count: int
    remaining_repairable_issue_count: int


ObservedOperation = Callable[[str, Callable[[], Any]], Any]
AgentObserved = Callable[..., str]
ConstraintShadowEvaluator = Callable[..., ConstraintShadowArtifacts]


class PlannerRepairHost(Protocol):
    """Host operations needed by the isolated repair runtime."""

    def _new_repair_agent(self) -> Any: ...

    def _lock_agent_plan_to_real_pois(
        self,
        plan: dict,
        request: dict,
        parsed_intent: dict,
        *,
        receipt_sink: Any = None,
    ) -> None: ...

    def _validate_plan_rules(
        self,
        plan: dict,
        request: dict,
        parsed_intent: dict,
    ) -> dict: ...


@dataclass(frozen=True, slots=True)
class PlannerRepairServices:
    """Injected callbacks keep the repair runtime request-stateless."""

    run_observed_operation: ObservedOperation
    run_agent_observed: AgentObserved
    safe_parse_json: Callable[[str], Optional[dict]]
    run_constraint_shadow: ConstraintShadowEvaluator
    min_remaining_seconds: float


class PlannerRepairRuntime:
    """One-attempt Agent repair orchestration, isolated from main nodes."""

    __slots__ = ("_host", "_services")

    def __init__(
        self,
        host: PlannerRepairHost,
        *,
        services: PlannerRepairServices,
    ) -> None:
        self._host = host
        self._services = services

    def run(
        self,
        prepared: PreparedPlanningInput,
        intent_artifacts: IntentArtifacts,
        context_artifacts: PlanningContextArtifacts,
        plan: dict,
        validation_artifacts: ValidationArtifacts,
        *,
        request: dict,
        run_state: Optional[AgentRunState] = None,
    ) -> RepairArtifacts:
        """Attempt exactly one fail-closed Agent repair."""

        if prepared.execution_mode != "agent":
            raise RuntimeError("repair is only valid for agent mode")
        if run_state is not None:
            run_state.checkpoint("repair")
            run_state.mark_node_started("repair")

        decision = decide_repair(validation_artifacts.quality_report)
        if not decision.should_attempt:
            return self._finish(
                RepairArtifacts(
                    status="skipped",
                    policy_version=REPAIR_POLICY_VERSION,
                    reason_code="NO_REPAIRABLE_ISSUES",
                    attempt_count=0,
                    repairable_issue_count=0,
                ),
                prepared=prepared,
                run_state=run_state,
            )

        remaining_seconds = (
            run_state.remaining_seconds() if run_state is not None else None
        )
        if (
            remaining_seconds is not None
            and remaining_seconds < self._services.min_remaining_seconds
        ):
            return self._finish(
                RepairArtifacts(
                    status="skipped",
                    policy_version=REPAIR_POLICY_VERSION,
                    reason_code="INSUFFICIENT_DEADLINE_BUDGET",
                    attempt_count=0,
                    repairable_issue_count=decision.repairable_issue_count,
                    before_error_count=decision.error_count,
                ),
                prepared=prepared,
                run_state=run_state,
            )

        original_plan = deepcopy(plan)
        try:
            query = build_repair_query(
                plan=original_plan,
                parsed_intent=intent_artifacts.parsed_intent,
            )
            response = self._services.run_observed_operation(
                "planner.repair",
                lambda: self._services.run_agent_observed(
                    self._host._new_repair_agent(),
                    query,
                    component="planner.llm.repair",
                    purpose="hard_requirement_repair",
                ),
            )
            if run_state is not None:
                run_state.checkpoint("repair")
            try:
                patch = normalize_repair_patch(
                    self._services.safe_parse_json(str(response)),
                    parsed_intent=intent_artifacts.parsed_intent,
                )
                applied = apply_repair_patch(
                    original_plan,
                    patch,
                    parsed_intent=intent_artifacts.parsed_intent,
                )
            except (TypeError, ValueError):
                return self._finish(
                    RepairArtifacts(
                        status="failed",
                        policy_version=REPAIR_POLICY_VERSION,
                        reason_code="REPAIR_PATCH_INVALID",
                        attempt_count=1,
                        repairable_issue_count=decision.repairable_issue_count,
                        before_error_count=decision.error_count,
                    ),
                    prepared=prepared,
                    run_state=run_state,
                )

            receipts: list[GroundingPlaceReceipt] = []
            patch_plan = {"timeline": [deepcopy(patch.node)]}
            self._services.run_observed_operation(
                "planner.repair_grounding",
                lambda: self._host._lock_agent_plan_to_real_pois(
                    patch_plan,
                    request,
                    target_only_intent(
                        intent_artifacts.parsed_intent,
                        patch,
                    ),
                    receipt_sink=receipts.append,
                ),
            )
            grounded_timeline = patch_plan.get("timeline")
            if not isinstance(grounded_timeline, list) or len(grounded_timeline) != 1:
                raise ValueError("repair grounding must preserve one patch node")
            candidate = merge_grounded_patch_node(
                applied,
                grounded_timeline[0],
            )
            _merge_patch_lock_report(candidate, patch_plan)
            after_report = self._services.run_observed_operation(
                "planner.repair_validator",
                lambda: self._host._validate_plan_rules(
                    candidate,
                    request,
                    intent_artifacts.parsed_intent,
                ),
            )
            acceptance = assess_repair(
                validation_artifacts.quality_report,
                after_report,
            )
            if not acceptance.accepted:
                return self._finish(
                    RepairArtifacts(
                        status="rejected",
                        policy_version=REPAIR_POLICY_VERSION,
                        reason_code=acceptance.reason_code,
                        attempt_count=1,
                        repairable_issue_count=decision.repairable_issue_count,
                        before_error_count=acceptance.before_error_count,
                        after_error_count=acceptance.after_error_count,
                        remaining_repairable_issue_count=(
                            acceptance.remaining_repairable_issue_count
                        ),
                    ),
                    prepared=prepared,
                    run_state=run_state,
                )

            candidate["quality_report"] = after_report
            candidate["llm_quality_report"] = deepcopy(
                validation_artifacts.llm_quality_report
            )
            existing_receipts = (
                run_state.grounding.provider_receipts
                if run_state is not None and run_state.grounding is not None
                else ()
            )
            combined_receipts = combine_receipts(existing_receipts, receipts)
            shadow = self._services.run_constraint_shadow(
                prepared=prepared,
                intent_artifacts=intent_artifacts,
                context_artifacts=context_artifacts,
                plan=candidate,
                request=request,
                production_grounding_receipts=combined_receipts,
            )
            plan.clear()
            plan.update(deepcopy(candidate))
            if run_state is not None:
                run_state.grounding = GroundingArtifacts(
                    plan=deepcopy(candidate),
                    strategy="agent_real_poi",
                    provider_receipts=combined_receipts,
                )
                run_state.validation = ValidationArtifacts(
                    quality_report=deepcopy(after_report),
                    llm_quality_report=deepcopy(
                        validation_artifacts.llm_quality_report
                    ),
                )
                run_state.constraint_shadow = deepcopy(shadow)
            artifacts = RepairArtifacts(
                status="accepted",
                policy_version=REPAIR_POLICY_VERSION,
                reason_code=acceptance.reason_code,
                attempt_count=1,
                repairable_issue_count=decision.repairable_issue_count,
                before_error_count=acceptance.before_error_count,
                after_error_count=acceptance.after_error_count,
                remaining_repairable_issue_count=0,
            )
        except RunControlInterrupted:
            raise
        except Exception:
            artifacts = RepairArtifacts(
                status="failed",
                policy_version=REPAIR_POLICY_VERSION,
                reason_code="REPAIR_EXECUTION_FAILED",
                attempt_count=1,
                repairable_issue_count=decision.repairable_issue_count,
                before_error_count=decision.error_count,
            )
        return self._finish(
            artifacts,
            prepared=prepared,
            run_state=run_state,
        )

    @staticmethod
    def _finish(
        artifacts: RepairArtifacts,
        *,
        prepared: PreparedPlanningInput,
        run_state: Optional[AgentRunState],
    ) -> RepairArtifacts:
        trace = get_current_run_trace()
        if trace is not None:
            trace.emit(
                "repair_completed",
                "planner.repair",
                status={
                    "accepted": "ok",
                    "rejected": "degraded",
                    "skipped": "skipped",
                    "failed": "error",
                }[artifacts.status],
                error_code=(
                    None
                    if artifacts.status == "accepted"
                    else artifacts.reason_code
                ),
                metadata=project_repair_artifacts(artifacts),
            )
        if run_state is not None:
            run_state.checkpoint("repair")
            run_state.repair = deepcopy(artifacts)
            run_state.mark_node_completed("repair")
        return artifacts


def _issues(report: dict[str, Any]) -> Iterable[dict[str, Any]]:
    issues = report.get("issues", []) if isinstance(report, dict) else []
    return (item for item in issues if isinstance(item, dict))


def error_categories(report: dict[str, Any]) -> tuple[str, ...]:
    """Return stable error categories without messages or user content."""

    return tuple(
        sorted(
            {
                str(item.get("category") or "unknown")
                for item in _issues(report)
                if item.get("severity") == "error"
            }
        )
    )


def repairable_issue_count(report: dict[str, Any]) -> int:
    return sum(
        1
        for item in _issues(report)
        if item.get("severity") == "error"
        and item.get("category") == REPAIRABLE_CATEGORY
    )


def decide_repair(report: dict[str, Any]) -> RepairDecision:
    count = repairable_issue_count(report)
    return RepairDecision(
        should_attempt=count > 0,
        repairable_issue_count=count,
        error_count=sum(
            1 for item in _issues(report) if item.get("severity") == "error"
        ),
        error_categories=error_categories(report),
    )


def build_repair_query(
    *,
    plan: dict[str, Any],
    parsed_intent: dict[str, Any],
) -> str:
    """Build a bounded one-node patch payload from an explicit allowlist."""

    required_trip_items = [
        {
            "kind": str(item.get("kind") or ""),
            "keyword": str(item.get("keyword") or ""),
        }
        for item in parsed_intent.get("hard_trip_items", [])
        if isinstance(item, dict)
        and item.get("kind") in {"venue", "restaurant"}
    ]
    payload = {
        "repair_policy_version": REPAIR_POLICY_VERSION,
        "patch_schema_version": PATCH_SCHEMA_VERSION,
        "required_trip_items": required_trip_items,
        "original_plan": safe_plan_for_patch(plan),
        "output_contract": {
            "target_kind": "venue|restaurant",
            "target_keyword": "copy exactly from required_trip_items",
            "node": {
                "title": "semantic activity title",
                "start_time": "HH:MM",
                "end_time": "HH:MM",
                "activity_type": "play|eat",
            },
        },
    }
    return (
        "请只为以下方案生成一个缺失硬需求节点补丁，不要返回完整方案：\n"
        + json.dumps(payload, ensure_ascii=False)
    )


def _merge_patch_lock_report(
    candidate: dict[str, Any],
    patch_plan: dict[str, Any],
) -> None:
    original = candidate.get("poi_lock_report")
    patch = patch_plan.get("poi_lock_report")
    original = original if isinstance(original, dict) else {}
    patch = patch if isinstance(patch, dict) else {}
    candidate["poi_lock_report"] = {
        "locked": int(original.get("locked") or 0) + int(patch.get("locked") or 0),
        "failed": [
            *(
                original.get("failed", [])
                if isinstance(original.get("failed"), list)
                else []
            ),
            *(
                patch.get("failed", [])
                if isinstance(patch.get("failed"), list)
                else []
            ),
        ],
    }


def assess_repair(
    before_report: dict[str, Any],
    after_report: dict[str, Any],
) -> RepairAcceptance:
    """Accept only fully rule-valid proposals without new error categories."""

    before_categories = set(error_categories(before_report))
    after_categories = set(error_categories(after_report))
    before_error_count = sum(
        1 for item in _issues(before_report) if item.get("severity") == "error"
    )
    after_error_count = sum(
        1 for item in _issues(after_report) if item.get("severity") == "error"
    )
    remaining = repairable_issue_count(after_report)
    if remaining:
        reason = "HARD_REQUIREMENT_STILL_MISSING"
    elif after_categories - before_categories:
        reason = "NEW_ERROR_CATEGORY_INTRODUCED"
    elif not bool(after_report.get("passed")) or after_error_count:
        reason = "REPAIRED_PLAN_NOT_RULE_VALID"
    else:
        reason = "REPAIR_ACCEPTED"
    return RepairAcceptance(
        accepted=reason == "REPAIR_ACCEPTED",
        reason_code=reason,
        before_error_count=before_error_count,
        after_error_count=after_error_count,
        remaining_repairable_issue_count=remaining,
    )


def project_repair_artifacts(artifacts: Any) -> dict[str, Any]:
    """Privacy-safe projection shared by probes and future evaluation code."""

    if artifacts is None:
        return {}
    return {
        "status": artifacts.status,
        "policy_version": artifacts.policy_version,
        "reason_code": artifacts.reason_code,
        "attempt_count": artifacts.attempt_count,
        "repairable_issue_count": artifacts.repairable_issue_count,
        "before_error_count": artifacts.before_error_count,
        "after_error_count": artifacts.after_error_count,
        "remaining_repairable_issue_count": (
            artifacts.remaining_repairable_issue_count
        ),
    }
