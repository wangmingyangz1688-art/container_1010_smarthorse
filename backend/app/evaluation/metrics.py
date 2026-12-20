"""Deterministic metrics for Smart Horse evaluation runs."""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Any, Iterable, Optional

from .constraint_shadow import aggregate_constraint_shadows
from .models import EvalCase, EvalRunResult

ACCEPTANCE_FAILURE_ORDER = (
    "expected_status",
    "required_keywords",
    "required_activity_types",
    "budget_limit",
    "grounded_poi_ratio",
    "timeline_feasibility",
    "validator",
)

# 各活动类型的最低合理时长（分钟），用于判"时间硬不可行"（基本保障的时长 0 分线）。
_MIN_DURATION_BY_TYPE = {
    "电影院": 120,
    "博物馆": 90,
    "体育馆": 90,
    "公园": 60,
    "购物中心": 60,
    "烧烤": 80,
    "火锅": 80,
    "中餐": 40,
    "粤菜": 40,
    "川菜": 40,
    "素食": 60,
    "轻食": 60,
    "海南菜": 40,
}
_DEFAULT_MIN_DURATION_BY_ACTIVITY = {"play": 90, "eat": 40, "extra": 30}

# 时间硬不可行的容差：最低时长之和超过 可用时长×该倍数 即判 0 分（降级）。
_TIME_INFEASIBLE_TOLERANCE = 1.25


def _timeline(plan: dict) -> list[dict]:
    value = plan.get("timeline", [])
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _budget_total(plan: dict) -> Optional[float]:
    for key in ("budget", "budget_breakdown"):
        breakdown = plan.get(key)
        if isinstance(breakdown, dict) and isinstance(breakdown.get("total"), (int, float)):
            return float(breakdown["total"])
    values = [item.get("estimated_cost") for item in _timeline(plan)]
    numeric = [float(value) for value in values if isinstance(value, (int, float))]
    return sum(numeric) if numeric else None


def _group_size(plan: dict) -> int:
    intent = plan.get("parsed_intent")
    if isinstance(intent, dict):
        value = intent.get("group_size")
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    sizes = [
        int(item[key])
        for item in _timeline(plan)
        for key in ("party_size", "ticket_count")
        if isinstance(item.get(key), (int, float)) and item[key] > 0
    ]
    return max(sizes) if sizes else 1


def _true_budget_cost(plan: dict, fixture: Any) -> Optional[float]:
    """按 fixture 价格真值对账，算方案真实成本；无法对账返回 None 走回退。"""
    if fixture is None:
        return None
    fixture_id = fixture.fixture_id
    price_by_id: dict[str, float] = {}
    for context in (fixture.contexts or {}).values():
        candidates = context.poi_candidates or {}
        for category, items in candidates.items():
            for index, candidate in enumerate(items):
                price = (
                    candidate.get("average_cost")
                    if isinstance(candidate, dict)
                    else None
                )
                if isinstance(price, (int, float)):
                    price_by_id[f"replay:{fixture_id}:{category}:{index}"] = float(price)
    if not price_by_id:
        return None
    group_size = _group_size(plan)
    total = 0.0
    mapped_any = False
    for item in _timeline(plan):
        activity_type = str(item.get("activity_type", item.get("type", ""))).lower()
        if activity_type in {"transport", "travel"}:
            cost = item.get("estimated_cost")
            if isinstance(cost, (int, float)):
                total += float(cost)
            continue
        poi_id = item.get("poi_id")
        price = price_by_id.get(poi_id) if isinstance(poi_id, str) else None
        if price is None:
            return None
        total += price * group_size
        mapped_any = True
    return total if mapped_any else None


def _candidate_by_id(fixture: Any) -> Optional[dict]:
    """fixture 候选：poi_id → 候选 dict；无 fixture 返回 None。"""
    if fixture is None:
        return None
    fixture_id = fixture.fixture_id
    by_id: dict[str, dict] = {}
    for context in (fixture.contexts or {}).values():
        candidates = context.poi_candidates or {}
        for category, items in candidates.items():
            for index, candidate in enumerate(items):
                if isinstance(candidate, dict):
                    by_id[f"replay:{fixture_id}:{category}:{index}"] = candidate
    return by_id or None


