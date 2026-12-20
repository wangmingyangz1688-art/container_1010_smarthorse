#!/usr/bin/env python3
"""对比两份评测报告，量化"改代码"的效果。

用法:
    python diff_evals.py <baseline.json> <change.json> [--validator-tolerance 5]

设计边界:
- 纯只读：读两份报告，不改任何文件、不触发评测。
- 对比粒度: 逐 case×mode×repetition 标量 + 按 mode 的汇总。
- 容忍度: 只有 validator_score 有 LLM 抖动，差 <= tolerance 视为"无变化"；
  其余标量（budget_score/budget_total/grounded_poi_ratio）确定性，精确对比。
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from typing import Any, Dict, Optional

# 逐 case 对比的"合理性"信号（花费金额 budget_total 是参考，不进信号）
SCALAR_FIELDS = (
    "budget_score",
    "keyword_score",
    "activity_type_score",
    "timeline_score",
    "grounding_score",
    "validator_score",
)

# 有 LLM 抖动的字段 -> 容忍度（validator 5 分，后续可能改）
TOLERANT_FIELDS = {"validator_score"}


def _load(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _index(report: Dict[str, Any]) -> Dict[tuple, Dict[str, Any]]:
    return {
        (r["case_id"], r["mode"], r.get("repetition", 1)): r
        for r in report.get("results", [])
    }


def _num(value: Any) -> Optional[float]:
    return None if value is None else float(value)


def _changed(a: Any, b: Any, field: str, tolerance: float) -> bool:
    if field in TOLERANT_FIELDS:
        if a is None or b is None:
            return a != b
        return abs(_num(a) - _num(b)) > tolerance
    return a != b


def _median(values) -> Optional[float]:
    return statistics.median(values) if values else None


def _p95(values) -> Optional[float]:
    if not values:
        return None
    return sorted(values)[min(len(values) - 1, int(len(values) * 0.95))]


def _aggregate(report: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    by_mode: Dict[str, Dict[str, Any]] = {}
    for r in report.get("results", []):
        mode = r.get("mode", "?")
        d = by_mode.setdefault(
            mode,
            {
                "durations": [],
                "fails": Counter(),
                "budget_scores": [],
                "budget_totals": [],
                "validator_scores": [],
                "accepted": 0,
                "total": 0,
            },
        )
        d["durations"].append(r.get("duration_ms") or 0)
        d["total"] += 1
        metrics = r.get("metrics") or {}
        if metrics.get("acceptance_passed"):
            d["accepted"] += 1
        for reason in metrics.get("acceptance_failures") or []:
            d["fails"][reason] += 1
        if metrics.get("budget_score") is not None:
            d["budget_scores"].append(metrics["budget_score"])
        if metrics.get("budget_total") is not None:
            d["budget_totals"].append(metrics["budget_total"])
        if metrics.get("validator_score") is not None:
            d["validator_scores"].append(metrics["validator_score"])
    return by_mode


def _print_per_case(base_idx, change_idx, tolerance: float) -> bool:
    keys = sorted(set(base_idx) & set(change_idx))
    printed = False
    for key in keys:
        b_run, c_run = base_idx[key], change_idx[key]
        b_m, c_m = b_run.get("metrics") or {}, c_run.get("metrics") or {}
        diffs = []
        if b_run.get("status") != c_run.get("status"):
            diffs.append(f"status {b_run.get('status')}→{c_run.get('status')}")
        if b_m.get("acceptance_failures") != c_m.get("acceptance_failures"):
            diffs.append(
                f"失败门 {b_m.get('acceptance_failures')}→{c_m.get('acceptance_failures')}"
            )
        for field in SCALAR_FIELDS:
            if _changed(b_m.get(field), c_m.get(field), field, tolerance):
                diffs.append(f"{field} {b_m.get(field)}→{c_m.get(field)}")
        # 逐 case 耗时变化（相对变化 >20% 才显示，过滤 LLM 噪声）
        b_dur = b_run.get("duration_ms")
        c_dur = c_run.get("duration_ms")
        if b_dur and c_dur and b_dur > 0:
            rel = (c_dur - b_dur) / b_dur
            if abs(rel) > 0.20:
                diffs.append(f"耗时 {b_dur / 1000:.1f}s→{c_dur / 1000:.1f}s({rel:+.0%})")
        if diffs:
            if not printed:
                print(f"{'case':<26}{'mode':<6}{'差异'}")
                printed = True
            print(f"{key[0]:<26}{key[1]:<6}{'; '.join(diffs)}")
    if not printed:
        print("（逐 case 无变化）")
    return printed


def _print_aggregate(base_agg, change_agg) -> None:
    print(f"{'指标':<24}{'基线':>12}{'本次':>12}{'变化':>12}")
    for mode in sorted(set(base_agg) & set(change_agg)):
        b, c = base_agg[mode], change_agg[mode]
        print(f"-- {mode} --")
        ar_b, ar_c = b["accepted"] / b["total"], c["accepted"] / c["total"]
        print(f"{'acceptance_rate':<24}{ar_b:>12.3f}{ar_c:>12.3f}{ar_c - ar_b:>+12.3f}")

        mb_b, mb_c = _median(b["budget_scores"]), _median(c["budget_scores"])
        print(f"{'budget_score 中位数':<24}{str(mb_b):>12}{str(mb_c):>12}{'':>12}")

        mt_b, mt_c = _median(b["budget_totals"]), _median(c["budget_totals"])
        print(f"{'花费金额中位数（参考）':<24}{str(mt_b):>12}{str(mt_c):>12}{'':>12}")

        mv_b, mv_c = _median(b["validator_scores"]), _median(c["validator_scores"])
        print(f"{'validator_score 中位数':<24}{str(mv_b):>12}{str(mv_c):>12}{'':>12}")

        for reason in sorted(set(b["fails"]) | set(c["fails"])):
            fb, fc = b["fails"].get(reason, 0), c["fails"].get(reason, 0)
            if fb != fc:
                print(f"{'失败门 ' + reason:<24}{fb:>12}{fc:>12}{fc - fb:>+12}")


def main() -> int:
    parser = argparse.ArgumentParser(description="对比两份评测报告")
    parser.add_argument("baseline", help="基线报告 JSON 路径")
    parser.add_argument("change", help="变更后报告 JSON 路径")
    parser.add_argument(
        "--validator-tolerance",
        type=float,
        default=5.0,
        help="validator_score 差异小于等于此值视为无变化（默认 5）",
    )
    args = parser.parse_args()

    base = _load(args.baseline)
    change = _load(args.change)
    base_idx, change_idx = _index(base), _index(change)

    if set(base_idx) != set(change_idx):
        only_base = sorted(set(base_idx) - set(change_idx))
        only_change = sorted(set(change_idx) - set(base_idx))
        print(f"[WARN] 两份报告的 case 集不一致")
        if only_base:
            print(f"  仅基线有: {only_base[:10]}")
        if only_change:
            print(f"  仅本次有: {only_change[:10]}")

    print("=== 逐 case 差异（只列有变化的）===")
    _print_per_case(base_idx, change_idx, args.validator_tolerance)

    print("\n=== 汇总对比 ===")
    _print_aggregate(_aggregate(base), _aggregate(change))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
