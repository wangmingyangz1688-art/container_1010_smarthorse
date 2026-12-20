"""两份评测报告的对比计算（供 CLI 与 API 共用）。

只读两份报告里的标量（status / acceptance_failures / 各 0-100 分数 / duration），
**不触碰 plan 与 trace**，因此可安全用于对外接口。
"""

from __future__ import annotations

import statistics
from collections import Counter
from typing import Any, Optional

# 逐 case 对比的"合理性"信号（花费金额 budget_total 是参考，不进信号）
SCALAR_FIELDS = (
    "budget_score",
    "keyword_score",
    "activity_type_score",
    "timeline_score",
    "grounding_score",
    "validator_score",
)

# 有 LLM 抖动的字段 -> 容忍度（validator 5 分）
TOLERANT_FIELDS = {"validator_score"}

# 逐 case 耗时：相对变化超过此比例才视为"变了"（过滤 LLM 噪声）
DURATION_TOLERANCE = 0.20


def _index(report: dict) -> dict:
    return {
        (r["case_id"], r["mode"], r.get("repetition", 1)): r
        for r in report.get("results", [])
    }


def _changed(a: Any, b: Any, field: str, tolerance: float) -> bool:
    if field in TOLERANT_FIELDS:
        if a is None or b is None:
            return a != b
        try:
            return abs(float(a) - float(b)) > tolerance
        except (TypeError, ValueError):
            return a != b
    return a != b


def _median(values) -> Optional[float]:
    return statistics.median(values) if values else None


def _p95(values) -> Optional[float]:
    if not values:
        return None
    return sorted(values)[min(len(values) - 1, int(len(values) * 0.95))]


def _group(report: dict) -> dict:
    by_mode: dict = {}
    for r in report.get("results", []):
        mode = r.get("mode", "?")
        d = by_mode.setdefault(
            mode,
            {
                "accepted": 0,
                "total": 0,
                "durations": [],
                "fails": Counter(),
                "budget_totals": [],
                "scores": {field: [] for field in SCALAR_FIELDS},
            },
        )
        d["total"] += 1
        metrics = r.get("metrics") or {}
        if metrics.get("acceptance_passed"):
            d["accepted"] += 1
        for reason in metrics.get("acceptance_failures") or []:
            d["fails"][reason] += 1
        d["durations"].append(r.get("duration_ms") or 0)
        if metrics.get("budget_total") is not None:
            d["budget_totals"].append(metrics["budget_total"])
        for field in SCALAR_FIELDS:
            if metrics.get(field) is not None:
                d["scores"][field].append(metrics[field])
    return by_mode


def _meta(report: dict) -> dict:
    return {
        "suite_id": report.get("suite_id"),
        "generated_at": report.get("generated_at"),
        "run_count": len(report.get("results", [])),
    }


def compute_diff(
    baseline: dict,
    change: dict,
    validator_tolerance: float = 5.0,
    duration_tolerance: float = DURATION_TOLERANCE,
) -> dict:
    base_idx = _index(baseline)
    change_idx = _index(change)

    per_case = []
    for key in sorted(set(base_idx) & set(change_idx)):
        b_run, c_run = base_idx[key], change_idx[key]
        b_m, c_m = b_run.get("metrics") or {}, c_run.get("metrics") or {}
        changes = []
        if b_run.get("status") != c_run.get("status"):
            changes.append(
                {
                    "field": "status",
                    "baseline": b_run.get("status"),
                    "change": c_run.get("status"),
                }
            )
        if b_m.get("acceptance_failures") != c_m.get("acceptance_failures"):
            changes.append(
                {
                    "field": "acceptance_failures",
                    "baseline": b_m.get("acceptance_failures"),
                    "change": c_m.get("acceptance_failures"),
                }
            )
        for field in SCALAR_FIELDS:
            if _changed(b_m.get(field), c_m.get(field), field, validator_tolerance):
                changes.append(
                    {
                        "field": field,
                        "baseline": b_m.get(field),
                        "change": c_m.get(field),
                    }
                )
        b_dur, c_dur = b_run.get("duration_ms"), c_run.get("duration_ms")
        if b_dur and c_dur and b_dur > 0:
            rel = (c_dur - b_dur) / b_dur
            if abs(rel) > duration_tolerance:
                changes.append(
                    {
                        "field": "duration_ms",
                        "baseline": b_dur,
                        "change": c_dur,
                        "relative": round(rel, 4),
                    }
                )
        if changes:
            per_case.append({"case_id": key[0], "mode": key[1], "changes": changes})

    base_g, change_g = _group(baseline), _group(change)
    aggregate = {}
    for mode in sorted(set(base_g) & set(change_g)):
        b, c = base_g[mode], change_g[mode]
        rows = []
        ar_b, ar_c = b["accepted"] / b["total"], c["accepted"] / c["total"]
        rows.append(
            {
                "metric": "acceptance_rate",
                "baseline": round(ar_b, 4),
                "change": round(ar_c, 4),
                "delta": round(ar_c - ar_b, 4),
            }
        )
        for field in SCALAR_FIELDS:
            rows.append(
                {
                    "metric": f"{field}_median",
                    "baseline": _median(b["scores"][field]),
                    "change": _median(c["scores"][field]),
                }
            )
        rows.append(
            {
                "metric": "budget_total_median",
                "baseline": _median(b["budget_totals"]),
                "change": _median(c["budget_totals"]),
            }
        )
        for reason in sorted(set(b["fails"]) | set(c["fails"])):
            fb, fc = b["fails"].get(reason, 0), c["fails"].get(reason, 0)
            if fb != fc:
                rows.append(
                    {
                        "metric": f"fail_{reason}",
                        "baseline": fb,
                        "change": fc,
                        "delta": fc - fb,
                    }
                )
        aggregate[mode] = rows

    return {
        "baseline": _meta(baseline),
        "change": _meta(change),
        "per_case": per_case,
        "aggregate": aggregate,
        "changed_case_count": len(per_case),
    }