def _candidate_keyword_match(candidate: dict, keyword: str) -> float:
    """一条候选对需求关键词的匹配度：1.0 关键词 / 0.8 别名 / 0.6 类型 / 0 无。"""
    kw = str(keyword).strip().lower()
    if not kw:
        return 0.0
    if str(candidate.get("keyword", "")).strip().lower() == kw:
        return 1.0
    for alias in candidate.get("aliases", []) or []:
        alias = str(alias).strip().lower()
        if alias and (kw in alias or alias in kw):
            return 0.8
    candidate_type = str(candidate.get("type", "")).strip().lower()
    if candidate_type and (kw in candidate_type or candidate_type in kw):
        return 0.6
    candidate_name = str(candidate.get("name", "")).strip().lower()
    if candidate_name and kw in candidate_name:
        return 0.6
    return 0.0


def _keyword_match_degree(
    plan: dict,
    candidates_by_id: Optional[dict],
    keyword: str,
) -> float:
    """需求关键词在方案里的最高匹配度（优先对账 fixture，退化为节点自报 name）。"""
    if not candidates_by_id:
        return 0.0
    best = 0.0
    for item in _timeline(plan):
        activity_type = str(item.get("activity_type", item.get("type", ""))).lower()
        if activity_type in {"transport", "travel"}:
            continue
        candidate = None
        poi_id = item.get("poi_id")
        if isinstance(poi_id, str):
            candidate = candidates_by_id.get(poi_id)
        if candidate is None:
            node_name = str(item.get("name", item.get("venue_name", ""))).strip()
            if node_name:
                candidate = {"name": node_name}
        if candidate is not None:
            best = max(best, _candidate_keyword_match(candidate, keyword))
    return best


def _has_location(item: dict) -> bool:
    location = item.get("venue_location", item.get("location"))
    if not isinstance(location, dict):
        return False
    longitude = location.get("longitude", location.get("lng"))
    latitude = location.get("latitude", location.get("lat"))
    try:
        lon = float(longitude)
        lat = float(latitude)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(lon) and math.isfinite(lat)):
        return False
    return not (lon == 0.0 and lat == 0.0)


def _grounded_ratio(plan: dict) -> float:
    place_items = [
        item
        for item in _timeline(plan)
        if str(item.get("activity_type", item.get("type", ""))).lower() not in {"transport", "travel"}
    ]
    if not place_items:
        return 0.0
    return sum(1 for item in place_items if _has_location(item)) / len(place_items)


def _parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def _timeline_feasible(plan: dict) -> bool:
    previous_end: Optional[datetime] = None
    for item in _timeline(plan):
        start = _parse_time(item.get("start_time"))
        end = _parse_time(item.get("end_time"))
        if start is None or end is None or end < start:
            return False
        if previous_end is not None and start < previous_end:
            return False
        previous_end = end
    return previous_end is not None


def _min_duration_for_node(item: dict, candidates_by_id: Optional[dict]) -> int:
    """一个非交通节点的最低合理时长（分钟）。优先按 fixture 候选 type 对账。"""
    poi_id = item.get("poi_id")
    candidate = (
        candidates_by_id.get(poi_id)
        if isinstance(poi_id, str) and candidates_by_id is not None
        else None
    )
    candidate_type = str((candidate or {}).get("type") or "").strip()
    if candidate_type in _MIN_DURATION_BY_TYPE:
        return _MIN_DURATION_BY_TYPE[candidate_type]
    node_type = str(item.get("venue_type") or item.get("type") or "").strip()
    if node_type in _MIN_DURATION_BY_TYPE:
        return _MIN_DURATION_BY_TYPE[node_type]
    activity_type = str(item.get("activity_type", "")).lower()
    return _DEFAULT_MIN_DURATION_BY_ACTIVITY.get(activity_type, 90)


def _min_duration_sum(plan: dict, candidates_by_id: Optional[dict]) -> int:
    """方案所有非交通节点的最低时长之和（分钟）。"""
    total = 0
    for item in _timeline(plan):
        activity_type = str(item.get("activity_type", item.get("type", ""))).lower()
        if activity_type in {"transport", "travel"}:
            continue
        total += _min_duration_for_node(item, candidates_by_id)
    return total


