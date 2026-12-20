"""Versioned, privacy-safe live route quality experiments."""

from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


RouteExperimentProfile = Literal["smoke", "full"]
RouteExperimentProgress = Callable[[dict[str, Any]], None]
RouteProbeRunner = Callable[..., dict[str, Any]]

ROUTE_LAYERED_ANALYSIS_POLICY_VERSION = "route-layered-stability-v1"
ROUTE_EXPERIMENT_PRIVACY_CONTRACT = "identity_free_route_relations_only"
_PRIMARY_COHORT_CODES = (
    "PLANNING_NOT_SUCCESSFUL",
    "SHADOW_NOT_FEASIBLE",
    "SELECTION_STRUCTURE_MISMATCH",
    "ROUTE_EVIDENCE_INCOMPLETE",
    "QUALITY_GATE_REJECTED",
    "COMPARABLE",
)
_PRIVATE_REPORT_KEYS = {
    "message",
    "city",
    "district",
    "date",
    "start_time",
    "group_type",
    "budget_limit",
    "origin_longitude",
    "origin_latitude",
    "longitude",
    "latitude",
    "name",
    "address",
    "provider_id",
    "distance_meters",
    "duration_seconds",
}


class RouteExperimentRequest(BaseModel):
    """Private live inputs; reports never serialize this model."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=500)
    city: str = Field(min_length=1, max_length=50)
    district: str = Field(default="", max_length=50)
    date: str = Field(default="", max_length=20)
    start_time: str = Field(default="14:00", pattern=r"^\d{2}:\d{2}$")
    duration_hours: int = Field(default=4, ge=1, le=12)
    group_type: str = Field(default="friends", max_length=30)
    budget_limit: Optional[int] = Field(default=None, ge=0)
    origin_longitude: float
    origin_latitude: float

    @model_validator(mode="after")
    def validate_origin(self) -> "RouteExperimentRequest":
        if not math.isfinite(self.origin_longitude) or not math.isfinite(
            self.origin_latitude
        ):
            raise ValueError("route experiment origin must be finite")
        if not -180 <= self.origin_longitude <= 180:
            raise ValueError("route experiment longitude is out of range")
        if not -90 <= self.origin_latitude <= 90:
            raise ValueError("route experiment latitude is out of range")
        if self.origin_longitude == 0 and self.origin_latitude == 0:
            raise ValueError("route experiment origin must not be (0, 0)")
        return self


class RouteExperimentCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    case_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{2,63}$")
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    default_repetitions: int = Field(default=3, ge=1, le=5)
    request: RouteExperimentRequest

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("route experiment tags must not contain duplicates")
        if any(
            not re.fullmatch(r"[a-z0-9][a-z0-9:_-]{0,63}", tag)
            for tag in value
        ):
            raise ValueError("route experiment tags must use safe public tokens")
        return value


class RouteExperimentSuite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    suite_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{2,63}$")
    cases: list[RouteExperimentCase]

    @model_validator(mode="after")
    def validate_cases(self) -> "RouteExperimentSuite":
        if not self.cases:
            raise ValueError("route experiment suite must contain cases")
        case_ids = [case.case_id for case in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("route experiment case IDs must be unique")
        if not any("smoke" in case.tags for case in self.cases):
            raise ValueError("route experiment suite must contain a smoke case")
        return self


def load_route_experiment_suite(path: Path) -> RouteExperimentSuite:
    return RouteExperimentSuite.model_validate_json(path.read_text(encoding="utf-8"))


def _rate(numerator: int, denominator: int) -> Optional[float]:
    return round(numerator / denominator, 4) if denominator else None


def _string_counts(values: Iterable[Any]) -> dict[str, int]:
    counts = Counter(value for value in values if isinstance(value, str) and value)
    return dict(sorted(counts.items()))


def _nested(run: dict[str, Any], *path: str) -> Any:
    value: Any = run
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _canonical_signature(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _layer_stability(
    signatures: list[str],
    *,
    total_run_count: int,
    empty_status: str = "NO_ASSESSABLE_RUNS",
    single_status: str = "INSUFFICIENT_ASSESSABLE_RUNS",
) -> dict[str, Any]:
    counts = Counter(signatures)
    assessed = len(signatures)
    variants = len(counts)
    dominant = max(counts.values(), default=0)
    if assessed == 0:
        status = empty_status
    elif assessed == 1:
        status = single_status
    elif variants == 1:
        status = "STABLE"
    else:
        status = "VARIABLE"
    return {
        "total_run_count": total_run_count,
        "assessed_run_count": assessed,
        "skipped_run_count": total_run_count - assessed,
        "coverage_rate": _rate(assessed, total_run_count),
        "stability_status": status,
        "semantic_variant_count": variants,
        "dominant_variant_count": dominant,
        "dominant_variant_rate": _rate(dominant, assessed),
    }


def _planning_layer(case_runs: list[dict[str, Any]]) -> dict[str, Any]:
    signatures = [
        _canonical_signature({
            "run_status": run.get("run_status"),
            "error_code": run.get("error_code"),
            "active_node": run.get("active_node"),
            "completed_nodes": run.get("completed_nodes") or [],
        })
        for run in case_runs
    ]
    return {
        **_layer_stability(signatures, total_run_count=len(case_runs)),
        "run_status_counts": _string_counts(run.get("run_status") for run in case_runs),
        "error_code_counts": _string_counts(run.get("error_code") for run in case_runs),
    }


def _selection_structure_value(run: dict[str, Any]) -> Optional[dict[str, Any]]:
    shadow = run.get("shadow")
    if not isinstance(shadow, dict) or not shadow.get("status"):
        return None
    return {
        "status": shadow.get("status"),
        "solve_status": shadow.get("solve_status"),
        "violation_codes": sorted(shadow.get("violation_codes") or []),
        "requirement_category_counts": shadow.get("requirement_category_counts") or {},
        "production_selection_count": shadow.get("production_selection_count"),
        "production_category_counts": shadow.get("production_category_counts") or {},
        "shadow_selection_count": shadow.get("shadow_selection_count"),
        "shadow_category_counts": shadow.get("shadow_category_counts") or {},
        "category_comparison_code": shadow.get("category_comparison_code"),
        "category_sequence_matches": shadow.get("category_sequence_matches"),
    }


def _selection_layer(case_runs: list[dict[str, Any]]) -> dict[str, Any]:
    values = [value for run in case_runs if (value := _selection_structure_value(run))]
    return {
        **_layer_stability(
            [_canonical_signature(value) for value in values],
            total_run_count=len(case_runs),
        ),
        "solve_status_counts": _string_counts(value.get("solve_status") for value in values),
        "category_comparison_counts": _string_counts(
            value.get("category_comparison_code") for value in values
        ),
    }


def _route_evidence_value(run: dict[str, Any]) -> Optional[dict[str, Any]]:
    evidence = _nested(run, "shadow", "route_evidence")
    if not isinstance(evidence, dict) or not evidence:
        return None

    def side_value(side: str) -> dict[str, Any]:
        route = evidence.get(side) or {}
        return {
            "status": route.get("status"),
            "expected_leg_count": route.get("expected_leg_count"),
            "ready_leg_count": route.get("ready_leg_count"),
            "successful_leg_count": route.get("successful_leg_count"),
            "failed_leg_count": route.get("failed_leg_count"),
            "budget_skipped_leg_count": route.get("budget_skipped_leg_count"),
            "error_code_counts": route.get("error_code_counts") or {},
        }

    # Provider/cache source counts are operational evidence, not route semantics.
    return {
        "travel_mode": evidence.get("travel_mode"),
        "production": side_value("production"),
        "shadow": side_value("shadow"),
    }


def _route_layer(case_runs: list[dict[str, Any]]) -> dict[str, Any]:
    values = [value for run in case_runs if (value := _route_evidence_value(run))]
    return {
        **_layer_stability(
            [_canonical_signature(value) for value in values],
            total_run_count=len(case_runs),
        ),
        "production_status_counts": _string_counts(
            _nested(value, "production", "status") for value in values
        ),
        "shadow_status_counts": _string_counts(
            _nested(value, "shadow", "status") for value in values
        ),
    }


def _conditional_quality_layer(case_runs: list[dict[str, Any]]) -> dict[str, Any]:
    values = []
    for run in case_runs:
        quality = _nested(run, "shadow", "route_quality")
        if isinstance(quality, dict) and quality.get("status") == "comparable":
            values.append({
                "distance_relation": quality.get("distance_relation"),
                "duration_relation": quality.get("duration_relation"),
                "outcome": quality.get("outcome"),
            })
    return {
        **_layer_stability(
            [_canonical_signature(value) for value in values],
            total_run_count=len(case_runs),
            empty_status="NO_COMPARABLE_RUNS",
            single_status="INSUFFICIENT_COMPARABLE_RUNS",
        ),
        "outcome_counts": _string_counts(value.get("outcome") for value in values),
        "distance_relation_counts": _string_counts(
            value.get("distance_relation") for value in values
        ),
        "duration_relation_counts": _string_counts(
            value.get("duration_relation") for value in values
        ),
    }


def _primary_cohort_code(run: dict[str, Any]) -> str:
    if run.get("run_status") != "success":
        return "PLANNING_NOT_SUCCESSFUL"
    shadow = run.get("shadow") or {}
    if shadow.get("solve_status") != "feasible":
        return "SHADOW_NOT_FEASIBLE"
    production_count = int(shadow.get("production_selection_count") or 0)
    shadow_count = int(shadow.get("shadow_selection_count") or 0)
    if (
        shadow.get("category_sequence_matches") is not True
        or production_count <= 0
        or shadow_count <= 0
        or production_count != shadow_count
    ):
        return "SELECTION_STRUCTURE_MISMATCH"
    evidence = shadow.get("route_evidence") or {}
    if (
        _nested(evidence, "production", "status") != "complete"
        or _nested(evidence, "shadow", "status") != "complete"
    ):
        return "ROUTE_EVIDENCE_INCOMPLETE"
    if _nested(shadow, "route_quality", "status") != "comparable":
        return "QUALITY_GATE_REJECTED"
    return "COMPARABLE"


def _cohort_summary(runs: list[dict[str, Any]]) -> dict[str, Any]:
    primary = Counter(_primary_cohort_code(run) for run in runs)
    total = len(runs)
    planning = total - primary["PLANNING_NOT_SUCCESSFUL"]
    feasible = planning - primary["SHADOW_NOT_FEASIBLE"]
    structural = feasible - primary["SELECTION_STRUCTURE_MISMATCH"]
    route_complete = structural - primary["ROUTE_EVIDENCE_INCOMPLETE"]
    comparable = route_complete - primary["QUALITY_GATE_REJECTED"]
    return {
        "funnel": {
            "total_run_count": total,
            "planning_success_count": planning,
            "shadow_feasible_count": feasible,
            "selection_structure_comparable_count": structural,
            "route_pair_complete_count": route_complete,
            "quality_comparable_count": comparable,
            "planning_success_rate": _rate(planning, total),
            "quality_comparable_rate": _rate(comparable, total),
        },
        "primary_exclusion_counts": {
            code: primary[code] for code in _PRIMARY_COHORT_CODES
        },
    }


def aggregate_route_layered_stability(
    runs: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    items = [dict(run) for run in runs]
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run in items:
        grouped[str(run["case_id"])].append(run)
    cases = []
    for case_id in sorted(grouped):
        case_runs = sorted(
            grouped[case_id], key=lambda item: (item["repetition"], item["run_id"])
        )
        cases.append({
            "case_id": case_id,
            "run_count": len(case_runs),
            **_cohort_summary(case_runs),
            "planning": _planning_layer(case_runs),
            "selection_structure": _selection_layer(case_runs),
            "route_evidence": _route_layer(case_runs),
            "conditional_quality": _conditional_quality_layer(case_runs),
        })
    return {
        "analysis_policy_version": ROUTE_LAYERED_ANALYSIS_POLICY_VERSION,
        **_cohort_summary(items),
        "cases": cases,
    }


def _route_signature(run: dict[str, Any]) -> str:
    shadow = run.get("shadow", {})
    quality = shadow.get("route_quality", {})
    evidence = shadow.get("route_evidence", {})
    readiness = shadow.get("route_readiness", {})
    safe = {
        "run_status": run.get("run_status"),
        "error_code": run.get("error_code"),
        "evidence_status": _nested(run, "evidence", "status"),
        "production_readiness": _nested(readiness, "production", "status"),
        "shadow_readiness": _nested(readiness, "shadow", "status"),
        "production_route": _nested(evidence, "production", "status"),
        "shadow_route": _nested(evidence, "shadow", "status"),
        "quality_status": quality.get("status"),
        "quality_reason": quality.get("reason_code"),
        "distance_relation": quality.get("distance_relation"),
        "duration_relation": quality.get("duration_relation"),
        "quality_outcome": quality.get("outcome"),
        "category_comparison": shadow.get("category_comparison_code"),
        "selection_comparison": shadow.get("selection_comparison_code"),
        "production_route_errors": _nested(
            evidence, "production", "error_code_counts"
        ),
        "shadow_route_errors": _nested(
            evidence, "shadow", "error_code_counts"
        ),
    }
    return json.dumps(safe, ensure_ascii=True, sort_keys=True)


def _aggregate_case(case_runs: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(case_runs, key=lambda item: (item["repetition"], item["run_id"]))
    signatures = Counter(_route_signature(run) for run in ordered)
    repetition_count = len({run["repetition"] for run in ordered})
    variant_count = len(signatures)
    dominant_count = max(signatures.values(), default=0)
    if repetition_count < 2:
        stability_status = "INSUFFICIENT_REPETITIONS"
    elif variant_count == 1:
        stability_status = "STABLE"
    else:
        stability_status = "VARIABLE"
    return {
        "case_id": ordered[0]["case_id"],
        "run_count": len(ordered),
        "repetition_count": repetition_count,
        "stability_status": stability_status,
        "semantic_variant_count": variant_count,
        "dominant_variant_count": dominant_count,
        "dominant_variant_rate": _rate(dominant_count, len(ordered)),
        "run_status_counts": _string_counts(run.get("run_status") for run in ordered),
        "production_route_status_counts": _string_counts(
            _nested(run, "shadow", "route_evidence", "production", "status")
            for run in ordered
        ),
        "shadow_route_status_counts": _string_counts(
            _nested(run, "shadow", "route_evidence", "shadow", "status")
            for run in ordered
        ),
        "quality_status_counts": _string_counts(
            _nested(run, "shadow", "route_quality", "status") for run in ordered
        ),
        "quality_reason_counts": _string_counts(
            _nested(run, "shadow", "route_quality", "reason_code") for run in ordered
        ),
        "quality_outcome_counts": _string_counts(
            _nested(run, "shadow", "route_quality", "outcome") for run in ordered
        ),
    }


def aggregate_route_experiment_runs(runs: Iterable[dict[str, Any]]) -> dict[str, Any]:
    items = [dict(run) for run in runs]
    route_evidence = [run.get("shadow", {}).get("route_evidence", {}) for run in items]
    quality = [run.get("shadow", {}).get("route_quality", {}) for run in items]
    production_routes = [item.get("production", {}) for item in route_evidence]
    shadow_routes = [item.get("shadow", {}) for item in route_evidence]
    provider_call_count = sum(int(item.get("provider_call_count") or 0) for item in route_evidence)
    provider_call_budget = sum(int(item.get("provider_call_budget") or 0) for item in route_evidence)
    source_counts: Counter[str] = Counter()
    error_code_counts: Counter[str] = Counter()
    for route in (*production_routes, *shadow_routes):
        source_counts.update(route.get("source_counts", {}))
        error_code_counts.update(route.get("error_code_counts", {}))
    comparable_count = sum(item.get("status") == "comparable" for item in quality)
    return {
        "run_count": len(items),
        "run_status_counts": _string_counts(run.get("run_status") for run in items),
        "success_rate": _rate(
            sum(run.get("run_status") == "success" for run in items),
            len(items),
        ),
        "production_route_status_counts": _string_counts(
            route.get("status") for route in production_routes
        ),
        "shadow_route_status_counts": _string_counts(
            route.get("status") for route in shadow_routes
        ),
        "production_complete_rate": _rate(
            sum(route.get("status") == "complete" for route in production_routes),
            len(items),
        ),
        "shadow_complete_rate": _rate(
            sum(route.get("status") == "complete" for route in shadow_routes),
            len(items),
        ),
        "comparable_count": comparable_count,
        "comparable_rate": _rate(comparable_count, len(items)),
        "quality_status_counts": _string_counts(item.get("status") for item in quality),
        "quality_reason_counts": _string_counts(item.get("reason_code") for item in quality),
        "quality_outcome_counts": _string_counts(item.get("outcome") for item in quality),
        "provider_call_count": provider_call_count,
        "provider_call_budget": provider_call_budget,
        "provider_call_utilization": _rate(provider_call_count, provider_call_budget),
        "route_source_counts": dict(sorted(source_counts.items())),
        "route_error_code_counts": dict(sorted(error_code_counts.items())),
        "budget_skipped_leg_count": sum(
            int(route.get("budget_skipped_leg_count") or 0)
            for route in (*production_routes, *shadow_routes)
        ),
    }


def aggregate_route_case_stability(runs: Iterable[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        grouped[str(run["case_id"])].append(dict(run))
    cases = [_aggregate_case(grouped[case_id]) for case_id in sorted(grouped)]
    counts = Counter(case["stability_status"] for case in cases)
    assessable = sum(
        case["stability_status"] != "INSUFFICIENT_REPETITIONS" for case in cases
    )
    return {
        "case_count": len(cases),
        "assessable_case_count": assessable,
        "stable_case_count": counts["STABLE"],
        "variable_case_count": counts["VARIABLE"],
        "insufficient_repetition_case_count": counts["INSUFFICIENT_REPETITIONS"],
        "stable_case_rate": _rate(counts["STABLE"], assessable),
        "stability_status_counts": dict(sorted(counts.items())),
        "cases": cases,
    }


def aggregate_route_tag_slices(runs: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        for tag in run.get("case_tags", []):
            grouped[str(tag)].append(dict(run))
    return [
        {"tag": tag, **aggregate_route_experiment_runs(grouped[tag])}
        for tag in sorted(grouped)
    ]


def _default_limitations() -> list[str]:
    return [
        "Live Agent, place, and route providers retain external variance.",
        "Qualitative route outcomes do not prove overall planner quality.",
        "Walking-only evidence excludes traffic, transit, price, and experience.",
        "Reports omit raw requests, origins, POI identity, and exact route totals.",
    ]


def build_route_experiment_report(
    *,
    suite_id: str,
    profile: RouteExperimentProfile,
    results: Iterable[dict[str, Any]],
    generated_at: Optional[str] = None,
    limitations: Optional[list[str]] = None,
) -> dict[str, Any]:
    safe_results = deepcopy(list(results))
    return {
        "schema_version": "1.0",
        "suite_id": suite_id,
        "profile": profile,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "results": safe_results,
        "aggregates": aggregate_route_experiment_runs(safe_results),
        # Kept for report compatibility with P4.4 batch 1.
        "case_stability": aggregate_route_case_stability(safe_results),
        "layered_stability": aggregate_route_layered_stability(safe_results),
        "tag_slices": aggregate_route_tag_slices(safe_results),
        "privacy_contract": ROUTE_EXPERIMENT_PRIVACY_CONTRACT,
        "limitations": list(limitations or _default_limitations()),
    }


def _assert_no_private_report_keys(value: Any, *, path: str = "report") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in _PRIVATE_REPORT_KEYS:
                raise ValueError(f"private route experiment field at {path}.{key}")
            _assert_no_private_report_keys(child, path=f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _assert_no_private_report_keys(child, path=f"{path}[{index}]")


def rebuild_route_experiment_report(report: dict[str, Any]) -> dict[str, Any]:
    """Recompute derived fields from an existing privacy-safe result set."""

    if not isinstance(report, dict) or report.get("schema_version") != "1.0":
        raise ValueError("unsupported route experiment report schema")
    if report.get("privacy_contract") != ROUTE_EXPERIMENT_PRIVACY_CONTRACT:
        raise ValueError("route experiment privacy contract is missing or unsupported")
    suite_id = report.get("suite_id")
    if not isinstance(suite_id, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9_-]{2,63}", suite_id
    ):
        raise ValueError("route experiment suite_id is invalid")
    profile = report.get("profile")
    if profile not in ("smoke", "full"):
        raise ValueError("route experiment profile is invalid")
    results = report.get("results")
    if not isinstance(results, list) or not results:
        raise ValueError("route experiment results must be a non-empty list")
    _assert_no_private_report_keys(results, path="report.results")

    run_ids: set[str] = set()
    repetitions: set[tuple[str, int]] = set()
    for index, run in enumerate(results):
        if not isinstance(run, dict):
            raise ValueError(f"route experiment result {index} is not an object")
        run_id = run.get("run_id")
        case_id = run.get("case_id")
        repetition = run.get("repetition")
        tags = run.get("case_tags")
        if not isinstance(run_id, str) or not run_id or run_id in run_ids:
            raise ValueError("route experiment run_id is missing or duplicated")
        if not isinstance(case_id, str) or not re.fullmatch(
            r"[a-z0-9][a-z0-9_-]{2,63}", case_id
        ):
            raise ValueError("route experiment case_id is invalid")
        if not isinstance(repetition, int) or isinstance(repetition, bool) or repetition < 1:
            raise ValueError("route experiment repetition is invalid")
        if (case_id, repetition) in repetitions:
            raise ValueError("route experiment case repetition is duplicated")
        if not isinstance(tags, list) or any(
            not isinstance(tag, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9:_-]{0,63}", tag)
            for tag in tags
        ):
            raise ValueError("route experiment case tags are invalid")
        run_ids.add(run_id)
        repetitions.add((case_id, repetition))

    rebuilt = build_route_experiment_report(
        suite_id=suite_id,
        profile=profile,
        results=results,
        generated_at=report.get("generated_at"),
        limitations=report.get("limitations") or _default_limitations(),
    )
    rebuilt["summarized_at"] = datetime.now(timezone.utc).isoformat()
    return rebuilt


class RouteExperimentRunner:
    """Execute explicit live cases while keeping raw requests out of reports."""

    def __init__(self, probe_runner: RouteProbeRunner) -> None:
        self._probe_runner = probe_runner

    def run(
        self,
        suite: RouteExperimentSuite,
        *,
        profile: RouteExperimentProfile = "smoke",
        repetitions: Optional[int] = None,
        progress_callback: Optional[RouteExperimentProgress] = None,
    ) -> dict[str, Any]:
        if repetitions is not None and not 1 <= repetitions <= 5:
            raise ValueError("route experiment repetitions must be between 1 and 5")
        selected = [
            case for case in suite.cases
            if profile == "full" or "smoke" in case.tags
        ]
        results: list[dict[str, Any]] = []
        for index, case in enumerate(selected, start=1):
            run_count = (
                repetitions
                if repetitions is not None
                else case.default_repetitions
            )
            if progress_callback:
                progress_callback({
                    "event": "started",
                    "position": index,
                    "total": len(selected),
                    "case_id": case.case_id,
                    "repetitions": run_count,
                })
            request = case.request
            probe = self._probe_runner(
                city=request.city,
                district=request.district,
                runs=run_count,
                origin_longitude=request.origin_longitude,
                origin_latitude=request.origin_latitude,
                message=request.message,
                date=request.date,
                start_time=request.start_time,
                duration_hours=request.duration_hours,
                group_type=request.group_type,
                budget_limit=request.budget_limit,
                user_id_prefix=f"route_experiment_{case.case_id}",
            )
            probe_runs = probe.get("runs", [])
            if not isinstance(probe_runs, list) or len(probe_runs) != run_count:
                raise ValueError(
                    f"route probe returned an invalid run count for {case.case_id}"
                )
            run_numbers = [run.get("run_number") for run in probe_runs]
            if sorted(run_numbers) != list(range(1, run_count + 1)):
                raise ValueError(
                    f"route probe returned invalid repetitions for {case.case_id}"
                )
            for run in probe_runs:
                results.append({
                    **run,
                    "schema_version": "1.0",
                    "case_id": case.case_id,
                    "case_tags": list(case.tags),
                    "repetition": int(run["run_number"]),
                })
            if progress_callback:
                progress_callback({
                    "event": "completed",
                    "position": index,
                    "total": len(selected),
                    "case_id": case.case_id,
                    "run_count": len(probe_runs),
                })
        return build_route_experiment_report(
            suite_id=suite.suite_id,
            profile=profile,
            results=results,
        )


def write_route_experiment_json(report: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def format_route_experiment_markdown(report: dict[str, Any]) -> str:
    aggregate = report["aggregates"]
    stability = report["case_stability"]
    layered = report.get("layered_stability")
    lines = [
        f"# Route Experiment: {report['suite_id']}",
        "",
        f"Generated: {report['generated_at']}",
        "",
        "| Runs | Success Rate | Production Complete | Shadow Complete | Comparable | Provider Calls | Budget Skips |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        (
            f"| {aggregate['run_count']} | {aggregate['success_rate']} | "
            f"{aggregate['production_complete_rate']} | "
            f"{aggregate['shadow_complete_rate']} | "
            f"{aggregate['comparable_rate']} | "
            f"{aggregate['provider_call_count']} | "
            f"{aggregate['budget_skipped_leg_count']} |"
        ),
        "",
        "## Quality Outcomes",
        "",
        "| Outcome | Count |",
        "| --- | ---: |",
    ]
    outcomes = aggregate["quality_outcome_counts"] or {"none": 0}
    lines.extend(f"| {code} | {count} |" for code, count in outcomes.items())
    lines.extend([
        "",
        "## Not-comparable Reasons",
        "",
        "| Reason | Count |",
        "| --- | ---: |",
    ])
    reasons = aggregate["quality_reason_counts"] or {"none": 0}
    lines.extend(f"| {code} | {count} |" for code, count in reasons.items())
    if layered:
        funnel = layered["funnel"]
        total = funnel["total_run_count"]
        lines.extend([
            "",
            "## Comparability Funnel",
            "",
            f"Policy: `{layered['analysis_policy_version']}`",
            "",
            "| Gate | Remaining Runs | Total Coverage |",
            "| --- | ---: | ---: |",
        ])
        for label, key in (
            ("Total", "total_run_count"),
            ("Planning success", "planning_success_count"),
            ("Shadow feasible", "shadow_feasible_count"),
            ("Selection structure comparable", "selection_structure_comparable_count"),
            ("Route pair complete", "route_pair_complete_count"),
            ("Quality comparable", "quality_comparable_count"),
        ):
            count = funnel[key]
            lines.append(f"| {label} | {count} | {_rate(count, total)} |")
        lines.extend([
            "",
            "## Primary Cohort Exclusions",
            "",
            "| Primary Code | Runs |",
            "| --- | ---: |",
        ])
        lines.extend(
            f"| {code} | {layered['primary_exclusion_counts'].get(code, 0)} |"
            for code in _PRIMARY_COHORT_CODES
        )
        lines.extend([
            "",
            "## Layered Case Stability",
            "",
            "| Case | Runs | Planning | Selection | Route | Conditional Quality | Comparable Coverage |",
            "| --- | ---: | --- | --- | --- | --- | ---: |",
        ])
        for case in layered["cases"]:
            quality = case["conditional_quality"]
            lines.append(
                f"| {case['case_id']} | {case['run_count']} | "
                f"{case['planning']['stability_status']} | "
                f"{case['selection_structure']['stability_status']} | "
                f"{case['route_evidence']['stability_status']} | "
                f"{quality['stability_status']} | {quality['coverage_rate']} |"
            )
    lines.extend([
        "",
        "## Case Stability",
        "",
        "| Cases | Assessable | Stable | Variable | Insufficient | Stable Rate |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
        (
            f"| {stability['case_count']} | {stability['assessable_case_count']} | "
            f"{stability['stable_case_count']} | {stability['variable_case_count']} | "
            f"{stability['insufficient_repetition_case_count']} | "
            f"{stability['stable_case_rate']} |"
        ),
        "",
        "### Cases",
        "",
        "| Case | Runs | Status | Variants | Dominant Rate | Outcomes | Reasons |",
        "| --- | ---: | --- | ---: | ---: | --- | --- |",
    ])
    for case in stability["cases"]:
        outcome_text = ", ".join(
            f"{key}:{value}" for key, value in case["quality_outcome_counts"].items()
        ) or "none"
        reason_text = ", ".join(
            f"{key}:{value}" for key, value in case["quality_reason_counts"].items()
        ) or "none"
        lines.append(
            f"| {case['case_id']} | {case['run_count']} | "
            f"{case['stability_status']} | {case['semantic_variant_count']} | "
            f"{case['dominant_variant_rate']} | {outcome_text} | {reason_text} |"
        )
    lines.extend([
        "",
        "## Tag Slices",
        "",
        "| Tag | Runs | Success | Production Complete | Shadow Complete | Comparable |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for item in report["tag_slices"]:
        lines.append(
            f"| {item['tag']} | {item['run_count']} | {item['success_rate']} | "
            f"{item['production_complete_rate']} | "
            f"{item['shadow_complete_rate']} | {item['comparable_rate']} |"
        )
    lines.extend(["", "## Limitations", ""])
    lines.extend(f"- {item}" for item in report["limitations"])
    return "\n".join(lines) + "\n"


def write_route_experiment_markdown(report: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(format_route_experiment_markdown(report), encoding="utf-8")
