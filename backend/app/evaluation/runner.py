"""Offline evaluation runner for fast and agent planning baselines."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .case_stability import aggregate_case_stability
from .constraint_shadow import project_constraint_shadow
from .metrics import aggregate_results, evaluate_plan
from .models import (
    EvalFixture,
    EvalReport,
    EvalRunResult,
    EvalSuite,
    ExecutionMode,
    FixtureBundle,
)
from .replay import FixedReplayProvider, ReplayMemoryService, ReplayMissError, bind_fixed_replay
from ..agents.planner_harness import PlannerHarness
from ..agents.run_control import RunControlPolicy
from ..agents.run_state import AgentRunState
from ..config import get_settings
from ..services.run_trace import RunTrace, bind_run_trace


def load_eval_suite(path: Path) -> EvalSuite:
    return EvalSuite.model_validate_json(path.read_text(encoding="utf-8"))


def load_fixture_bundle(path: Path) -> FixtureBundle:
    return FixtureBundle.model_validate_json(path.read_text(encoding="utf-8"))


class EvaluationRunner:
    def __init__(
        self,
        planner: Any,
        suite: EvalSuite,
        fixture_bundle: FixtureBundle,
    ):
        self.planner = planner
        self.suite = suite
        self.fixtures = {
            fixture.fixture_id: fixture for fixture in fixture_bundle.fixtures
        }
        missing = sorted(
            {case.fixture_id for case in suite.cases} - set(self.fixtures)
        )
        if missing:
            raise ValueError(f"missing fixtures referenced by cases: {missing}")

    def run(
        self,
        *,
        modes: Optional[Iterable[ExecutionMode]] = None,
        repetitions: int = 1,
        profile: str = "full",
        progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> EvalReport:
        if repetitions < 1:
            raise ValueError("repetitions must be at least 1")
        if profile not in {"smoke", "full"}:
            raise ValueError("profile must be 'smoke' or 'full'")

        selected_modes = set(modes or ("fast", "agent"))
        selected_cases = (
            self.suite.cases
            if profile == "full"
            else [case for case in self.suite.cases if "smoke" in case.tags]
        )
        tasks = [
            (case, mode, repetition)
            for case in selected_cases
            for mode in case.modes
            if mode in selected_modes
            for repetition in range(1, repetitions + 1)
        ]
        if not tasks:
            raise ValueError(
                f"profile {profile!r} and selected modes produced no evaluation runs"
            )

        results: list[EvalRunResult] = []
        run_started_at = time.perf_counter()
        total = len(tasks)
        for completed, (case, mode, repetition) in enumerate(tasks, start=1):
            if progress_callback is not None:
                progress_callback(
                    {
                        "event": "started",
                        "completed": completed - 1,
                        "total": total,
                        "percent": round((completed - 1) / total * 100, 1),
                        "case_id": case.case_id,
                        "mode": mode,
                        "repetition": repetition,
                    }
                )
            result = self._run_case(
                case=case,
                fixture=self.fixtures[case.fixture_id],
                mode=mode,
                repetition=repetition,
                planner_progress_callback=progress_callback,
            )
            results.append(result)
            if progress_callback is not None:
                elapsed_seconds = time.perf_counter() - run_started_at
                average_seconds = elapsed_seconds / completed
                progress_callback(
                    {
                        "event": "completed",
                        "completed": completed,
                        "total": total,
                        "percent": round(completed / total * 100, 1),
                        "case_id": case.case_id,
                        "mode": mode,
                        "repetition": repetition,
                        "status": result.status,
                        "acceptance_passed": bool(
                            result.metrics.get("acceptance_passed")
                        ),
                        "duration_ms": result.duration_ms,
                        "elapsed_seconds": elapsed_seconds,
                        "eta_seconds": average_seconds * (total - completed),
                    }
                )

        return EvalReport(
            suite_id=self.suite.suite_id,
            generated_at=datetime.now(timezone.utc).isoformat(),
            results=results,
            aggregates=aggregate_results(results),
            case_stability=aggregate_case_stability(results),
            limitations=[
                "Fixed replay removes map/MCP variance but does not remove LLM variance.",
                "Token and cost remain null when the active model client exposes no usage data.",
                "Tool session counts cover instrumented project boundaries; HelloAgents internal calls remain opaque.",
                "The current Validator is validate-only and does not repair failed plans.",
                "Constraint shadow metrics are diagnostic and do not affect acceptance or production selection.",
                "Replay candidate identities prove fixture provenance, not live provider availability.",
                "Constraint shadow cost, duration, and straight-line distance may use deterministic estimates rather than provider facts.",
                "Case stability requires at least two repetitions and describes repeatability, not plan quality or a solver winner.",
            ],
        )

    def _run_case(
        self,
        *,
        case: Any,
        fixture: EvalFixture,
        mode: ExecutionMode,
        repetition: int,
        planner_progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> EvalRunResult:
        trace = RunTrace(log_events=False)
        provider = FixedReplayProvider(fixture, trace)
        memory = ReplayMemoryService(fixture)
        request = case.request.model_dump(mode="python")
        request["execution_mode"] = mode
        request["user_id"] = f"eval_{case.case_id}_{trace.run_id}"
        deadline_seconds = get_settings().get_planner_run_deadline_seconds(mode)
        run_state = AgentRunState.create(
            run_id=trace.run_id,
            request=request,
            control_policy=RunControlPolicy(
                total_deadline_seconds=deadline_seconds,
            ),
        )
        trace.emit(
            "run_started",
            "evaluation.runner",
            metadata={
                "case_id": case.case_id,
                "mode": mode,
                "repetition": repetition,
                "fixture_id": fixture.fixture_id,
            },
        )

        def progress_callback(data: dict) -> None:
            metadata = {
                "step": data.get("step"),
                "total": data.get("total"),
                "percent": data.get("percent"),
                "event_type": data.get("type", "progress"),
            }
            trace.emit(
                "planner_progress",
                "planner",
                metadata=metadata,
            )
            if planner_progress_callback is not None:
                planner_progress_callback(
                    {
                        "event": "planner_progress",
                        "case_id": case.case_id,
                        "mode": mode,
                        "repetition": repetition,
                        **metadata,
                    }
                )

        started_at = time.perf_counter()
        plan: Optional[dict] = None
        error_code: Optional[str] = None
        status = "error"
        try:
            with bind_run_trace(trace), bind_fixed_replay(
                self.planner,
                provider,
                memory,
            ):
                result = PlannerHarness(self.planner).run(
                    run_state,
                    request,
                    progress_callback,
                )
            plan = result if isinstance(result, dict) else None
            if provider.stats()["misses"]:
                status = "error"
                error_code = "REPLAY_MISS"
            elif run_state.status == "degraded":
                status = "degraded"
                error_code = run_state.error_code
            elif run_state.status == "success" and plan is not None:
                status = "success"
                plan["run_id"] = trace.run_id
            else:
                error_code = run_state.error_code or "INVALID_PLAN_RESULT"
        except Exception as exc:
            error_code = (
                "REPLAY_MISS"
                if isinstance(exc, ReplayMissError)
                else type(exc).__name__
            )
            trace.emit(
                "run_exception",
                "evaluation.runner",
                status="error",
                error_code=error_code,
                metadata={"exception_type": type(exc).__name__},
            )

        duration_ms = (time.perf_counter() - started_at) * 1000
        observability = trace.observability_summary()
        metrics = evaluate_plan(case, plan, status, fixture=self.fixtures.get(case.fixture_id))
        metrics["token_count"] = observability["llm"]["token_count"]
        metrics["estimated_cost"] = observability["llm"]["estimated_cost"]
        plan_id = plan.get("plan_id") if status == "success" and plan else None
        trace.emit(
            "run_completed",
            "evaluation.runner",
            status=status,
            plan_id=plan_id,
            error_code=error_code,
            duration_ms=duration_ms,
            metadata={
                "case_id": case.case_id,
                "mode": mode,
                "acceptance_passed": metrics["acceptance_passed"],
                "acceptance_failures": metrics["acceptance_failures"],
                "llm_call_count": observability["llm"]["call_count"],
                "tool_session_count": observability["tool"]["call_count"],
                "observed_retry_count": observability["observed_retry_count"],
                "discarded_memory_writes": memory.recorded_events,
            },
        )
        return EvalRunResult(
            run_id=trace.run_id,
            case_id=case.case_id,
            mode=mode,
            repetition=repetition,
            case_tags=list(case.tags),
            status=status,
            plan_id=plan_id,
            error_code=error_code,
            duration_ms=duration_ms,
            metrics=metrics,
            replay={
                **provider.stats(),
                "discarded_memory_writes": memory.recorded_events,
            },
            observability=observability,
            constraint_shadow=project_constraint_shadow(
                run_state.constraint_shadow
            ),
            trace=trace.snapshot(),
            plan=plan if status == "success" else None,
        )


def write_json_report(report: EvalReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        report.model_dump_json(indent=2),
        encoding="utf-8",
    )


def format_markdown_summary(report: EvalReport) -> str:
    lines = [
        f"# Evaluation Report: {report.suite_id}",
        "",
        f"Generated: {report.generated_at}",
        "",
        "| Mode | Runs | Success | Degraded | Error | Acceptance | P50 ms | P95 ms |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mode in ("fast", "agent"):
        aggregate = report.aggregates[mode]
        lines.append(
            "| {mode} | {run_count} | {success_rate} | {degraded_rate} | "
            "{error_rate} | {acceptance_rate} | {p50_latency_ms} | {p95_latency_ms} |".format(
                mode=mode,
                **aggregate,
            )
        )
    lines.extend(["", "## Metric Rates", ""])
    lines.extend(
        [
            "| Mode | Expected Status | Hard Constraints | Budget | Grounding | Timeline | Validator |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for mode in ("fast", "agent"):
        aggregate = report.aggregates[mode]
        lines.append(
            "| {mode} | {expected_status_rate} | {hard_constraint_rate} | "
            "{budget_pass_rate} | {grounding_pass_rate} | {timeline_feasible_rate} | "
            "{validator_pass_rate} |".format(mode=mode, **aggregate)
        )
    lines.extend(["", "## Observability", ""])
    lines.extend(
        [
            "| Mode | Nodes | LLM Calls | LLM Errors | Tool Sessions | Tool Errors | Observed Retries | Usage Coverage | P50 LLM ms | P95 LLM ms |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for mode in ("fast", "agent"):
        observability = report.aggregates[mode]["observability"]
        lines.append(
            "| {mode} | {node_call_count} | {llm_call_count} | "
            "{llm_error_count} | {tool_session_count} | {tool_error_count} | "
            "{observed_retry_count} | {usage_coverage} | "
            "{p50_llm_duration_ms} | {p95_llm_duration_ms} |".format(
                mode=mode,
                **observability,
            )
        )
    lines.extend(["", "## Constraint Shadow", ""])
    lines.extend(
        [
            "| Mode | Runs | Reported | Evaluated | Skipped | Failed | Evaluation Rate | Feasible Rate | Comparable | Match Rate |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for mode in ("fast", "agent"):
        shadow = report.aggregates[mode]["constraint_shadow"]
        lines.append(
            "| {mode} | {run_count} | {reported_count} | {evaluated_count} | "
            "{skipped_count} | {failed_count} | {evaluation_rate} | "
            "{feasible_rate} | {comparable_count} | {selection_match_rate} |".format(
                mode=mode,
                **shadow,
            )
        )

    lines.extend(["", "### Constraint Shadow Codes", ""])
    lines.extend(
        [
            "| Mode | Kind | Code | Count |",
            "| --- | --- | --- | ---: |",
        ]
    )
    shadow_code_rows = 0
    code_groups = (
        ("policy", "policy_version_counts"),
        ("reason", "reason_code_counts"),
        ("violation", "violation_code_counts"),
        ("mapping", "mapping_issue_code_counts"),
        ("comparison", "selection_comparison_code_counts"),
        ("attribution", "catalog_attribution_code_counts"),
        ("category", "category_comparison_code_counts"),
    )
    for mode in ("fast", "agent"):
        shadow = report.aggregates[mode]["constraint_shadow"]
        for kind, field in code_groups:
            for code, count in shadow[field].items():
                lines.append(f"| {mode} | {kind} | {code} | {count} |")
                shadow_code_rows += 1
    if not shadow_code_rows:
        lines.append("| none | none | none | 0 |")

    lines.extend(["", "## Case Stability", ""])
    lines.extend(
        [
            "| Mode | Runs | Cases | Assessable | Stable | Variable | Insufficient | Stable Rate |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for mode in ("fast", "agent"):
        stability = report.case_stability.get(mode, {})
        lines.append(
            "| {mode} | {run_count} | {case_count} | {assessable_case_count} | "
            "{stable_case_count} | {variable_case_count} | "
            "{insufficient_repetition_case_count} | {stable_case_rate} |".format(
                mode=mode,
                run_count=stability.get("run_count", 0),
                case_count=stability.get("case_count", 0),
                assessable_case_count=stability.get("assessable_case_count", 0),
                stable_case_count=stability.get("stable_case_count", 0),
                variable_case_count=stability.get("variable_case_count", 0),
                insufficient_repetition_case_count=stability.get(
                    "insufficient_repetition_case_count",
                    0,
                ),
                stable_case_rate=stability.get("stable_case_rate"),
            )
        )

    lines.extend(["", "### Stability Evidence States", ""])
    lines.extend(
        [
            "| Mode | Evidence State | Count |",
            "| --- | --- | ---: |",
        ]
    )
    evidence_rows = 0
    for mode in ("fast", "agent"):
        for code, count in report.case_stability.get(mode, {}).get(
            "evidence_state_counts",
            {},
        ).items():
            lines.append(f"| {mode} | {code} | {count} |")
            evidence_rows += 1
    if not evidence_rows:
        lines.append("| none | none | 0 |")

    lines.extend(["", "### Variable Cases", ""])
    lines.extend(
        [
            "| Mode | Case | Runs | Variants | Dominant Rate | Acceptance Rate | Shadow Comparisons |",
            "| --- | --- | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    variable_rows = 0
    for mode in ("fast", "agent"):
        for case in report.case_stability.get(mode, {}).get("cases", []):
            if case.get("stability_status") != "VARIABLE":
                continue
            comparisons = ", ".join(
                f"{code}:{count}"
                for code, count in case.get(
                    "shadow_comparison_code_counts",
                    {},
                ).items()
            ) or "none"
            lines.append(
                "| {mode} | {case_id} | {run_count} | {semantic_variant_count} | "
                "{dominant_variant_rate} | {production_acceptance_rate} | {comparisons} |".format(
                    comparisons=comparisons,
                    **case,
                )
            )
            variable_rows += 1
    if not variable_rows:
        lines.append("| none | none | 0 | 0 | None | None | none |")
    lines.extend(["", "## Tag Slices", ""])
    lines.extend(
        [
            "| Mode | Tag | Runs | Success | Acceptance |",
            "| --- | --- | ---: | ---: | ---: |",
        ]
    )
    slice_rows = 0
    for mode in ("fast", "agent"):
        for tag, aggregate in report.aggregates[mode]["tag_slices"].items():
            lines.append(
                "| {mode} | {tag} | {run_count} | {success_rate} | "
                "{acceptance_rate} |".format(mode=mode, tag=tag, **aggregate)
            )
            slice_rows += 1
    if not slice_rows:
        lines.append("| none | none | 0 | None | None |")

    lines.extend(["", "## Limitations", ""])
    lines.extend(f"- {item}" for item in report.limitations)
    lines.extend(["", "## Acceptance Failures", ""])
    lines.extend(["| Mode | Reason | Count |", "| --- | --- | ---: |"])
    for mode in ("fast", "agent"):
        failure_counts = report.aggregates[mode]["acceptance_failure_counts"]
        active_failures = [
            (reason, count) for reason, count in failure_counts.items() if count
        ]
        if not active_failures:
            lines.append(f"| {mode} | none | 0 |")
            continue
        lines.extend(
            f"| {mode} | {reason} | {count} |"
            for reason, count in active_failures
        )
    return "\n".join(lines) + "\n"


def write_markdown_summary(report: EvalReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(format_markdown_summary(report), encoding="utf-8")