def _timeline_score(
    plan: dict,
    duration_hours: Any,
    candidates_by_id: Optional[dict] = None,
) -> Optional[float]:
    """时间轴 0-100：硬不可行 0 分；总时长超 duration_hours 封顶 60。"""
    nodes = _timeline(plan)
    if not nodes:
        return 0.0
    valid = 0
    previous_end: Optional[datetime] = None
    first_start: Optional[datetime] = None
    last_end: Optional[datetime] = None
    for item in nodes:
        start = _parse_time(item.get("start_time"))
        end = _parse_time(item.get("end_time"))
        if start is None or end is None or end < start:
            continue
        if previous_end is not None and start < previous_end:
            continue
        valid += 1
        if first_start is None:
            first_start = start
        last_end = end
        previous_end = end
    score = valid / len(nodes) * 100
    if duration_hours:
        try:
            hours = float(duration_hours)
        except (TypeError, ValueError):
            hours = None
        if hours:
            min_sum = _min_duration_sum(plan, candidates_by_id)
            if min_sum > hours * 60 * _TIME_INFEASIBLE_TOLERANCE:
                return 0.0
            if first_start is not None and last_end is not None:
                span_minutes = (last_end - first_start).total_seconds() / 60
                if span_minutes > hours * 60:
                    score = min(score, 60.0)
    return score


def _grounding_score(plan: dict, candidates_by_id: Optional[dict]) -> Optional[float]:
    """落地 0-100：坐标真（非 0,0）且可溯源（poi_id 对账到 fixture）的节点比例。"""
    place_items = [
        item
        for item in _timeline(plan)
        if str(item.get("activity_type", item.get("type", ""))).lower()
        not in {"transport", "travel"}
    ]
    if not place_items:
        return 0.0
    grounded = 0
    for item in place_items:
        if not _has_location(item):
            continue
        poi_id = item.get("poi_id")
        if candidates_by_id is not None:
            if not isinstance(poi_id, str) or poi_id not in candidates_by_id:
                continue
        elif not poi_id:
            continue
        grounded += 1
    return grounded / len(place_items) * 100


def _activity_types(plan: dict) -> set[str]:
    values = {
        str(item.get("activity_type", item.get("type", ""))).strip().lower()
        for item in _timeline(plan)
    }
    return {value for value in values if value}


