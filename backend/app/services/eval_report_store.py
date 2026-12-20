"""评测报告只读台账。

设计边界（与 Trace 观测查看器同源，但**隐私契约不同**）：

- **只读**：只列目录、读文件；不写入、不删除、不触发任何评测；
- **出口投影**：评测报告里最大的敏感面是每次运行的 ``plan``——它含 POI 名称、
  地址、精确坐标，以及可能回显的用户原话。本模块在出口统一**丢弃 plan 与 trace**，
  只保留数值指标、计数、判定布尔与码表；
- **隐私契约**：``benchmark_scalars_and_case_labels_only``——保留 case 标识、
  场景/区域标签、关键词命中情况（它们来自 benchmark 用例定义，不是用户输入），
  不含用户消息、POI 名称、地址与坐标；
- 路径安全：报告名必须匹配 ``<name>.json`` 且不含路径分隔符，解析后必须落在
  报告目录内，避免目录穿越。

为什么不复用 `.env` 的 Trace 令牌：读评测报告与读生产 Trace 是两种不同意图，
报告里没有生产运行的用户数据，因此本台账使用独立开关与独立令牌。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..config import get_settings

EVAL_PRIVACY_CONTRACT = "benchmark_scalars_and_case_labels_only"

REPORT_KIND_OFFLINE_REPLAY = "offline_replay_eval"
REPORT_KIND_ROUTE_EXPERIMENT = "route_quality_experiment"
REPORT_KIND_UNKNOWN = "unknown"

REPORT_KIND_LABELS: Dict[str, str] = {
    REPORT_KIND_OFFLINE_REPLAY: "离线固定回放评测",
    REPORT_KIND_ROUTE_EXPERIMENT: "在线路线质量实验",
    REPORT_KIND_UNKNOWN: "未识别的报告类型",
}

REPORT_KIND_DESCRIPTIONS: Dict[str, str] = {
    REPORT_KIND_OFFLINE_REPLAY: (
        "由 run_evals.py 产出。工具响应来自固定 fixture（回放到高德、记忆与真实性 "
        "Skill），外部世界被冻结，因此比较的是 Planner + LLM 在同一批用例上的表现；"
        "未命中的固定响应会记为 REPLAY_MISS 错误，不会被静默算成低分。"
    ),
    REPORT_KIND_ROUTE_EXPERIMENT: (
        "由 run_route_experiments.py 产出。使用真实供应商（高德 / LLM）跑路线质量"
        "实验，保留外部波动，因此同一用例的重复结果会有差异。"
    ),
    REPORT_KIND_UNKNOWN: (
        "该 JSON 缺少已知报告的特征字段，无法判定其评测类型。仍可查看原始结构摘要，"
        "但不应据此下结论。"
    ),
}

_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,126}\.json$")

_MAX_BYTES = 40 * 1024 * 1024
_MAX_REPORTS = 200
_CACHE_LIMIT = 32

# (path, mtime, size) -> payload，避免列表接口反复解析 ~1MB 的报告
_CACHE: Dict[Tuple[str, float, int], dict] = {}

_RUN_SCALAR_KEYS = (
    "case_id",
    "mode",
    "repetition",
    "status",
    "error_code",
    "duration_ms",
)

_METRIC_KEYS = (
    "expected_status_passed",
    "hard_constraints_passed",
    "keyword_hits",
    "activity_type_hits",
    "budget_total",
    "budget_passed",
    "grounded_poi_ratio",
    "grounding_passed",
    "timeline_feasible",
    "validator_passed",
    "validator_score",
    "acceptance_failures",
    "acceptance_passed",
    "token_count",
    "estimated_cost",
)

_REPLAY_KEYS = (
    "fixture_id",
    "configured_responses",
    "used_responses",
    "unused_responses",
    "search_calls",
    "search_hits",
    "discarded_memory_writes",
)

_OBSERVABILITY_KINDS = ("node", "llm", "tool")


# ---------------------------------------------------------------------------
# 目录与读取
# ---------------------------------------------------------------------------

def resolve_reports_dir() -> Path:
    """报告目录；未配置时取 <repo>/docs/current/eval-runs。"""
    configured = (get_settings().eval_reports_dir or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[3] / "docs" / "current" / "eval-runs"


def is_valid_report_name(name: str) -> bool:
    """只接受单层文件名，拒绝空值、分隔符与 ``..``。"""
    if not name or "/" in name or "\\" in name:
        return False
    if name in {".", ".."} or ".." in name:
        return False
    return bool(_NAME_PATTERN.match(name))


def _read_payload(path: Path) -> Optional[dict]:
    try:
        stat = path.stat()
    except OSError:
        return None
    if stat.st_size > _MAX_BYTES:
        return None
    key = (str(path), stat.st_mtime, stat.st_size)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if len(_CACHE) >= _CACHE_LIMIT:
        _CACHE.clear()
    _CACHE[key] = payload
    return payload


def reset_eval_report_cache_for_tests() -> None:
    """测试用：清空解析缓存。"""
    _CACHE.clear()


# ---------------------------------------------------------------------------
# 类型判定
# ---------------------------------------------------------------------------

def classify_report(payload: dict) -> str:
    """判定报告类型。只依据结构特征，不依据文件名。"""
    results = payload.get("results")
    if isinstance(results, list):
        first = results[0] if results else None
        if isinstance(payload.get("aggregates"), dict) and (
            first is None or (isinstance(first, dict) and "metrics" in first)
        ):
            return REPORT_KIND_OFFLINE_REPLAY
        if isinstance(payload.get("profile"), str):
            return REPORT_KIND_ROUTE_EXPERIMENT
    return REPORT_KIND_UNKNOWN


def _derive_profile(payload: dict, runs: List[dict]) -> Optional[str]:
    explicit = payload.get("profile")
    if isinstance(explicit, str) and explicit:
        return explicit
    if not runs:
        return None
    tags = [s for r in runs for s in (r.get("case_tags") or []) if isinstance(s, str)]
    if not tags:
        return None
    # smoke profile 只跑带 smoke 标签的用例；全带 smoke 即判定为 smoke。
    return "smoke" if all("smoke" in (r.get("case_tags") or []) for r in runs) else "full"


def _derive_repetitions(run_count: int, case_count: int, mode_count: int) -> Optional[int]:
    divisor = case_count * mode_count
    if divisor <= 0 or run_count % divisor:
        return None
    return run_count // divisor


# ---------------------------------------------------------------------------
# 描述与投影
# ---------------------------------------------------------------------------

def describe_report(
    name: str,
    payload: dict,
    *,
    size_bytes: int,
    modified_at: Optional[float],
) -> dict:
    """给出一份报告的元信息，含「这是什么类型的评测」。"""
    kind = classify_report(payload)
    runs = [r for r in (payload.get("results") or []) if isinstance(r, dict)]
    case_ids = {str(r.get("case_id")) for r in runs if r.get("case_id")}
    aggregates = payload.get("aggregates")
    modes = sorted(aggregates.keys()) if isinstance(aggregates, dict) else []
    if not modes:
        modes = sorted({str(r.get("mode")) for r in runs if r.get("mode")})

    acceptance: Dict[str, Any] = {}
    if isinstance(aggregates, dict):
        for mode, agg in aggregates.items():
            if isinstance(agg, dict):
                acceptance[str(mode)] = {
                    "acceptance_rate": agg.get("acceptance_rate"),
                    "run_count": agg.get("run_count"),
                    "p50_latency_ms": agg.get("p50_latency_ms"),
                    "p95_latency_ms": agg.get("p95_latency_ms"),
                    "success_rate": agg.get("success_rate"),
                    "degraded_rate": agg.get("degraded_rate"),
                    "error_rate": agg.get("error_rate"),
                }

    repetitions = _derive_repetitions(len(runs), len(case_ids), len(modes))
    stability = payload.get("case_stability")
    stability_assessable = None
    if isinstance(stability, dict):
        flags = [
            (s or {}).get("assessable_case_count") or 0
            for s in stability.values()
            if isinstance(s, dict)
        ]
        if flags:
            stability_assessable = sum(int(f) for f in flags) > 0

    return {
        "name": name,
        "kind": kind,
        "kind_label": REPORT_KIND_LABELS.get(kind, kind),
        "kind_description": REPORT_KIND_DESCRIPTIONS.get(kind, ""),
        "is_offline_replay": kind == REPORT_KIND_OFFLINE_REPLAY,
        "is_reproducible_externals": kind == REPORT_KIND_OFFLINE_REPLAY,
        "suite_id": payload.get("suite_id"),
        "schema_version": payload.get("schema_version"),
        "generated_at": payload.get("generated_at"),
        "profile": _derive_profile(payload, runs),
        "profile_derived": payload.get("profile") is None,
        "modes": modes,
        "case_count": len(case_ids),
        "run_count": len(runs),
        "repetitions": repetitions,
        "stability_assessable": stability_assessable,
        "acceptance": acceptance,
        "limitations_count": len(payload.get("limitations") or []),
        "size_bytes": size_bytes,
        "modified_at": modified_at,
        "available_sections": sorted(k for k in payload.keys()),
    }


def list_reports(limit: int = 50) -> List[dict]:
    """按修改时间倒序列出报告元信息。"""
    reports_dir = resolve_reports_dir()
    if not reports_dir.is_dir():
        return []
    entries: List[Tuple[float, dict]] = []
    for path in reports_dir.glob("*.json"):
        if not is_valid_report_name(path.name):
            continue
        payload = _read_payload(path)
        if payload is None:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append(
            (
                stat.st_mtime,
                describe_report(
                    path.name,
                    payload,
                    size_bytes=stat.st_size,
                    modified_at=stat.st_mtime,
                ),
            )
        )
    entries.sort(key=lambda item: item[0], reverse=True)
    return [descriptor for _, descriptor in entries[: min(limit, _MAX_REPORTS)]]


def load_report(name: str) -> Optional[dict]:
    """读取一份报告并返回 (descriptor, projected)。不存在或非法返回 None。"""
    if not is_valid_report_name(name):
        return None
    reports_dir = resolve_reports_dir()
    path = (reports_dir / name).resolve()
    try:
        path.relative_to(reports_dir.resolve())
    except ValueError:
        return None
    if not path.is_file():
        return None
    payload = _read_payload(path)
    if payload is None:
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    descriptor = describe_report(
        name,
        payload,
        size_bytes=stat.st_size,
        modified_at=stat.st_mtime,
    )
    return {"descriptor": descriptor, "data": project_report(payload)}


def _project_shadow(shadow: Any) -> dict:
    """影子：只保留标量与 *_code_counts 码表，丢弃候选 id / 求解器产物。"""
    if not isinstance(shadow, dict):
        return {}
    projected: Dict[str, Any] = {}
    for key, value in shadow.items():
        if value is None or isinstance(value, (str, int, float, bool)):
            projected[str(key)] = value
        elif isinstance(value, dict) and str(key).endswith("_code_counts"):
            projected[str(key)] = {
                str(k): v for k, v in value.items() if isinstance(v, int)
            }
    return projected


def _project_observability(observability: Any) -> dict:
    if not isinstance(observability, dict):
        return {}
    projected: Dict[str, Any] = {}
    for kind in _OBSERVABILITY_KINDS:
        block = observability.get(kind)
        if not isinstance(block, dict):
            continue
        projected[kind] = {
            "call_count": block.get("call_count"),
            "error_count": block.get("error_count"),
            "duration_ms": block.get("duration_ms"),
            "usage_coverage": block.get("usage_coverage"),
            "token_count": block.get("token_count"),
            "estimated_cost": block.get("estimated_cost"),
            # 组件名是代码标识，不含地点或用户身份
            "components": {
                str(name): {
                    "call_count": (info or {}).get("call_count"),
                    "error_count": (info or {}).get("error_count"),
                    "duration_ms": (info or {}).get("duration_ms"),
                }
                for name, info in (block.get("components") or {}).items()
                if isinstance(info, dict)
            },
        }
    if "observed_retry_count" in observability:
        projected["observed_retry_count"] = observability.get("observed_retry_count")
    return projected


def project_run(run: dict) -> dict:
    """单次运行的出口投影：显式白名单，**丢弃 plan 与 trace**。"""
    metrics = run.get("metrics")
    replay = run.get("replay")
    projected: Dict[str, Any] = {
        key: run.get(key) for key in _RUN_SCALAR_KEYS
    }
    projected["case_tags"] = [
        str(tag) for tag in (run.get("case_tags") or []) if isinstance(tag, str)
    ]
    projected["metrics"] = (
        {key: metrics.get(key) for key in _METRIC_KEYS}
        if isinstance(metrics, dict)
        else {}
    )
    if isinstance(replay, dict):
        replay_projection = {key: replay.get(key) for key in _REPLAY_KEYS}
        # 未命中列表与零结果列表可能带检索词，只回传条数
        replay_projection["miss_count"] = len(replay.get("misses") or [])
        replay_projection["zero_result_count"] = len(replay.get("zero_results") or [])
        projected["replay"] = replay_projection
    else:
        projected["replay"] = {}
    projected["observability"] = _project_observability(run.get("observability"))
    projected["constraint_shadow"] = _project_shadow(run.get("constraint_shadow"))
    return projected


def _project_stability(stability: Any) -> dict:
    if not isinstance(stability, dict):
        return {}
    projected: Dict[str, Any] = {}
    for mode, block in stability.items():
        if not isinstance(block, dict):
            continue
        item: Dict[str, Any] = {}
        for key, value in block.items():
            if value is None or isinstance(value, (str, int, float, bool)):
                item[str(key)] = value
            elif isinstance(value, dict) and str(key).endswith("_counts"):
                item[str(key)] = {
                    str(k): v for k, v in value.items() if isinstance(v, int)
                }
        # 逐 case 明细可能携带方案内容，出口不提供
        projected[str(mode)] = item
    return projected


def project_report(payload: dict) -> dict:
    """整份报告的出口投影。"""
    results = payload.get("results")
    projected: Dict[str, Any] = {
        "schema_version": payload.get("schema_version"),
        "suite_id": payload.get("suite_id"),
        "generated_at": payload.get("generated_at"),
        "profile": payload.get("profile"),
        "limitations": [
            str(item) for item in (payload.get("limitations") or [])
        ],
        "results": [
            project_run(run)
            for run in (results if isinstance(results, list) else [])
            if isinstance(run, dict)
        ],
        "aggregates": payload.get("aggregates") if isinstance(payload.get("aggregates"), dict) else {},
        "case_stability": _project_stability(payload.get("case_stability")),
        "privacy_contract": EVAL_PRIVACY_CONTRACT,
    }
    return projected


# ---------------------------------------------------------------------------
# 教学面：把一个用例从「题目」走到「判定」
#
# 与上面的投影面**刻意分开**：本段保留完整 plan，因为教学必须看到具体产出。
# 之所以可以保留：评测数据全是人工编写的合成数据——用例请求是手写的、
# fixture 是手工固定的、POI 来自 fixture 而不是真实用户流量。
# 响应里显式标注 contains_plan / data_scope，调用方必须知情。
# ---------------------------------------------------------------------------

FLOW_PRIVACY_CONTRACT = "benchmark_fixture_data_contains_plan"

# 教学链路响应的结构版本。前端据此判断"后端是否比页面旧"——
# 两侧都在演进，没有版本号时字段改名会直接让页面渲染崩溃。
FLOW_SCHEMA_VERSION = "eval-flow-v2"

_EVALS_DIR = Path(__file__).resolve().parents[2] / "evals"

_SUITE_RAW_CACHE: Dict[Tuple[str, float], Any] = {}
_FIXTURE_RAW_CACHE: Dict[Tuple[str, float], Any] = {}


def evals_dir() -> Path:
    """评测资产目录（backend/evals）。"""
    return _EVALS_DIR


def _load_json_cached(path: Path, cache: Dict[Tuple[str, float], Any]) -> Optional[Any]:
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime)
    if key in cache:
        return cache[key]
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if len(cache) >= 16:
        cache.clear()
    cache[key] = value
    return value


def load_report_raw(name: str) -> Optional[dict]:
    """原始报告（**含 plan**）。只供教学/解剖面使用，不要用于对外概览接口。"""
    path = None
    if is_valid_report_name(name):
        reports_dir = resolve_reports_dir()
        candidate = (reports_dir / name).resolve()
        try:
            candidate.relative_to(reports_dir.resolve())
        except ValueError:
            candidate = None  # type: ignore[assignment]
        if candidate is not None and candidate.is_file():
            path = candidate
    return _read_payload(path) if path is not None else None


def load_suite_for(suite_id: str):
    """按 suite_id 在 backend/evals/cases 下找到用例集（按内容匹配，不猜文件名）。"""
    from ..evaluation.runner import load_eval_suite

    cases_dir = _EVALS_DIR / "cases"
    if not cases_dir.is_dir() or not suite_id:
        return None
    for path in sorted(cases_dir.glob("*.json")):
        raw = _load_json_cached(path, _SUITE_RAW_CACHE)
        if not isinstance(raw, dict) or raw.get("suite_id") != suite_id:
            continue
        try:
            return load_eval_suite(path)
        except Exception:
            return None
    return None


def load_fixture_by_id(fixture_id: str) -> Optional[dict]:
    """按 fixture_id 在 backend/evals/fixtures 下找到 fixture。

    必须按 ID 取，不能按「城市 + 区域」猜：同一区域可能存在多个 fixture
    （例如上海浦东同时有 shanghai_pudong_v2 与非空的 shanghai_pudong_empty_v2）。
    """
    fixtures_dir = _EVALS_DIR / "fixtures"
    if not fixtures_dir.is_dir() or not fixture_id:
        return None
    for path in sorted(fixtures_dir.glob("*.json")):
        raw = _load_json_cached(path, _FIXTURE_RAW_CACHE)
        if not isinstance(raw, dict):
            continue
        for entry in raw.get("fixtures") or []:
            if isinstance(entry, dict) and entry.get("fixture_id") == fixture_id:
                return entry
    return None


def _fixture_view(fixture: dict, mode: str) -> dict:
    contexts = fixture.get("contexts")
    contexts = contexts if isinstance(contexts, dict) else {}
    ctx = contexts.get(mode)
    ctx = ctx if isinstance(ctx, dict) else {}
    candidates = ctx.get("poi_candidates")
    candidates = candidates if isinstance(candidates, dict) else {}

    groups = []
    for group, label in (("venues", "场所候选"), ("restaurants", "餐饮候选")):
        items = []
        for item in candidates.get(group) or []:
            if not isinstance(item, dict):
                continue
            items.append(
                {
                    "name": item.get("name"),
                    "type": item.get("type"),
                    "keyword": item.get("keyword"),
                    "category": item.get("category"),
                    "address": item.get("address"),
                    "distance": item.get("distance"),
                    "location": item.get("location"),
                }
            )
        groups.append(
            {"group": group, "label": label, "count": len(items), "items": items}
        )

    # 结构化候选与文本候选是两条链路的不同形态，必须分别陈述、不要互相推断：
    # 实测全部 fixture 中，poi_candidates（结构化）只出现在 fast 上下文；
    # agent 上下文的候选以 venue_results / restaurant_results 文本给出，由搜索 Agent 阅读。
    structured_modes: list = []
    for other_mode, other_ctx in contexts.items():
        other_ctx = other_ctx if isinstance(other_ctx, dict) else {}
        other_candidates = other_ctx.get("poi_candidates")
        other_candidates = other_candidates if isinstance(other_candidates, dict) else {}
        total = len(other_candidates.get("venues") or []) + len(
            other_candidates.get("restaurants") or []
        )
        if total:
            structured_modes.append(str(other_mode))

    return {
        "fixture_id": fixture.get("fixture_id"),
        "search_scope": fixture.get("search_scope"),
        "mode": mode,
        "available_modes": sorted(contexts.keys()),
        "venue_results_text": ctx.get("venue_results"),
        "restaurant_results_text": ctx.get("restaurant_results"),
        "weather_response": ctx.get("weather_response"),
        "availability_info": ctx.get("availability_info"),
        "candidate_groups": groups,
        "memory_context": fixture.get("memory_context"),
        # 本模式下结构化候选的条数（事实）
        "structured_candidate_total": sum(group["count"] for group in groups),
        # 本 fixture 中哪些模式提供结构化候选（事实，用于解释两条链路的形态差异）
        "structured_modes": sorted(structured_modes),
    }


_STATUS_BRANCHES = [
    {
        "id": "exception",
        "status": "error",
        "condition": "plan_activity 抛异常",
        "code": "planner_harness.py:40-42",
    },
    {
        "id": "invalid_result",
        "status": "error",
        "condition": "返回值不是 dict",
        "code": "planner_harness.py:45-47",
    },
    {
        "id": "control_stopped",
        "status": "degraded",
        "condition": "stop_requested（被取消 / 超 deadline）",
        "code": "planner_harness.py:48-56",
    },
    {
        "id": "fallback_plan",
        "status": "degraded",
        "condition": "plan['is_fallback'] 为真",
        "code": "planner_harness.py:57-58 + plan_outcome.py:12",
    },
    {
        "id": "default_success",
        "status": "success",
        "condition": "以上都不满足 → 兜底分支",
        "code": "planner_harness.py:59-60",
    },
]


def _status_decision(run: dict, plan: dict) -> dict:
    status = str(run.get("status") or "")
    error_code = run.get("error_code")
    present = "is_fallback" in plan
    value = plan.get("is_fallback")

    if status == "error":
        taken = "invalid_result" if error_code == "INVALID_PLAN_RESULT" else "exception"
    elif status == "degraded":
        taken = "fallback_plan" if value else "control_stopped"
    else:
        taken = "default_success"

    if taken == "default_success":
        explanation = (
            f"plan 里{'存在' if present else '不存在'} is_fallback 键"
            f"（plan.get('is_fallback') → {value!r}，为假），"
            "既没有抛异常也没有被取消/超时，因此掉进 success 兜底分支。"
            "注意：**质检结果完全不参与这个判定**——"
            "时间轴为空、质检报 error、score 很低，都不会改变它。"
        )
    elif taken == "fallback_plan":
        explanation = (
            "plan['is_fallback'] 为真，即 LLM 规划输出解析失败后退回了通用备用方案"
            "（plan_outcome.py:12 只看这一个字段）。"
        )
    elif taken == "control_stopped":
        explanation = "运行被取消或超出 deadline，属于协作式中断。"
    else:
        explanation = f"运行抛出了未捕获异常（error_code={error_code}）。"

    branches = [
        {**branch, "taken": branch["id"] == taken} for branch in _STATUS_BRANCHES
    ]
    return {
        "status": status,
        "error_code": error_code,
        "is_fallback_key_present": present,
        "is_fallback_value": value,
        "taken_branch": taken,
        "branches": branches,
        "explanation": explanation,
    }


def _flow_signals(plan: dict) -> dict:
    timeline = plan.get("timeline")
    timeline = timeline if isinstance(timeline, list) else []
    quality = plan.get("quality_report")
    quality = quality if isinstance(quality, dict) else {}
    place_nodes = [
        item
        for item in timeline
        if isinstance(item, dict)
        and str(item.get("activity_type", "")).lower() not in {"transport", "travel"}
    ]
    return {
        "timeline_node_count": len(timeline),
        "timeline_is_empty": not timeline,
        "quality_passed": quality.get("passed"),
        "quality_score": quality.get("score"),
        "quality_error_count": quality.get("error_count"),
        "quality_warning_count": quality.get("warning_count"),
        "poi_lock_report": plan.get("poi_lock_report"),
        "is_fallback_key_present": "is_fallback" in plan,
        "place_node_count": len(place_nodes),
        "place_nodes_locked": sum(
            1 for item in place_nodes if item.get("poi_grounding_status") == "locked"
        ),
        "place_nodes_uncertain": sum(
            1
            for item in place_nodes
            if item.get("requirement_match_status") == "uncertain"
        ),
    }


_FLOW_PLAN_KEYS = (
    "is_fallback",
    "fallback_reason",
    "model_version",
    "city",
    "district",
    "date",
    "group_type",
    "group_summary",
    "start_time",
    "end_time",
    "weather_summary",
    "budget",
    "timeline",
    "executable_actions",
    "share_message",
    "overall_tips",
    "quality_report",
    "poi_lock_report",
    "poi_candidate_summary",
    "parsed_intent",
    "scenario",
    "memory_context",
)


def build_case_flow(report_name: str, case_id: str, mode: str) -> Optional[dict]:
    """组装「一个用例 × 一种模式」的完整教学链路。"""
    from ..evaluation.metrics import explain_plan

    raw = load_report_raw(report_name)
    if raw is None:
        return None
    suite = load_suite_for(str(raw.get("suite_id") or ""))
    case = None
    if suite is not None:
        case = next((c for c in suite.cases if c.case_id == case_id), None)
    if case is None:
        return None

    run = next(
        (
            item
            for item in (raw.get("results") or [])
            if isinstance(item, dict)
            and item.get("case_id") == case_id
            and item.get("mode") == mode
        ),
        None,
    )
    if run is None:
        return None

    plan = run.get("plan")
    plan = plan if isinstance(plan, dict) else {}
    status = str(run.get("status") or "")
    explanation = explain_plan(case, plan, status)

    stored = run.get("metrics")
    stored = stored if isinstance(stored, dict) else {}
    drift_detected = (
        stored.get("acceptance_passed") != explanation["acceptance_passed"]
        or list(stored.get("acceptance_failures") or [])
        != list(explanation["acceptance_failures"])
    )

    fixture = load_fixture_by_id(case.fixture_id)
    replay = run.get("replay")
    replay = replay if isinstance(replay, dict) else {}

    return {
        "report_name": report_name,
        "suite_id": raw.get("suite_id"),
        "case": {
            "case_id": case.case_id,
            "description": case.description,
            "tags": list(case.tags),
            "modes": list(case.modes),
            "fixture_id": case.fixture_id,
            "request": case.request.model_dump(),
            "expected": case.expected.model_dump(),
        },
        "fixture": _fixture_view(fixture, mode) if fixture else None,
        "run": {
            "run_id": run.get("run_id"),
            "mode": run.get("mode"),
            "repetition": run.get("repetition"),
            "status": status,
            "error_code": run.get("error_code"),
            "duration_ms": run.get("duration_ms"),
            "observability": _project_observability(run.get("observability")),
            "replay": {
                "fixture_id": replay.get("fixture_id"),
                "configured_responses": replay.get("configured_responses"),
                "used_responses": replay.get("used_responses"),
                "unused_responses": replay.get("unused_responses"),
                "search_calls": replay.get("search_calls"),
                "search_hits": replay.get("search_hits"),
                "miss_count": len(replay.get("misses") or []),
                "discarded_memory_writes": replay.get("discarded_memory_writes"),
            },
        },
        "plan": {key: plan.get(key) for key in _FLOW_PLAN_KEYS},
        "signals": _flow_signals(plan),
        "gates": explanation["gates"],
        "verdict": {
            "acceptance_passed": explanation["acceptance_passed"],
            "acceptance_failures": explanation["acceptance_failures"],
            "hard_constraints_passed": explanation["hard_constraints_passed"],
        },
        "status_decision": _status_decision(run, plan),
        "metrics_drift": {
            "detected": drift_detected,
            "stored": {
                "acceptance_passed": stored.get("acceptance_passed"),
                "acceptance_failures": stored.get("acceptance_failures"),
            },
            "recomputed": {
                "acceptance_passed": explanation["acceptance_passed"],
                "acceptance_failures": explanation["acceptance_failures"],
            },
        },
        "contains_plan": True,
        "data_scope": "benchmark_fixture_data",
        "flow_schema_version": FLOW_SCHEMA_VERSION,
        "privacy_contract": FLOW_PRIVACY_CONTRACT,
    }
