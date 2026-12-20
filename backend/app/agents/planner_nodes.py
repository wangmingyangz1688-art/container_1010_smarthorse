"""Physical runtime boundary for typed Planner nodes."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol, Sequence

from app.domain.greedy_solver import solve_greedy
from app.domain.grounding_evidence import GroundingPlaceReceipt
from app.domain.route_draft import (
    build_selection_route_draft,
    project_route_draft,
)

from ..services.run_trace import get_current_run_trace
from .constraint_shadow_attribution import attribute_selection_context
from .constraint_shadow_comparison import (
    SHADOW_POLICY_VERSION,
    compare_selection_ids,
)
from .planning_problem_adapter import (
    adapt_agent_context_to_problem,
    adapt_fast_context_to_problem,
    production_candidate_selections,
)
from .planner_repair import (
    PlannerRepairRuntime,
    PlannerRepairServices,
)

from .run_state import (
    AgentRunState,
    ConstraintShadowArtifacts,
    GroundingArtifacts,
    IntentArtifacts,
    PlanGenerationArtifacts,
    PlanningContextArtifacts,
    PreparedPlanningInput,
    RepairArtifacts,
    ValidationArtifacts,
)


ObservedOperation = Callable[[str, Callable[[], Any]], Any]
AgentObserved = Callable[..., str]
ProgressReporter = Callable[[int, int, int, str], None]
AGENT_SHADOW_POLICY_VERSION = "agent-shadow-v1"


def _issue_codes(issues: Sequence[Any]) -> list[str]:
    """只提取 issue 的稳定分类码，绝不写入 message 文本。

    ``planner_quality`` 的 issue message 可能包含地点名称，因此观测投影
    只保留 category 与 severity。
    """
    codes: list[str] = []
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        category = str(issue.get("category") or "").strip()
        severity = str(issue.get("severity") or "").strip()
        if not category:
            continue
        code = f"{severity}:{category}" if severity else category
        if code not in codes:
            codes.append(code)
    return codes


def _issue_categories(issues: Sequence[Any]) -> list[str]:
    """按出现顺序列出 issue 类别，供查看器按类别聚合。"""
    categories: list[str] = []
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        category = str(issue.get("category") or "").strip()
        if category and category not in categories:
            categories.append(category)
    return categories


def _first_issue_code(issues: Sequence[Any]) -> str:
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        if str(issue.get("severity") or "") != "error":
            continue
        category = str(issue.get("category") or "").strip()
        if category:
            return category
    return ""


@dataclass(frozen=True, slots=True)
class PlannerNodeServices:
    """External functions used by Planner nodes, captured at runtime creation."""

    run_observed_operation: ObservedOperation
    run_agent_observed: AgentObserved
    sanitize_user_input: Callable[..., str]
    parse_time_intent: Callable[..., dict]
    safe_parse_json: Callable[[str], Optional[dict]]
    get_scenario_detector: Callable[[], Any]
    get_memory_service: Callable[[], Any]
    default_date: Callable[[], str]
    repair_min_remaining_seconds: float


class PlannerNodeHost(Protocol):
    """Explicit host capabilities required by the extracted node runtime."""

    intent_agent: Any
    planner_agent: Any

    def _new_repair_agent(self) -> Any: ...

    def _resolve_location_context(
        self,
        city: str,
        district: str,
        home_location: Optional[dict],
    ) -> tuple[str, str, dict]: ...

    def _fast_intent_with_llm(
        self,
        user_message: str,
        group_type_hint: str,
        group_info_hint: dict,
    ) -> dict: ...

    def _build_intent_query(
        self,
        user_message: str,
        city: str,
        district: str,
        date_str: str,
        start_time: str,
        duration_hours: int,
        group_type_hint: str,
        group_info_hint: dict,
    ) -> str: ...

    def _default_intent(
        self,
        group_type_hint: str,
        group_info_hint: dict,
    ) -> dict: ...

    def _apply_message_hard_requirements(
        self,
        parsed_intent: dict,
        user_message: str,
    ) -> dict: ...

    def _collect_planning_context_fast(self, **kwargs: Any) -> dict: ...

    def _collect_planning_context_parallel(self, **kwargs: Any) -> dict: ...

    def _create_fast_plan(self, **kwargs: Any) -> dict: ...

    def _enrich_plan_reasons(
        self,
        plan: dict,
        parsed_intent: dict,
        user_message: str,
    ) -> None: ...

    def _build_planner_query(self, **kwargs: Any) -> str: ...

    def _parse_plan_response(
        self,
        response: str,
        request: dict,
        parsed_intent: dict,
    ) -> dict: ...

    def _lock_agent_plan_to_real_pois(
        self,
        plan: dict,
        request: dict,
        parsed_intent: dict,
        *,
        poi_candidates: Optional[dict] = None,
        receipt_sink: Optional[Callable[[GroundingPlaceReceipt], None]] = None,
    ) -> None: ...

    def _trim_extra_nodes_after_hard_trip(
        self,
        plan: dict,
        parsed_intent: dict,
    ) -> None: ...

    def _build_exception_strategies(
        self,
        weather_summary: str,
        parsed_intent: dict,
    ) -> list[dict]: ...

    def _validate_plan_rules(
        self,
        plan: dict,
        request: dict,
        parsed_intent: dict,
    ) -> dict: ...


class PlannerNodeRuntime:
    """Runs extracted nodes without retaining request-scoped state."""

    __slots__ = ("_host", "_services")

    def __init__(
        self,
        host: PlannerNodeHost,
        *,
        services: PlannerNodeServices,
    ) -> None:
        self._host = host
        self._services = services

    def prepare_planning_input(
        self,
        request: dict,
        *,
        run_state: Optional[AgentRunState] = None,
    ) -> PreparedPlanningInput:
        """Normalize request facts once before entering Planner nodes."""
        city = request.get("city", "北京")
        district = request.get("district", "")
        user_message = request.get("message", "")
        date_str = request.get("date", self._services.default_date())
        start_time = request.get("start_time", "14:00")
        duration_hours = request.get("duration_hours", 4)
        group_type_hint = request.get("group_type", "")
        group_info_hint = request.get("group_info", {})
        planning_mode = request.get("planning_mode", "detailed")
        # 2026-06-04: 新增 fast/agent 执行模式，fast 默认服务比赛速度与地图准确性，agent 保留深度多智能体链路
        # 2026-06-05: 执行模式缺失时按规划模式兜底，避免旧前端缓存或重规划请求把“附近快排”误跑成深度 Agent/MCP 链路。
        default_execution_mode = (
            "fast" if planning_mode == "nearby_quick" else "agent"
        )
        execution_mode = request.get("execution_mode") or default_execution_mode
        if execution_mode not in ("fast", "agent"):
            execution_mode = default_execution_mode
        if run_state is not None:
            execution_mode = run_state.effective_execution_mode
        home_location = request.get("home_location")
        user_id = request.get("user_id", "demo_user")

        safe_message = self._services.sanitize_user_input(user_message)
        safe_city = self._services.sanitize_user_input(city, max_length=50)
        safe_district = self._services.sanitize_user_input(
            district,
            max_length=50,
        )
        # 2026-06-04: 附近快排有定位坐标时，自动反查城市/区域；城市不再必须由用户手填。
        safe_city, safe_district, location_resolved = (
            self._host._resolve_location_context(
                safe_city,
                safe_district,
                home_location,
            )
        )
        request["city"] = safe_city
        request["district"] = safe_district
        request["location_resolved"] = location_resolved

        # 2026-06-04: 附近快排优先从一句话里读取时间，如“下午1点到5点”
        time_intent = {
            "start_time": start_time,
            "duration_hours": duration_hours,
            "source": "request",
            "matched_text": "",
        }
        if planning_mode == "nearby_quick":
            time_intent = self._services.parse_time_intent(
                safe_message,
                fallback_start=start_time,
                fallback_duration=duration_hours,
            )
            start_time = time_intent["start_time"]
            duration_hours = time_intent["duration_hours"]
            if time_intent["source"] == "default" and start_time < "12:00":
                # 2026-06-05: 附近快排未明确说时间时，不沿用精细规划残留的上午时间，默认回到更符合本地活动的下午档。
                start_time = "14:00"
                time_intent["start_time"] = start_time
                time_intent["source"] = "nearby_default_afternoon"
            request["start_time"] = start_time
            request["duration_hours"] = duration_hours

        print(f"\n{'='*60}")
        print("[START] 开始多智能体协作规划本地活动...")
        print(f"规划模式: {planning_mode}")
        print(f"执行模式: {execution_mode}")
        print(f"用户消息: {safe_message}")
        print(f"城市: {safe_city}  区域: {safe_district}")
        print(
            f"日期: {date_str}  开始: {start_time}  "
            f"时长: {duration_hours}h"
        )
        if planning_mode == "nearby_quick":
            print(
                f"时间解析: {time_intent['source']} "
                f"{time_intent.get('matched_text', '')}"
            )
        if home_location:
            print(f"当前位置: {home_location}")
            print(f"定位反查: {location_resolved}")
        print(f"{'='*60}\n")

        prepared = PreparedPlanningInput(
            safe_message=safe_message,
            city=safe_city,
            district=safe_district,
            date=date_str,
            start_time=start_time,
            duration_hours=duration_hours,
            group_type_hint=group_type_hint,
            group_info_hint=group_info_hint,
            planning_mode=planning_mode,
            execution_mode=execution_mode,
            home_location=home_location,
            user_id=user_id,
            location_resolved=location_resolved,
            time_intent=time_intent,
        )
        if run_state is not None:
            run_state.prepared_input = prepared
        return prepared

    def run_intent(
        self,
        prepared: PreparedPlanningInput,
        *,
        request: dict,
        report: ProgressReporter,
        run_state: Optional[AgentRunState] = None,
    ) -> IntentArtifacts:
        """Resolve intent, scenario, and memory as one explicit logical node."""
        if run_state is not None:
            run_state.checkpoint("intent_resolution")
            run_state.mark_node_started("intent_resolution")

        report(1, 7, 5, "[BRAIN] 正在理解您的需求...")
        print("[BRAIN] 步骤1: 意图解析...")

        from app.models.planning_requirements import requirements_text, apply_requirements_to_intent
        requirement_context = requirements_text(request)
        intent_message = prepared.safe_message
        if request.get("requirement_snapshot"):
            intent_message += "\n当前执行的权威需求快照（只解析未结构化内容，不得用旧对话覆盖这些字段）：\n" + json.dumps(
                request["requirement_snapshot"]["request"], ensure_ascii=False)
        if requirement_context:
            intent_message += "\n当前有效需求（优先于旧需求，撤回的要求不要恢复）：\n" + requirement_context
        conversation = (request.get("planning_context") or {}).get("conversation")
        if conversation:
            intent_message += "\n用户协商记录（仅用于理解未修改需求；当前有效需求优先）：\n" + json.dumps(conversation, ensure_ascii=False)
        if request.get("previous_intent"):
            intent_message += "\n上一版意图仅作未修改部分的参考：" + json.dumps(request["previous_intent"], ensure_ascii=False)
        if prepared.execution_mode == "fast":
            # 2026-06-05: 极速模式使用轻量 LLM 抽取“本次硬需求”，比纯规则更准确，但不触发 MCP/深度搜索。
            parsed_intent = self._services.run_observed_operation(
                "planner.intent_parse",
                lambda: self._host._fast_intent_with_llm(
                    intent_message,
                    prepared.group_type_hint,
                    prepared.group_info_hint,
                ),
            )
            parsed_intent["_home_location"] = prepared.home_location
            print(
                "  [FAST] 硬需求: "
                f"活动={parsed_intent.get('hard_activity_keywords', [])} "
                f"餐饮={parsed_intent.get('hard_food_keywords', [])}"
            )
        else:
            intent_query = self._host._build_intent_query(
                intent_message,
                prepared.city,
                prepared.district,
                prepared.date,
                prepared.start_time,
                prepared.duration_hours,
                prepared.group_type_hint,
                prepared.group_info_hint,
            )
            intent_response = self._services.run_observed_operation(
                "planner.intent_parse",
                lambda: self._services.run_agent_observed(
                    self._host.intent_agent,
                    intent_query,
                    component="planner.llm.intent",
                    purpose="intent_parse",
                ),
            )
            parsed_intent = self._services.safe_parse_json(intent_response)

            if parsed_intent is None:
                print("  [WARN] 意图解析返回无法解析的JSON，使用默认意图")
                parsed_intent = self._host._default_intent(
                    prepared.group_type_hint,
                    prepared.group_info_hint,
                )

        # 2026-06-05: 从用户原话中二次提取“电影/烧烤”等本次硬需求，防止深度 Agent 被约会/记忆偏好带偏。
        parsed_intent = self._host._apply_message_hard_requirements(
            parsed_intent,
            prepared.safe_message,
        )
        parsed_intent = apply_requirements_to_intent(parsed_intent, request)
        # Explicitly confirmed form/session facts take precedence over LLM guesses.
        if request.get("group_size") is not None:
            parsed_intent["group_size"] = request["group_size"]
        if request.get("group_info"):
            parsed_intent["group_details"] = {
                **(parsed_intent.get("group_details") or {}), **request["group_info"],
            }
        # Both fast and Agent modes expose the same origin to retrieval ranking.
        parsed_intent["_home_location"] = prepared.home_location
        # 2026-06-06: 重排请求显式携带避开地点，后续搜索、POI 落地和 Planner 提示词都会使用。
        parsed_intent["avoid_places"] = request.get("avoid_places", []) or []

        # 2026-06-04: 场景识别独立化，作为记忆隔离和搜索/规划策略的统一入口
        scenario = self._services.get_scenario_detector().detect(
            prepared.safe_message,
            parsed_intent=parsed_intent,
            planning_mode=prepared.planning_mode,
        )
        parsed_intent["scenario"] = scenario

        # Optional memory must never prevent planning; only active, scene-scoped records are read.
        memory_context = {"used_labels": []}
        try:
            memory_service = self._services.get_memory_service()
            memory_context = memory_service.get_memory_context(prepared.user_id, scenario, request=request, intent=parsed_intent)
            memory_service.record_message_event(
                user_id=prepared.user_id, scenario=scenario, message=prepared.safe_message,
                session_id=request.get("session_id", ""),
            )
        except Exception:
            print("  [WARN] 偏好记忆暂不可用，本次规划继续")


        report(1, 7, 15, "[BRAIN] 需求理解完成")
        print(
            f"  解析意图: "
            f"{json.dumps(parsed_intent, ensure_ascii=False)[:300]}...\n"
        )
        print(f"  场景识别: {json.dumps(scenario, ensure_ascii=False)}")
        print(
            "  记忆命中: "
            f"{json.dumps(memory_context.get('used_labels', []), ensure_ascii=False)}\n"
        )

        artifacts = IntentArtifacts(
            parsed_intent=parsed_intent,
            scenario=scenario,
            memory_context=memory_context,
        )
        if run_state is not None:
            run_state.checkpoint("intent_resolution")
            run_state.intent_artifacts = artifacts
            run_state.mark_node_completed("intent_resolution")
        return artifacts

    def run_context(
        self,
        prepared: PreparedPlanningInput,
        intent_artifacts: IntentArtifacts,
        *,
        request: dict,
        report: ProgressReporter,
        run_state: Optional[AgentRunState] = None,
    ) -> PlanningContextArtifacts:
        """Collect external planning facts as one explicit logical node."""
        if run_state is not None:
            run_state.checkpoint("context_collection")
            run_state.mark_node_started("context_collection")

        # Search-only projection: never persist memory in parsed_intent/previous_intent.
        search_intent = {**intent_artifacts.parsed_intent, "_memory_read_context": intent_artifacts.memory_context}
        # 2026-06-04: fast 走高德结构化候选池并锁定真实坐标；agent 保留原多智能体搜索链路
        if prepared.execution_mode == "fast":
            context = self._services.run_observed_operation(
                "planner.context_collection",
                lambda: self._host._collect_planning_context_fast(
                    city=prepared.city,
                    district=prepared.district,
                    parsed_intent=search_intent,
                    start_time=prepared.start_time,
                    avoid_places=request.get("avoid_places", []),
                    report=report,
                ),
            )
        else:
            context = self._services.run_observed_operation(
                "planner.context_collection",
                lambda: self._host._collect_planning_context_parallel(
                    city=prepared.city,
                    district=prepared.district,
                    parsed_intent=search_intent,
                    start_time=prepared.start_time,
                    report=report,
                ),
            )

        from app.services.spatial_requirements import resolve_anchors, rank_spatial_candidates
        from app.services.amap_service import get_amap_service
        from app.agents.planner_poi_rules import _poi_to_candidate
        anchors = resolve_anchors(request, get_amap_service())
        if anchors:
            context["spatial_anchors"] = anchors
            from app.domain.requirement_contract import compile_requirements, retrieval_tasks
            tasks = retrieval_tasks(compile_requirements(request))[:2]
            for anchor in list(anchors.values())[:2]:
                for task in tasks:
                    category = "restaurant" if task["kind"] == "food" else "venue"
                    group = "restaurants" if category == "restaurant" else "venues"
                    pois = get_amap_service().search_poi_rest(anchor["name"] + " " + task["query"], request.get("city",""))
                    pool = context.setdefault("poi_candidates", {}).setdefault(group, [])
                    ids = {p.get("id") for p in pool}
                    pool.extend(_poi_to_candidate(p,task["query"],category) for p in pois if p.id not in ids and get_amap_service()._poi_has_planning_evidence(p))

        from app.services.memory_read import rank_candidates, candidate_memory_brief
        for group, category in (("venues", "venue"), ("restaurants", "restaurant")):
            candidates = context.get("poi_candidates", {}).get(group, [])
            memory_ranked = rank_candidates(
                intent_artifacts.memory_context, candidates, category, request)
            context.setdefault("poi_candidates", {})[group] = rank_spatial_candidates(
                memory_ranked, request, anchors)
        if anchors:
            # Agent generation consumes these strings; temporary context keys
            # alone are lost at the typed artifact boundary. Fast mode uses the
            # same final candidate pool directly.
            spatial_context = "\n空间参照地点（不是新增活动站点）：" + json.dumps(anchors, ensure_ascii=False)
            spatial_context += "\n候选按当前距离要求优先排序；直线远近仅辅助检索，路线距离或交通时间仍需按要求核验。"
            for field, group in (("venue_results", "venues"), ("restaurant_results", "restaurants")):
                context[field] += spatial_context + "\n补搜及排序后的真实候选：" + json.dumps(context["poi_candidates"].get(group, []), ensure_ascii=False)
        if intent_artifacts.memory_context.get("selected"):
            intent_artifacts.memory_context["prompt"] += "\n候选偏好证据：" + json.dumps(candidate_memory_brief(intent_artifacts.memory_context), ensure_ascii=False)
            if not anchors:
                context["venue_results"] += "\n偏好辅助排序后的真实候选（未知属性不得宣称满足）：" + json.dumps(context["poi_candidates"].get("venues", []), ensure_ascii=False)
                context["restaurant_results"] += "\n偏好辅助排序后的真实候选（未知属性不得宣称满足）：" + json.dumps(context["poi_candidates"].get("restaurants", []), ensure_ascii=False)
        artifacts = PlanningContextArtifacts(
            venue_results=context["venue_results"],
            restaurant_results=context["restaurant_results"],
            weather_response=context["weather_response"],
            availability_info=context["availability_info"],
            poi_candidates=context.get("poi_candidates", {}),
            fast_candidate_quality=context.get("fast_candidate_quality", {}),
            poi_candidate_evidence=context.get(
                "poi_candidate_evidence",
                {},
            ),
        )
        if prepared.execution_mode == "agent":
            self._emit_context_evidence(artifacts, prepared)
        if run_state is not None:
            run_state.checkpoint("context_collection")
            run_state.planning_context = artifacts
            run_state.mark_node_completed("context_collection")
        return artifacts

    @staticmethod
    def _emit_context_evidence(
        artifacts: PlanningContextArtifacts,
        prepared: PreparedPlanningInput,
    ) -> None:
        """Emit identity-free evidence availability for live diagnostics."""

        trace = get_current_run_trace()
        if trace is None:
            return
        evidence = artifacts.poi_candidate_evidence
        categories = evidence.get("categories", {})
        trace.emit(
            "planning_context_evidence_collected",
            "planner.context_evidence",
            status=(
                "ok"
                if evidence.get("status") in {"AVAILABLE", "PARTIAL"}
                else "skipped"
            ),
            metadata={
                "execution_mode": prepared.execution_mode,
                "evidence_status": evidence.get("status", "UNAVAILABLE"),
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
        )

    def run_plan_generation(
        self,
        prepared: PreparedPlanningInput,
        intent_artifacts: IntentArtifacts,
        context_artifacts: PlanningContextArtifacts,
        *,
        request: dict,
        report: ProgressReporter,
        run_state: Optional[AgentRunState] = None,
    ) -> PlanGenerationArtifacts:
        """Generate a fast deterministic or agent LLM plan."""
        if run_state is not None:
            run_state.checkpoint("plan_generation")
            run_state.mark_node_started("plan_generation")

        report(4, 7, 65, "[PLAN] 正在生成完整活动方案...")
        print("[PLAN] 步骤4: 生成活动方案...")

        if prepared.execution_mode == "fast":
            # 极速模式不再等待 Planner LLM，直接用真实 POI 候选池确定性排程。
            plan = self._services.run_observed_operation(
                "planner.plan_generation",
                lambda: self._host._create_fast_plan(
                    request=request,
                    parsed_intent=intent_artifacts.parsed_intent,
                    scenario=intent_artifacts.scenario,
                    memory_context=intent_artifacts.memory_context,
                    poi_candidates=context_artifacts.poi_candidates,
                    weather_response=context_artifacts.weather_response,
                    availability_info=context_artifacts.availability_info,
                ),
            )
            plan["time_intent"] = prepared.time_intent
            plan["execution_mode"] = prepared.execution_mode
            plan["poi_candidate_summary"] = {
                "venue_count": len(
                    context_artifacts.poi_candidates.get("venues", [])
                ),
                "restaurant_count": len(
                    context_artifacts.poi_candidates.get("restaurants", [])
                ),
                "location_locked": True,
                "low_candidate_quality": bool(
                    context_artifacts.fast_candidate_quality.get("low", False)
                ),
            }
            plan["scenario"] = intent_artifacts.scenario
            plan["memory_context"] = self.public_memory_context(
                prepared.user_id,
                intent_artifacts.memory_context,
            )
            self._host._enrich_plan_reasons(
                plan,
                intent_artifacts.parsed_intent,
                prepared.safe_message,
            )
            artifacts = PlanGenerationArtifacts(
                plan=plan,
                source="deterministic_fast",
                grounding_required=False,
            )
        else:
            planner_query = self._host._build_planner_query(
                city=prepared.city,
                district=prepared.district,
                date_str=prepared.date,
                start_time=prepared.start_time,
                duration_hours=prepared.duration_hours,
                user_message=prepared.safe_message,
                parsed_intent=intent_artifacts.parsed_intent,
                venue_results=context_artifacts.venue_results,
                restaurant_results=context_artifacts.restaurant_results,
                weather_info=context_artifacts.weather_response,
                availability_info=json.dumps(
                    context_artifacts.availability_info,
                    ensure_ascii=False,
                ),
                planning_mode=prepared.planning_mode,
                execution_mode=prepared.execution_mode,
                home_location=prepared.home_location,
                location_resolved=prepared.location_resolved,
                scenario=intent_artifacts.scenario,
                memory_context=intent_artifacts.memory_context,
            )
            if request.get("planning_context"):
                planner_query += "\n【本次会话与已确认修改】\n" + json.dumps(
                    request["planning_context"], ensure_ascii=False,
                )
                planner_query += "\n按本次修改理由调整；保留明确锁定的节点，不沿用已拒绝的地点。"
            planner_response = self._services.run_observed_operation(
                "planner.plan_generation",
                lambda: self._services.run_agent_observed(
                    self._host.planner_agent,
                    planner_query,
                    component="planner.llm.plan",
                    purpose="plan_generation",
                ),
            )

            report(4, 7, 76, "[PLAN] 正在解析方案数据...")
            print(f"  规划结果: {planner_response[:400]}...\n")

            plan = self._host._parse_plan_response(
                planner_response,
                request,
                intent_artifacts.parsed_intent,
            )
            plan["time_intent"] = prepared.time_intent
            plan["execution_mode"] = prepared.execution_mode
            plan["scenario"] = intent_artifacts.scenario
            plan["memory_context"] = self.public_memory_context(
                prepared.user_id,
                intent_artifacts.memory_context,
            )
            artifacts = PlanGenerationArtifacts(
                plan=plan,
                source="agent_llm",
                grounding_required=True,
            )

        shadow_artifacts = None
        if run_state is not None and prepared.execution_mode == "fast":
            shadow_artifacts = self._run_constraint_shadow(
                prepared=prepared,
                intent_artifacts=intent_artifacts,
                context_artifacts=context_artifacts,
                plan=plan,
                request=request,
            )

        if run_state is not None:
            run_state.checkpoint("plan_generation")
            if shadow_artifacts is not None:
                run_state.constraint_shadow = deepcopy(shadow_artifacts)
            run_state.plan_generation = deepcopy(artifacts)
            run_state.mark_node_completed("plan_generation")
        return artifacts

    @staticmethod
    def _run_constraint_shadow(
        *,
        prepared: PreparedPlanningInput,
        intent_artifacts: IntentArtifacts,
        context_artifacts: PlanningContextArtifacts,
        plan: dict[str, Any],
        request: dict[str, Any],
        production_grounding_receipts: Sequence[
            GroundingPlaceReceipt
        ] = (),
    ) -> ConstraintShadowArtifacts:
        """Evaluate the P4 baseline without changing the production plan."""

        policy_version = (
            SHADOW_POLICY_VERSION
            if prepared.execution_mode == "fast"
            else AGENT_SHADOW_POLICY_VERSION
        )
        if prepared.execution_mode == "agent" and (
            context_artifacts.poi_candidate_evidence.get("status")
            not in {"AVAILABLE", "PARTIAL"}
        ):
            artifacts = ConstraintShadowArtifacts(
                status="skipped",
                policy_version=policy_version,
                reason_code="STRUCTURED_CANDIDATES_UNAVAILABLE",
            )
            PlannerNodeRuntime._emit_constraint_shadow(artifacts, prepared)
            return artifacts

        try:
            adapter = (
                adapt_fast_context_to_problem
                if prepared.execution_mode == "fast"
                else adapt_agent_context_to_problem
            )
            adaptation = adapter(
                prepared=prepared,
                intent_artifacts=intent_artifacts,
                context_artifacts=context_artifacts,
                request=request,
            )
            solve_result = solve_greedy(adaptation.problem)
            production_selections = production_candidate_selections(plan)
            production_ids = tuple(
                candidate_id for candidate_id, _category in production_selections
            )
            production_categories = tuple(
                category for _candidate_id, category in production_selections
            )
            selected_ids = tuple(
                selection.candidate_id
                for selection in solve_result.selections
            )
            production_route_draft = build_selection_route_draft(
                adaptation.problem,
                production_ids,
                source="production",
                supplemental_locations={
                    receipt.candidate_id: receipt.location
                    for receipt in production_grounding_receipts
                },
            )
            shadow_route_draft = build_selection_route_draft(
                adaptation.problem,
                selected_ids,
                source="shadow",
            )
            selection_comparison = (
                compare_selection_ids(selected_ids, production_ids)
                if solve_result.status == "feasible"
                else None
            )
            selection_attribution = attribute_selection_context(
                catalog_candidates=adaptation.problem.candidates,
                shadow_selections=solve_result.selections,
                production_ids=production_ids,
                production_categories=production_categories,
            )
            artifacts = ConstraintShadowArtifacts(
                status="evaluated",
                policy_version=policy_version,
                problem=adaptation.problem,
                solve_result=solve_result,
                production_candidate_ids=production_ids,
                selection_matches=(
                    selection_comparison.exact_match
                    if selection_comparison
                    else None
                ),
                selection_comparison=selection_comparison,
                selection_attribution=selection_attribution,
                mapping_issue_codes=adaptation.mapping_issue_codes,
                candidate_admission=adaptation.candidate_admission,
                requirement_admission=adaptation.requirement_admission,
                production_route_draft=production_route_draft,
                shadow_route_draft=shadow_route_draft,
            )
        except Exception:
            artifacts = ConstraintShadowArtifacts(
                status="failed",
                policy_version=policy_version,
                reason_code="CONSTRAINT_SHADOW_FAILED",
            )
        PlannerNodeRuntime._emit_constraint_shadow(artifacts, prepared)
        return artifacts

    @staticmethod
    def _emit_constraint_shadow(
        artifacts: ConstraintShadowArtifacts,
        prepared: PreparedPlanningInput,
    ) -> None:
        trace = get_current_run_trace()
        if trace is None:
            return
        solve_result = artifacts.solve_result
        problem = artifacts.problem
        attribution = artifacts.selection_attribution
        trace.emit(
            "constraint_shadow_completed",
            "planner.constraint_shadow",
            status={
                "evaluated": "ok",
                "skipped": "skipped",
                "failed": "error",
            }[artifacts.status],
            error_code=artifacts.reason_code,
            metadata={
                "execution_mode": prepared.execution_mode,
                "shadow_status": artifacts.status,
                "policy_version": artifacts.policy_version,
                "requirement_count": len(problem.requirements) if problem else 0,
                "candidate_count": len(problem.candidates) if problem else 0,
                "solve_status": solve_result.status if solve_result else None,
                "selection_count": (
                    len(solve_result.selections) if solve_result else 0
                ),
                "violation_codes": sorted(
                    {item.code for item in solve_result.violations}
                ) if solve_result else [],
                "selection_matches": artifacts.selection_matches,
                "selection_comparison_code": (
                    artifacts.selection_comparison.code
                    if artifacts.selection_comparison
                    else None
                ),
                "shadow_selection_count": (
                    artifacts.selection_comparison.shadow_selection_count
                    if artifacts.selection_comparison
                    else 0
                ),
                "production_selection_count": (
                    artifacts.selection_comparison.production_selection_count
                    if artifacts.selection_comparison
                    else len(artifacts.production_candidate_ids)
                ),
                "selection_overlap_count": (
                    artifacts.selection_comparison.overlap_count
                    if artifacts.selection_comparison
                    else 0
                ),
                "catalog_attribution_code": (
                    attribution.catalog_attribution_code
                    if attribution
                    else None
                ),
                "production_catalog_member_count": (
                    attribution.production_catalog_member_count
                    if attribution
                    else 0
                ),
                "production_outside_catalog_count": (
                    attribution.production_outside_catalog_count
                    if attribution
                    else 0
                ),
                "category_sequence_matches": (
                    attribution.category_sequence_matches
                    if attribution
                    else None
                ),
                "category_comparison_code": (
                    attribution.category_comparison_code
                    if attribution
                    else None
                ),
                "mapping_issue_codes": list(artifacts.mapping_issue_codes),
                "candidate_admission": [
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
                    for item in artifacts.candidate_admission
                ],
                "requirement_admission": [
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
                    for item in artifacts.requirement_admission
                ],
                "route_readiness": {
                    "production": (
                        project_route_draft(artifacts.production_route_draft)
                        if artifacts.production_route_draft
                        else {}
                    ),
                    "shadow": (
                        project_route_draft(artifacts.shadow_route_draft)
                        if artifacts.shadow_route_draft
                        else {}
                    ),
                },
            },
        )

    def run_grounding(
        self,
        prepared: PreparedPlanningInput,
        intent_artifacts: IntentArtifacts,
        generation_artifacts: PlanGenerationArtifacts,
        *,
        context_artifacts: Optional[PlanningContextArtifacts] = None,
        request: dict,
        run_state: Optional[AgentRunState] = None,
    ) -> GroundingArtifacts:
        """Ground an agent-generated plan to real POIs and enrich it."""
        if prepared.execution_mode != "agent":
            raise RuntimeError("independent grounding is only valid for agent mode")
        if run_state is not None:
            run_state.checkpoint("poi_grounding")
            run_state.mark_node_started("poi_grounding")

        plan = generation_artifacts.plan
        from app.domain.action_consistency import capture_booking_links, synchronize_grounded_bookings
        booking_links = capture_booking_links(plan)
        effective_context = context_artifacts or (
            run_state.planning_context if run_state is not None else None
        )
        plan["parsed_intent"] = deepcopy(intent_artifacts.parsed_intent)
        provider_receipts: list[GroundingPlaceReceipt] = []
        self._services.run_observed_operation(
            "planner.poi_grounding",
            lambda: self._host._lock_agent_plan_to_real_pois(
                plan,
                request,
                intent_artifacts.parsed_intent,
                poi_candidates=(
                    effective_context.poi_candidates
                    if effective_context is not None
                    else {}
                ),
                receipt_sink=provider_receipts.append,
            ),
        )
        synchronize_grounded_bookings(plan, booking_links)
        self._host._trim_extra_nodes_after_hard_trip(
            plan,
            intent_artifacts.parsed_intent,
        )
        plan["exception_strategies"] = self._host._build_exception_strategies(
            plan.get("weather_summary", ""),
            intent_artifacts.parsed_intent,
        )
        self._host._enrich_plan_reasons(
            plan,
            intent_artifacts.parsed_intent,
            prepared.safe_message,
        )

        shadow_artifacts = self._run_constraint_shadow(
            prepared=prepared,
            intent_artifacts=intent_artifacts,
            context_artifacts=(
                effective_context
                if effective_context is not None
                else PlanningContextArtifacts(
                    venue_results="",
                    restaurant_results="",
                    weather_response="",
                    availability_info={},
                    poi_candidates={},
                    fast_candidate_quality={},
                    poi_candidate_evidence={"status": "UNAVAILABLE"},
                )
            ),
            plan=plan,
            request=request,
            production_grounding_receipts=tuple(provider_receipts),
        )

        artifacts = GroundingArtifacts(
            plan=plan,
            strategy="agent_real_poi",
            provider_receipts=tuple(provider_receipts),
        )
        if run_state is not None:
            run_state.checkpoint("poi_grounding")
            run_state.constraint_shadow = deepcopy(shadow_artifacts)
            run_state.grounding = deepcopy(artifacts)
            run_state.mark_node_completed("poi_grounding")
        return artifacts

    def run_validation(
        self,
        prepared: PreparedPlanningInput,
        intent_artifacts: IntentArtifacts,
        plan: dict,
        *,
        request: dict,
        report: ProgressReporter,
        run_state: Optional[AgentRunState] = None,
    ) -> ValidationArtifacts:
        """Run the existing rule validator without adding repair behavior."""
        if run_state is not None:
            run_state.checkpoint("validation")
            run_state.mark_node_started("validation")

        from app.domain.plan_identity import ensure_timeline_item_ids
        ensure_timeline_item_ids(plan)
        report(5, 7, 84, "[CHECK] 正在进行规则质检...")
        quality_report = self._services.run_observed_operation(
            "planner.validator",
            lambda: self._host._validate_plan_rules(
                plan,
                request,
                intent_artifacts.parsed_intent,
            ),
        )
        plan["quality_report"] = quality_report
        if intent_artifacts.memory_context.get("policy_version"):
            from app.services.memory_read import finalize_memory
            plan["memory_context"] = finalize_memory(intent_artifacts.memory_context, plan)

        # 规则质检结论过去只以终端 print 出现（连 issue 明细都没有），
        # 观测层必须拿到 passed/score/issue 分类与错误码。
        trace = get_current_run_trace()
        if trace is not None:
            issues = quality_report.get("issues") or []
            trace.emit(
                "planner_quality_checked",
                "planner.validator",
                status="ok" if quality_report.get("passed") else "error",
                error_code=(
                    None
                    if quality_report.get("passed")
                    else str(_first_issue_code(issues) or "PLAN_QUALITY_NOT_PASSED")
                ),
                metadata={
                    "execution_mode": prepared.execution_mode,
                    "passed": bool(quality_report.get("passed")),
                    "score": quality_report.get("score"),
                    "issue_count": len(issues),
                    "error_codes": _issue_codes(issues),
                    "error_category": _issue_categories(issues),
                    "warning_count": quality_report.get("warning_count"),
                },
            )

        if prepared.execution_mode == "fast":
            report(6, 7, 92, "[CHECK] 极速模式跳过 LLM 语义质检")
            llm_quality_report = {
                "enabled": False,
                "message": "极速模式为确定性排程，跳过 LLM 语义质检以满足速度约束",
            }
            plan["llm_quality_report"] = llm_quality_report
            report(7, 7, 100, "[OK] 极速活动方案生成完成！")
            print(
                "  [FAST] 确定性方案完成: "
                f"score={quality_report['score']} "
                f"issues={len(quality_report['issues'])}"
            )
        else:
            print(
                "  规则质检: "
                f"passed={quality_report['passed']} "
                f"score={quality_report['score']} "
                f"issues={len(quality_report['issues'])}"
            )
            report(6, 7, 92, "[CHECK] 规则质检完成，语义质检节点已预留")
            llm_quality_report = {
                "enabled": False,
                "message": "LLM 语义质检节点已预留，下一步接入",
            }
            plan["llm_quality_report"] = llm_quality_report
            report(7, 7, 100, "[OK] 活动方案生成完成！")
            print(f"{'='*60}")
            print("[OK] 活动方案生成完成!")
            print(f"{'='*60}\n")

        artifacts = ValidationArtifacts(
            quality_report=quality_report,
            llm_quality_report=llm_quality_report,
        )
        if run_state is not None:
            run_state.checkpoint("validation")
            run_state.validation = deepcopy(artifacts)
            run_state.mark_node_completed("validation")
        return artifacts

    def run_repair(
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
        """Delegate the canary to its isolated request-stateless runtime."""

        return PlannerRepairRuntime(
            self._host,
            services=PlannerRepairServices(
                run_observed_operation=(
                    self._services.run_observed_operation
                ),
                run_agent_observed=self._services.run_agent_observed,
                safe_parse_json=self._services.safe_parse_json,
                run_constraint_shadow=self._run_constraint_shadow,
                min_remaining_seconds=(
                    self._services.repair_min_remaining_seconds
                ),
            ),
        ).run(
            prepared,
            intent_artifacts,
            context_artifacts,
            plan,
            validation_artifacts,
            request=request,
            run_state=run_state,
        )

    @staticmethod
    def public_memory_context(
        user_id: str,
        memory_context: dict,
    ) -> dict:
        """Keep the existing response-safe memory projection in one place."""
        if memory_context.get("policy_version"):
            result = deepcopy(memory_context)
            result.pop("prompt", None)
            return result
        return {
            "user_id": user_id,
            "scenario": memory_context.get("scenario"),
            "used_labels": memory_context.get("used_labels", []),
            "stable_preferences": memory_context.get("stable_preferences", []),
            "scenario_preferences": memory_context.get(
                "scenario_preferences",
                [],
            ),
            "object_memories": memory_context.get("object_memories", []),
        }