def evaluate_plan(case: EvalCase, plan: Optional[dict], status: str, fixture: Any = None) -> dict:
    plan = plan if isinstance(plan, dict) else {}
    plan_text = json.dumps(plan, ensure_ascii=False).lower()
    candidates_by_id = _candidate_by_id(fixture)
    if candidates_by_id is not None:
        keyword_match_scores = {
            keyword: _keyword_match_degree(plan, candidates_by_id, keyword)
            for keyword in case.expected.required_keywords
        }
    else:
        keyword_match_scores = {
            keyword: (1.0 if keyword.lower() in plan_text else 0.0)
            for keyword in case.expected.required_keywords
        }
    keyword_hits = {
        keyword: degree >= 0.6 for keyword, degree in keyword_match_scores.items()
    }
    keyword_score = (
        round(sum(keyword_match_scores.values()) / len(keyword_match_scores) * 100, 1)
        if keyword_match_scores
        else None
    )
    activity_types = _activity_types(plan)
    activity_type_hits = {
        activity_type: activity_type in activity_types
        for activity_type in case.expected.required_activity_types
    }
    activity_type_score = (
        round(sum(1.0 for value in activity_type_hits.values()) / len(activity_type_hits) * 100, 1)
        if activity_type_hits
        else None
    )
    hard_constraints_passed = (
        all(keyword_hits.values()) and all(activity_type_hits.values())
    )
    budget_total = _true_budget_cost(plan, fixture)
    if budget_total is None:
        budget_total = _budget_total(plan)
    max_budget = case.expected.max_budget
    if max_budget is None:
        budget_score = None
        budget_passed = True
    elif budget_total is None:
        budget_score = None
        budget_passed = False
    else:
        ratio = budget_total / max_budget
        budget_score = 100 if ratio <= 1 else (80 if ratio <= 1.15 else 0)
        budget_passed = budget_score >= 80
    grounded_ratio = _grounded_ratio(plan)
    grounding_passed = grounded_ratio >= case.expected.min_grounded_poi_ratio
    grounding_score = _grounding_score(plan, candidates_by_id)
    timeline_feasible = _timeline_feasible(plan)
    timeline_score = _timeline_score(
        plan,
        getattr(case.request, "duration_hours", None),
        candidates_by_id,
    )
    quality_report = plan.get("quality_report", {})
    validator_passed = bool(quality_report.get("passed")) if isinstance(quality_report, dict) else False
    validator_score = quality_report.get("score") if isinstance(quality_report, dict) else None
    expected_status_passed = status == case.expected.expected_status
    checks = {
        "expected_status": expected_status_passed,
        "required_keywords": all(keyword_hits.values()),
        "required_activity_types": all(activity_type_hits.values()),
        "budget_limit": budget_passed,
        "grounded_poi_ratio": grounding_passed,
        "timeline_feasibility": (
            timeline_feasible if case.expected.require_timeline_feasible else True
        ),
        "validator": validator_passed if case.expected.require_validator_pass else True,
    }
    acceptance_failures = [
        reason for reason in ACCEPTANCE_FAILURE_ORDER if not checks[reason]
    ]
    return {
        "expected_status_passed": expected_status_passed,
        "hard_constraints_passed": hard_constraints_passed,
        "keyword_hits": keyword_hits,
        "keyword_match_scores": keyword_match_scores,
        "keyword_score": keyword_score,
        "activity_type_hits": activity_type_hits,
        "activity_type_score": activity_type_score,
        "budget_total": budget_total,
        "budget_passed": budget_passed,
        "budget_score": budget_score,
        "grounded_poi_ratio": round(grounded_ratio, 4),
        "grounding_passed": grounding_passed,
        "grounding_score": grounding_score,
        "timeline_feasible": timeline_feasible,
        "timeline_score": timeline_score,
        "validator_passed": validator_passed,
        "validator_score": validator_score,
        "acceptance_failures": acceptance_failures,
        "acceptance_passed": not acceptance_failures,
        "token_count": None,
        "estimated_cost": None,
    }


# ---------------------------------------------------------------------------
# 逐门解释（教学 / 排查用）
#
# 纪律：本段**不重复实现任何判定策略**。
#   - 原始值一律取自 evaluate_plan() 的返回值；
#   - "是否计入验收"由 evaluate_plan() 给出的 acceptance_failures 推导；
#   - 本段只补充"这个值是怎么来的"这类证据。
# 因此教学视图永远不会和真实口径漂移。
# ---------------------------------------------------------------------------

GATE_LABELS = {
    "expected_status": "期望状态",
    "required_keywords": "关键词",
    "required_activity_types": "活动类型",
    "budget_limit": "预算",
    "grounded_poi_ratio": "POI 落地",
    "timeline_feasibility": "时间轴",
    "validator": "Validator",
}

GATE_RULES = {
    "expected_status": (
        "metrics.py:120 — expected_status_passed = status == case.expected.expected_status"
    ),
    "required_keywords": (
        "metrics.py:96-99 — keyword.lower() in json.dumps(plan).lower()"
        "（整份 plan JSON 的子串匹配，不区分大小写）"
    ),
    "required_activity_types": (
        "metrics.py:86-91,100-104 — timeline 的 activity_type 集合是否覆盖要求项（精确成员判定）"
    ),
    "budget_limit": (
        "metrics.py:29-36,108-113 — budget.total（缺失时退化为 timeline 求和）<= max_budget"
    ),
    "grounded_poi_ratio": (
        "metrics.py:39-59,114-115 — 非交通节点中有有限经纬度的比例 >= min_grounded_poi_ratio"
    ),
    "timeline_feasibility": (
        "metrics.py:73-83,127-129 — 逐节点时间可解析、end>=start、不与上一节点重叠；"
        "仅当用例声明 require_timeline_feasible 才计入验收"
    ),
    "validator": (
        "metrics.py:117-119,130 — plan.quality_report.passed；"
        "仅当用例声明 require_validator_pass 才计入验收"
    ),
}

_OPTIONAL_GATES = ("timeline_feasibility", "validator")

_MAX_KEYWORD_PATHS = 6


