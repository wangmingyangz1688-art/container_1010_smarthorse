"""Run a privacy-safe live Agent evidence probe on the server."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import json
import math
from tempfile import TemporaryFile
from typing import Any

from app.agents.activity_planner_agent import get_activity_planner
from app.agents.planner_harness import PlannerHarness
from app.agents.planning_problem_adapter import adapt_agent_context_to_problem
from app.agents.planner_repair import project_repair_artifacts
from app.agents.repair_canary_probe import (
    project_natural_diagnostics,
    run_controlled_repair_canary,
)
from app.agents.run_control import RunControlPolicy
from app.agents.run_state import AgentRunState
from app.config import get_settings
from app.domain.planning_problem import CoordinateSource, PlanningLocation
from app.domain.route_quality import compare_route_quality
from app.evaluation.constraint_shadow import project_constraint_shadow
from app.services.amap_service import get_amap_service, shutdown_amap_service
from app.services.route_evidence import RouteEvidenceExecutor
from app.services.run_trace import RunTrace, bind_run_trace
from app.skills import shutdown_place_authenticity_skill


def _request(
    *,
    city: str,
    district: str,
    run_number: int,
    home_location: dict[str, float] | None = None,
    message: str = "安排一个公园散步，再找一家适合晚餐的餐厅。",
    date: str = "",
    start_time: str = "14:00",
    duration_hours: int = 4,
    group_type: str = "friends",
    budget_limit: int | None = None,
    user_id_prefix: str = "agent_evidence_probe",
) -> dict[str, Any]:
    prefix = user_id_prefix.strip()
    if not prefix:
        raise ValueError("probe user ID prefix must not be empty")
    request = {
        "user_id": f"{prefix}_{run_number}",
        "planning_mode": "detailed",
        "execution_mode": "agent",
        "message": message,
        "city": city,
        "district": district,
        "date": date,
        "start_time": start_time,
        "duration_hours": duration_hours,
        "group_type": group_type,
        "avoid_places": [],
    }
    if budget_limit is not None:
        request["budget_limit"] = budget_limit
    if home_location is not None:
        request["home_location"] = dict(home_location)
    return request


def _probe_home_location(
    origin_longitude: float | None,
    origin_latitude: float | None,
) -> dict[str, float] | None:
    """Validate an optional public probe origin without ever projecting it."""

    if origin_longitude is None and origin_latitude is None:
        return None
    if origin_longitude is None or origin_latitude is None:
        raise ValueError("probe origin longitude and latitude must be paired")
    if not math.isfinite(origin_longitude) or not math.isfinite(origin_latitude):
        raise ValueError("probe origin longitude and latitude must be finite")
    location = PlanningLocation(
        longitude=origin_longitude,
        latitude=origin_latitude,
        source=CoordinateSource.REQUEST_FACT,
    )
    return {
        "longitude": location.longitude,
        "latitude": location.latitude,
    }


def project_probe_run(
    *,
    run_number: int,
    state: AgentRunState,
    trace: RunTrace,
) -> dict[str, Any]:
    """Project one run through a strict identity-free allowlist."""

    context = state.planning_context
    evidence = context.poi_candidate_evidence if context else {}
    categories = evidence.get("categories", {})
    events = trace.snapshot()
    context_events = [
        event
        for event in events
        if event.get("event") == "planning_context_evidence_collected"
    ]
    error_events = [
        {
            "event": event.get("event"),
            "component": event.get("component"),
            "error_code": event.get("error_code"),
            "kind": event.get("metadata", {}).get("kind"),
        }
        for event in events
        if event.get("status") == "error"
    ]
    shadow = project_constraint_shadow(state.constraint_shadow)
    shadow_problem = (
        state.constraint_shadow.problem if state.constraint_shadow else None
    )
    safe_categories = {"venue", "restaurant"}
    shadow["requirement_category_counts"] = dict(
        sorted(
            Counter(
                requirement.category
                for requirement in shadow_problem.requirements
                if requirement.category in safe_categories
            ).items()
        )
    ) if shadow_problem else {}
    shadow["candidate_category_counts"] = dict(
        sorted(
            Counter(
                candidate.category
                for candidate in shadow_problem.candidates
                if candidate.category in safe_categories
            ).items()
        )
    ) if shadow_problem else {}
    if (
        not shadow_problem
        and state.prepared_input is not None
        and state.intent_artifacts is not None
        and state.planning_context is not None
    ):
        try:
            adaptation = adapt_agent_context_to_problem(
                prepared=state.prepared_input,
                intent_artifacts=state.intent_artifacts,
                context_artifacts=state.planning_context,
                request=state.request_snapshot,
            )
        except Exception:
            pass
        else:
            shadow["requirement_category_counts"] = dict(
                sorted(
                    Counter(
                        requirement.category
                        for requirement in adaptation.problem.requirements
                        if requirement.category in safe_categories
                    ).items()
                )
            )
            shadow["candidate_category_counts"] = dict(
                sorted(
                    Counter(
                        candidate.category
                        for candidate in adaptation.problem.candidates
                        if candidate.category in safe_categories
                    ).items()
                )
            )
            shadow["candidate_admission"] = [
                {
                    "category": item.category,
                    "candidate_count": item.candidate_count,
                    "grounded_count": item.grounded_count,
                    "missing_provider_id_count": (
                        item.missing_provider_id_count
                    ),
                    "generic_name_count": item.generic_name_count,
                    "invalid_coordinates_count": (
                        item.invalid_coordinates_count
                    ),
                }
                for item in adaptation.candidate_admission
            ]
            shadow["requirement_admission"] = [
                {
                    "order": item.order,
                    "category": item.category,
                    "matching_candidate_count": (
                        item.matching_candidate_count
                    ),
                    "grounded_matching_candidate_count": (
                        item.grounded_matching_candidate_count
                    ),
                }
                for item in adaptation.requirement_admission
            ]

    allowed_timing_components = {
        "planner.intent_parse",
        "planner.llm.intent",
        "planner.context_collection",
        "planner.llm.search",
        "planner.plan_generation",
        "planner.llm.plan",
        "planner.poi_grounding",
        "planner.validator",
        "planner.repair",
        "planner.llm.repair",
        "planner.repair_grounding",
        "planner.repair_validator",
    }
    timing_components: dict[str, dict[str, Any]] = {}
    for event in events:
        component = str(event.get("component") or "")
        if (
            event.get("event") != "span_completed"
            or (
                component not in allowed_timing_components
                and not component.startswith("planner.tool.")
            )
        ):
            continue
        aggregate = timing_components.setdefault(
            component,
            {"call_count": 0, "error_count": 0, "duration_ms": 0.0},
        )
        aggregate["call_count"] += 1
        aggregate["error_count"] += int(event.get("status") == "error")
        aggregate["duration_ms"] += float(event.get("duration_ms") or 0.0)
    for aggregate in timing_components.values():
        aggregate["duration_ms"] = round(aggregate["duration_ms"], 3)
    return {
        "run_number": run_number,
        "run_id": state.run_id,
        "run_status": state.status,
        "error_code": state.error_code,
        "active_node": state.active_node,
        "completed_nodes": list(state.completed_nodes),
        "error_events": error_events,
        "evidence": {
            "status": evidence.get("status", "UNAVAILABLE"),
            "source_counts": evidence.get("source_counts", {}),
            "categories": {
                category: {
                    "status": summary.get("status"),
                    "attempt_count": summary.get("attempt_count", 0),
                    "parsed_count": summary.get("parsed_count", 0),
                    "candidate_count": summary.get("candidate_count", 0),
                }
                for category, summary in sorted(categories.items())
                if category in {"venue", "restaurant"}
            },
        },
        "context_trace_event_count": len(context_events),
        "shadow": shadow,
        "repair": project_repair_artifacts(state.repair),
        "planning_diagnostics": project_natural_diagnostics(state),
        "timing": {
            "deadline_seconds": state.control.policy.total_deadline_seconds,
            "components": dict(sorted(timing_components.items())),
        },
    }


def run_probe(
    *,
    city: str,
    district: str,
    runs: int,
    origin_longitude: float | None = None,
    origin_latitude: float | None = None,
    message: str = "安排一个公园散步，再找一家适合晚餐的餐厅。",
    date: str = "",
    start_time: str = "14:00",
    duration_hours: int = 4,
    group_type: str = "friends",
    budget_limit: int | None = None,
    user_id_prefix: str = "agent_evidence_probe",
    controlled_repair_canary: bool = False,
) -> dict[str, Any]:
    """Run identical live requests in one process so cache replay is visible."""

    summaries: list[dict[str, Any]] = []
    captured_characters = 0
    home_location = _probe_home_location(
        origin_longitude,
        origin_latitude,
    )
    # FastMCP passes sys.stderr to its stdio subprocess and therefore needs a
    # real OS-backed file descriptor. StringIO would break uvx startup.
    with TemporaryFile(mode="w+", encoding="utf-8") as captured:
        try:
            with redirect_stdout(captured), redirect_stderr(captured):
                planner = get_activity_planner()
                settings = get_settings()
                route_executor = RouteEvidenceExecutor(
                    get_amap_service().plan_route_by_coordinates,
                )
                for run_number in range(1, runs + 1):
                    request = _request(
                        city=city,
                        district=district,
                        run_number=run_number,
                        home_location=home_location,
                        message=message,
                        date=date,
                        start_time=start_time,
                        duration_hours=duration_hours,
                        group_type=group_type,
                        budget_limit=budget_limit,
                        user_id_prefix=user_id_prefix,
                    )
                    trace = RunTrace(log_events=False)
                    state = AgentRunState.create(
                        run_id=trace.run_id,
                        request=request,
                        control_policy=RunControlPolicy(
                            total_deadline_seconds=(
                                settings.get_planner_run_deadline_seconds(
                                    "agent"
                                )
                            ),
                        ),
                    )
                    try:
                        with bind_run_trace(trace):
                            PlannerHarness(planner).run(state, request)
                    except Exception:
                        pass
                    controlled_repair = None
                    if controlled_repair_canary:
                        controlled_repair = run_controlled_repair_canary(
                            planner,
                            state,
                            request,
                            repair_enabled=(
                                settings.planner_agent_repair_enabled
                            ),
                            total_deadline_seconds=(
                                settings.get_planner_run_deadline_seconds(
                                    "agent"
                                )
                            ),
                        )
                    shadow_artifacts = state.constraint_shadow
                    if shadow_artifacts is not None:
                        try:
                            with bind_run_trace(trace):
                                route_evidence = route_executor.execute(
                                        production_draft=(
                                            shadow_artifacts.production_route_draft
                                        ),
                                        shadow_draft=(
                                            shadow_artifacts.shadow_route_draft
                                        ),
                                    )
                                shadow_artifacts.route_evidence = route_evidence
                                attribution = (
                                    shadow_artifacts.selection_attribution
                                )
                                shadow_artifacts.route_quality = (
                                    compare_route_quality(
                                        route_evidence.production,
                                        route_evidence.shadow,
                                        category_sequence_matches=(
                                            attribution.category_sequence_matches
                                            if attribution is not None
                                            else None
                                        ),
                                    )
                                )
                        except Exception:
                            # Route evidence is diagnostic-only and must never
                            # rewrite the completed planning lifecycle.
                            pass
                    summary = project_probe_run(
                        run_number=run_number,
                        state=state,
                        trace=trace,
                    )
                    if controlled_repair is not None:
                        summary["controlled_repair_canary"] = (
                            controlled_repair
                        )
                    summaries.append(summary)
        finally:
            with redirect_stdout(captured), redirect_stderr(captured):
                try:
                    shutdown_place_authenticity_skill()
                finally:
                    shutdown_amap_service()
            captured.flush()
            captured.seek(0)
            captured_characters = len(captured.read())

    return {
        "schema_version": "1.0",
        "probe": "agent_structured_evidence",
        "run_count": len(summaries),
        "runs": summaries,
        "captured_internal_log_characters": captured_characters,
        "privacy_contract": "identity_free_counts_only",
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Probe live Agent structured evidence without printing POIs",
    )
    parser.add_argument("--city", required=True)
    parser.add_argument("--district", default="")
    parser.add_argument("--runs", type=int, default=2, choices=range(1, 4))
    parser.add_argument("--origin-longitude", type=float)
    parser.add_argument("--origin-latitude", type=float)
    parser.add_argument(
        "--controlled-repair-canary",
        action="store_true",
        help=(
            "run one explicitly synthetic missing-hard-requirement Repair "
            "attempt per successful natural run"
        ),
    )
    args = parser.parse_args()
    result = run_probe(
        city=args.city.strip(),
        district=args.district.strip(),
        runs=args.runs,
        origin_longitude=args.origin_longitude,
        origin_latitude=args.origin_latitude,
        controlled_repair_canary=args.controlled_repair_canary,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