def _keyword_paths(plan: Any, keyword: str, limit: int = _MAX_KEYWORD_PATHS) -> list:
    """找出关键词在 plan 里出现的位置，用于解释关键词门凭什么算通过。"""

    needle = keyword.lower()
    found: list = []

    def walk(node: Any, path: str) -> None:
        if len(found) >= limit:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")
        elif isinstance(node, str) and needle in node.lower():
            found.append({"path": path, "snippet": node[:80]})

    walk(plan, "")
    return found


def _budget_source(plan: dict) -> Optional[str]:
    for key in ("budget", "budget_breakdown"):
        breakdown = plan.get(key)
        if isinstance(breakdown, dict) and isinstance(breakdown.get("total"), (int, float)):
            return f"{key}.total"
    return "timeline 求和" if _budget_total(plan) is not None else None


def _timeline_node_checks(plan: dict) -> list:
    checks: list = []
    previous_end: Optional[datetime] = None
    for index, item in enumerate(_timeline(plan)):
        start = _parse_time(item.get("start_time"))
        end = _parse_time(item.get("end_time"))
        checks.append(
            {
                "index": index,
                "title": item.get("title"),
                "activity_type": item.get("activity_type"),
                "start_time": item.get("start_time"),
                "end_time": item.get("end_time"),
                "parsed": start is not None and end is not None,
                "end_ge_start": (end >= start) if (start and end) else None,
                "overlaps_previous": (
                    (start < previous_end) if (start and previous_end) else None
                ),
            }
        )
        if end is not None:
            previous_end = end
    return checks


def _place_node_checks(plan: dict) -> list:
    rows: list = []
    for index, item in enumerate(_timeline(plan)):
        activity_type = str(item.get("activity_type", item.get("type", ""))).lower()
        location = item.get("venue_location", item.get("location"))
        rows.append(
            {
                "index": index,
                "title": item.get("title"),
                "activity_type": item.get("activity_type"),
                # 交通节点不参与落地率分母（metrics.py:52-56）
                "counted_in_ratio": activity_type not in {"transport", "travel"},
                "has_location": _has_location(item),
                "location": location if isinstance(location, dict) else None,
            }
        )
    return rows


def explain_plan(case: EvalCase, plan: Optional[dict], status: str) -> dict:
    """逐门给出可读的判定依据。判定策略完全复用 evaluate_plan。"""
    raw_plan = plan if isinstance(plan, dict) else {}
    metrics = evaluate_plan(case, raw_plan, status)
    failures = set(metrics["acceptance_failures"])
    expected = case.expected

    reason_to_raw = {
        "expected_status": metrics["expected_status_passed"],
        "required_keywords": (
            all(metrics["keyword_hits"].values()) if expected.required_keywords else None
        ),
        "required_activity_types": (
            all(metrics["activity_type_hits"].values())
            if expected.required_activity_types
            else None
        ),
        "budget_limit": (
            metrics["budget_passed"] if expected.max_budget is not None else None
        ),
        "grounded_poi_ratio": metrics["grounding_passed"],
        "timeline_feasibility": metrics["timeline_feasible"],
        "validator": metrics["validator_passed"],
    }

    quality_report = raw_plan.get("quality_report")
    quality_report = quality_report if isinstance(quality_report, dict) else {}

    evidence = {
        "expected_status": {"declared": expected.expected_status, "actual": status},
        "required_keywords": {
            "required": list(expected.required_keywords),
            "hits": metrics["keyword_hits"],
            "occurrences": {
                keyword: _keyword_paths(raw_plan, keyword)
                for keyword in expected.required_keywords
            },
        },
        "required_activity_types": {
            "required": list(expected.required_activity_types),
            "present": sorted(_activity_types(raw_plan)),
            "hits": metrics["activity_type_hits"],
        },
        "budget_limit": {
            "max_budget": expected.max_budget,
            "total": metrics["budget_total"],
            "source": _budget_source(raw_plan),
        },
        "grounded_poi_ratio": {
            "ratio": metrics["grounded_poi_ratio"],
            "min_required": expected.min_grounded_poi_ratio,
            "nodes": _place_node_checks(raw_plan),
        },
        "timeline_feasibility": {
            "required_by_case": bool(expected.require_timeline_feasible),
            "feasible": metrics["timeline_feasible"],
            "node_checks": _timeline_node_checks(raw_plan),
        },
        "validator": {
            "required_by_case": bool(expected.require_validator_pass),
            "passed": metrics["validator_passed"],
            "score": metrics["validator_score"],
            "report": {
                key: quality_report.get(key)
                for key in ("passed", "score", "error_count", "warning_count")
            },
            "issues": list(quality_report.get("issues") or []),
        },
    }

    notes = {
        "required_keywords": "未要求关键词" if not expected.required_keywords else "",
        "required_activity_types": (
            "未要求活动类型" if not expected.required_activity_types else ""
        ),
        "budget_limit": (
            "未声明 max_budget —— 预算问题不会被这道题检查"
            if expected.max_budget is None
            else ""
        ),
        "grounded_poi_ratio": (
            "下限为 0.0 —— 等于不检查落地率"
            if expected.min_grounded_poi_ratio == 0
            else ""
        ),
        "timeline_feasibility": (
            ""
            if expected.require_timeline_feasible
            else "用例未声明 require_timeline_feasible —— 该项不计入验收"
        ),
        "validator": (
            ""
            if expected.require_validator_pass
            else "用例未声明 require_validator_pass —— 该项不计入验收"
        ),
    }

    # 可选门是否被用例声明。注意：是否参与验收**取决于用例声明**，
    # 而不是取决于原始值是真是假——未声明时 metrics 会把 checks 强制为 True，
    # 若按原始值判断就会把"没要求"误报成"参与并通过"。
    optional_required = {
        "timeline_feasibility": bool(expected.require_timeline_feasible),
        "validator": bool(expected.require_validator_pass),
    }

    gates: list = []
    for reason in ACCEPTANCE_FAILURE_ORDER:
        raw = reason_to_raw[reason]
        if reason in _OPTIONAL_GATES and not optional_required[reason]:
            # 用例未声明该门要求 → 不参与验收；原始值仍如实展示
            state = "waived" if raw is False else "none"
        elif reason in failures:
            state = "fail"
        elif raw is None:
            state = "none"
        else:
            state = "ok" if raw else "fail"
        gates.append(
            {
                "reason_code": reason,
                "label": GATE_LABELS[reason],
                "rule": GATE_RULES[reason],
                "raw": raw,
                "state": state,
                # 语义：这一门是否**参与**本次验收判定。
                # 参与 = 通过或失败（ok / fail）；不参与 = 豁免或未要求（waived / none）。
                # 注意不要把它读成"这门失败了"——那由 failed 表达。
                "participates_in_acceptance": state in ("ok", "fail"),
                "failed": state == "fail",
                "optional_gate": reason in _OPTIONAL_GATES,
                "note": notes.get(reason, ""),
                "evidence": evidence[reason],
            }
        )

    participating = [gate for gate in gates if gate["participates_in_acceptance"]]

    return {
        "gates": gates,
        "participating_gate_count": len(participating),
        "participating_gates": [gate["reason_code"] for gate in participating],
        "acceptance_passed": metrics["acceptance_passed"],
        "acceptance_failures": metrics["acceptance_failures"],
        "hard_constraints_passed": metrics["hard_constraints_passed"],
        "expected_declared": {
            "expected_status": expected.expected_status,
            "required_keywords": list(expected.required_keywords),
            "required_activity_types": list(expected.required_activity_types),
            "max_budget": expected.max_budget,
            "min_grounded_poi_ratio": expected.min_grounded_poi_ratio,
            "require_timeline_feasible": bool(expected.require_timeline_feasible),
            "require_validator_pass": bool(expected.require_validator_pass),
        },
    }


def _rate(values: Iterable[bool]) -> Optional[float]:
    items = list(values)
    return round(sum(1 for value in items if value) / len(items), 4) if items else None


def _percentile(values: list[float], percentile: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(percentile * len(ordered)) - 1)
    return round(ordered[index], 3)


def _aggregate_run_group(results: list[EvalRunResult]) -> dict:
    durations = [result.duration_ms for result in results]
    failure_counts = {
        reason: sum(
            reason in result.metrics.get("acceptance_failures", [])
            for result in results
        )
        for reason in ACCEPTANCE_FAILURE_ORDER
    }

    def observed(result: EvalRunResult, kind: str, key: str, default: Any = 0) -> Any:
        return result.observability.get(kind, {}).get(key, default)

    node_call_count = sum(
        int(observed(result, "node", "call_count")) for result in results
    )
    llm_call_count = sum(
        int(observed(result, "llm", "call_count")) for result in results
    )
    tool_session_count = sum(
        int(observed(result, "tool", "call_count")) for result in results
    )
    llm_error_count = sum(
        int(observed(result, "llm", "error_count")) for result in results
    )
    tool_error_count = sum(
        int(observed(result, "tool", "error_count")) for result in results
    )
    usage_reported_calls = sum(
        int(observed(result, "llm", "usage_reported_calls")) for result in results
    )
    observed_retry_count = sum(
        int(result.observability.get("observed_retry_count", 0))
        for result in results
    )
    llm_durations = [
        float(observed(result, "llm", "duration_ms", 0.0))
        for result in results
    ]
    token_count = (
        sum(int(observed(result, "llm", "token_count", 0)) for result in results)
        if llm_call_count and usage_reported_calls == llm_call_count
        else None
    )
    results_with_llm = [
        result
        for result in results
        if int(observed(result, "llm", "call_count")) > 0
    ]
    cost_values = [
        observed(result, "llm", "estimated_cost", None)
        for result in results_with_llm
        if observed(result, "llm", "estimated_cost", None) is not None
    ]
    estimated_cost = (
        round(sum(float(value) for value in cost_values), 8)
        if results_with_llm and len(cost_values) == len(results_with_llm)
        else None
    )
    observability = {
        "node_call_count": node_call_count,
        "llm_call_count": llm_call_count,
        "llm_error_count": llm_error_count,
        "tool_session_count": tool_session_count,
        "tool_error_count": tool_error_count,
        "observed_retry_count": observed_retry_count,
        "usage_reported_calls": usage_reported_calls,
        "usage_coverage": (
            round(usage_reported_calls / llm_call_count, 4)
            if llm_call_count
            else None
        ),
        "p50_llm_duration_ms": _percentile(llm_durations, 0.50),
        "p95_llm_duration_ms": _percentile(llm_durations, 0.95),
    }
    return {
        "run_count": len(results),
        "success_rate": _rate(result.status == "success" for result in results),
        "degraded_rate": _rate(result.status == "degraded" for result in results),
        "error_rate": _rate(result.status == "error" for result in results),
        "acceptance_rate": _rate(
            bool(result.metrics.get("acceptance_passed")) for result in results
        ),
        "hard_constraint_rate": _rate(
            bool(result.metrics.get("hard_constraints_passed")) for result in results
        ),
        "expected_status_rate": _rate(
            bool(result.metrics.get("expected_status_passed")) for result in results
        ),
        "budget_pass_rate": _rate(
            bool(result.metrics.get("budget_passed")) for result in results
        ),
        "grounding_pass_rate": _rate(
            bool(result.metrics.get("grounding_passed")) for result in results
        ),
        "timeline_feasible_rate": _rate(
            bool(result.metrics.get("timeline_feasible")) for result in results
        ),
        "validator_pass_rate": _rate(
            bool(result.metrics.get("validator_passed")) for result in results
        ),
        "acceptance_failure_counts": failure_counts,
        "p50_latency_ms": _percentile(durations, 0.50),
        "p95_latency_ms": _percentile(durations, 0.95),
        "token_count": token_count,
        "estimated_cost": estimated_cost,
        "observability": observability,
        "constraint_shadow": aggregate_constraint_shadows(
            result.constraint_shadow for result in results
        ),
    }


def aggregate_results(results: list[EvalRunResult]) -> dict:
    aggregates: dict[str, dict] = {}
    for mode in ("fast", "agent"):
        mode_results = [result for result in results if result.mode == mode]
        aggregate = _aggregate_run_group(mode_results)
        tags = sorted({tag for result in mode_results for tag in result.case_tags})
        aggregate["tag_slices"] = {
            tag: _aggregate_run_group(
                [result for result in mode_results if tag in result.case_tags]
            )
            for tag in tags
        }
        aggregates[mode] = aggregate
    return aggregates
