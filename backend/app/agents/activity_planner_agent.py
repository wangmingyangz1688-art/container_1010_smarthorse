"""
多智能体本地活动规划系统

Agent 编排：
  用户消息 → 意图解析Agent → [场所搜索Agent ∥ 餐厅搜索Agent ∥ 天气Agent] → 规划Agent → 方案
  用户确认 → 执行Agent → 预约/下单结果
"""

import json
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from hello_agents import SimpleAgent
from .run_control import RunControlInterrupted
from .run_state import (
    AgentRunState,
    GroundingArtifacts,
    IntentArtifacts,
    PlanGenerationArtifacts,
    PlanningContextArtifacts,
    PreparedPlanningInput,
    RepairArtifacts,
    ValidationArtifacts,
)
from .fast_planner import FastPlannerRuntime, FastPlannerServices
from .planner_context import (
    PlannerContextRuntime,
    PlannerContextServices,
)
from .planner_execution import (
    PlannerExecutionRuntime,
    PlannerExecutionServices,
    build_fallback_action,
    pick_activity_fallback_name,
    pick_fallback_restaurant_name,
    pick_free_activity_name,
)
from .planner_grounding import (
    PlannerGroundingRuntime,
    PlannerGroundingServices,
)
from .planner_intent import (
    PlannerIntentRuntime,
    PlannerIntentServices,
)
from .planner_nodes import PlannerNodeRuntime, PlannerNodeServices
from .planner_repair import REPAIR_AGENT_PROMPT
from .planner_parsing import (
    _aggressive_repair,
    _extract_json,
    _infer_hour,
    _normalize_cn_number,
    _repair_truncated_json,
    _safe_parse_json,
    parse_time_intent_from_message,
    sanitize_user_input,
)
from .planner_poi_rules import (
    _append_unique,
    _apply_candidate_to_plan_item,
    _candidate_actual_text,
    _candidate_matches_keyword,
    _canonical_hard_trip_items,
    _message_has_positive_trigger,
    _derive_actual_poi_tags,
    _expected_hard_keyword_for_item,
    _hard_requirement_covered,
    _has_valid_location,
    _is_avoided_place,
    _is_generic_place_name,
    _is_poi_domain_tag,
    _keyword_aliases,
    _location_to_dict,
    _normalize_place_key,
    _offset_location,
    _plan_item_matches_keyword,
    _poi_to_candidate,
)
from .planner_prompts import (
    INTENT_AGENT_PROMPT,
    PLANNER_AGENT_PROMPT,
    RESTAURANT_SEARCH_AGENT_PROMPT,
    VENUE_SEARCH_AGENT_PROMPT,
    WEATHER_AGENT_PROMPT,
    build_intent_query,
    build_planner_query,
)
from .planner_response import (
    PlannerResponseRuntime,
    PlannerResponseServices,
)
from .planner_quality import (
    annotate_timeline_hard_expectations,
    build_exception_strategies,
    enrich_plan_reasons,
    trim_extra_nodes_after_hard_trip,
    validate_plan_rules,
)
from ..config import get_settings
from ..services.llm_service import get_llm
from ..services.memory_service import get_memory_service
from ..services.run_trace import (
    get_current_run_trace,
    observed_span,
    propagate_run_trace,
)
from ..services.scenario_detector import get_scenario_detector
from ..services.amap_service import get_amap_service
from ..skills.place_authenticity import get_place_authenticity_skill
from ..models.schemas import Location

# ---------------------------------------------------------------------------
# 辅助工具
# ---------------------------------------------------------------------------

def _extract_llm_usage(response: Any) -> dict:
    """Read provider-reported usage without estimating tokens from text."""
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage")
    if usage is None:
        response_metadata = getattr(response, "response_metadata", None)
        if isinstance(response_metadata, dict):
            usage = response_metadata.get("usage") or response_metadata.get(
                "token_usage"
            )
    if hasattr(usage, "model_dump"):
        usage = usage.model_dump()
    if not isinstance(usage, dict):
        return {
            "usage_reported": False,
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "estimated_cost": None,
        }

    def read_number(*keys: str) -> Optional[float]:
        for key in keys:
            value = usage.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return value
        return None

    prompt_tokens = read_number("prompt_tokens", "input_tokens")
    completion_tokens = read_number("completion_tokens", "output_tokens")
    total_tokens = read_number("total_tokens")
    if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
        total_tokens = prompt_tokens + completion_tokens
    estimated_cost = read_number("estimated_cost", "cost")
    usage_reported = total_tokens is not None
    return {
        "usage_reported": usage_reported,
        "prompt_tokens": int(prompt_tokens) if prompt_tokens is not None else None,
        "completion_tokens": (
            int(completion_tokens) if completion_tokens is not None else None
        ),
        "total_tokens": int(total_tokens) if total_tokens is not None else None,
        "estimated_cost": (
            float(estimated_cost) if estimated_cost is not None else None
        ),
    }


def _run_agent_observed(
    agent: SimpleAgent,
    query: str,
    *,
    component: str,
    purpose: str,
) -> Any:
    llm = getattr(agent, "llm", None)
    metadata = {
        "purpose": purpose,
        "provider": getattr(llm, "provider", None),
        "model": getattr(llm, "model", None),
        "usage_reported": False,
        "prompt_tokens": None,
        "completion_tokens": None,
        "total_tokens": None,
        "estimated_cost": None,
        "observed_retries": 0,
    }
    with observed_span(component, kind="llm", metadata=metadata) as details:
        response = agent.run(query)
        details.update(_extract_llm_usage(response))
        return response


def _run_observed_operation(
    component: str,
    callback: Callable[[], Any],
    *,
    kind: str = "node",
    metadata: Optional[dict] = None,
) -> Any:
    with observed_span(component, kind=kind, metadata=metadata):
        return callback()


def _observed_context_task(component: str, callback: Callable[[], Any]) -> Any:
    return _run_observed_operation(
        component,
        callback,
        kind="tool",
        metadata={"observed_retries": 0, "scope": "project_boundary"},
    )


# ============================================================================
# 多智能体活动规划系统
# ============================================================================

class MultiAgentActivityPlanner:
    """多智能体本地活动规划系统"""

    def __init__(self):
        print("[INIT] 开始初始化多智能体本地活动规划系统...")  # 2026-06-03 修复：emoji 编码

        try:
            settings = get_settings()
            self.llm = get_llm()

            # ---------- 意图解析 Agent（纯 LLM，不需要工具） ----------
            print("  - 创建意图解析Agent...")
            self.intent_agent = SimpleAgent(
                name="意图解析专家",
                llm=self.llm,
                system_prompt=INTENT_AGENT_PROMPT
            )

            # 2026-06-05: 搜索/天气工具 Agent 改为懒初始化，fast 模式不触发 MCP/uvx 启动成本
            self.amap_tool = None
            self.venue_agent = None
            self.restaurant_agent = None
            self.weather_agent = None

            # ---------- 规划 Agent（纯 LLM） ----------
            print("  - 创建活动规划Agent...")
            self.planner_agent = SimpleAgent(
                name="活动规划专家",
                llm=self.llm,
                system_prompt=PLANNER_AGENT_PROMPT
            )
            # 2026-06-04: 普通 Agent 模式搜索结果短期缓存，减少重复演示和重新规划时的高德/MCP 等待
            self._search_cache: Dict[str, str] = {}
            self._search_cache_lock = threading.Lock()

            print(f"[OK] 多智能体本地活动规划系统初始化成功")
            print(f"   意图解析Agent: 纯LLM")
            print(f"   搜索/天气Agent: 懒初始化（仅深度思考模式启用）")
            print(f"   活动规划Agent: 纯LLM")

        except Exception as e:
            print(f"[ERR] 多智能体系统初始化失败: {str(e)}")
            import traceback
            traceback.print_exc()
            raise

    def _ensure_tool_agents(self) -> None:
        """2026-06-05: 深度思考模式按需初始化 MCP 搜索/天气 Agent，快速模式完全跳过。"""
        if self.venue_agent and self.restaurant_agent and self.weather_agent:
            return

        print("  - 深度模式首次启用，正在初始化共享MCP工具和搜索Agent...")
        from ..services.amap_service import get_amap_service
        self.amap_tool = get_amap_service().get_agent_tool()

        self.venue_agent = SimpleAgent(
            name="场所搜索专家",
            llm=self.llm,
            system_prompt=VENUE_SEARCH_AGENT_PROMPT
        )
        self.venue_agent.add_tool(self.amap_tool, auto_expand=False)

        self.restaurant_agent = SimpleAgent(
            name="餐厅搜索专家",
            llm=self.llm,
            system_prompt=RESTAURANT_SEARCH_AGENT_PROMPT
        )
        self.restaurant_agent.add_tool(self.amap_tool, auto_expand=False)

        self.weather_agent = SimpleAgent(
            name="天气查询专家",
            llm=self.llm,
            system_prompt=WEATHER_AGENT_PROMPT
        )
        self.weather_agent.add_tool(self.amap_tool, auto_expand=False)

    def _new_tool_search_agent(self, category: str) -> SimpleAgent:
        """Create one history-isolated Agent for one concurrent POI search."""
        self._ensure_tool_agents()
        if category == "venue":
            name = "场所搜索专家"
            prompt = VENUE_SEARCH_AGENT_PROMPT
        elif category == "restaurant":
            name = "餐厅搜索专家"
            prompt = RESTAURANT_SEARCH_AGENT_PROMPT
        else:
            raise ValueError(f"unsupported search Agent category: {category}")
        agent = SimpleAgent(
            name=name,
            llm=self.llm,
            system_prompt=prompt,
        )
        agent.add_tool(self.amap_tool, auto_expand=False)
        return agent

    def new_execution_planner(self) -> "MultiAgentActivityPlanner":
        """Create one history-isolated Planner for one harness execution.

        The process-level object remains the owner of reusable infrastructure,
        while every LLM Agent that can accumulate ``SimpleAgent._history`` is
        recreated here. The shared search cache contains provider results only,
        never chat messages.
        """

        planner = object.__new__(type(self))
        planner.llm = self.llm
        planner.intent_agent = SimpleAgent(
            name="意图解析专家",
            llm=self.llm,
            system_prompt=INTENT_AGENT_PROMPT,
        )
        planner.planner_agent = SimpleAgent(
            name="活动规划专家",
            llm=self.llm,
            system_prompt=PLANNER_AGENT_PROMPT,
        )
        planner.amap_tool = None
        planner.venue_agent = None
        planner.restaurant_agent = None
        planner.weather_agent = None
        planner._search_cache = self._search_cache
        planner._search_cache_lock = self._search_cache_lock
        planner._execution_scoped = True
        return planner

    # ------------------------------------------------------------------
    # 核心方法：生成活动方案
    # ------------------------------------------------------------------

    def plan_activity(
        self,
        request: dict,
        progress_callback: Optional[Callable[[dict], None]] = None,
        *,
        run_state: Optional[AgentRunState] = None,
    ) -> dict:
        """
        使用多智能体协作生成本地活动方案。

        Args:
            request: ActivityRequest 的字典形式，包含:
                - message: 用户自然语言输入
                - city: 城市
                - district: 区域(可选)
                - date: 日期 YYYY-MM-DD
                - start_time: 开始时间 HH:MM (默认 14:00)
                - duration_hours: 可用时长 (默认 4)
                - group_type: family/friends (可选，Agent 也会自动识别)
                - group_info: 附加群体信息 (可选)
            progress_callback: SSE 进度回调
            run_state: Harness 创建的请求级状态；直接调用时可为空

        Returns:
            完整的活动方案字典
        """

        def _report(step: int, total: int, percent: int, message: str):
            if progress_callback:
                progress_callback({
                    "type": "progress",
                    "step": step,
                    "total": total,
                    "percent": percent,
                    "message": message
                })

        try:
            prepared = self._prepare_planning_input(
                request,
                run_state=run_state,
            )

            intent_artifacts = self._run_intent_node(
                prepared,
                request=request,
                report=_report,
                run_state=run_state,
            )

            context_artifacts = self._run_context_node(
                prepared,
                intent_artifacts,
                request=request,
                report=_report,
                run_state=run_state,
            )

            generation_artifacts = self._run_plan_generation_node(
                prepared,
                intent_artifacts,
                context_artifacts,
                request=request,
                report=_report,
                run_state=run_state,
            )
            plan = generation_artifacts.plan

            if plan.get("is_fallback"):
                _report(
                    7,
                    7,
                    100,
                    "[WARN] 方案数据解析失败，已进入降级状态",
                )
                # 提前返回会跳过 grounding 与 validation 两个节点。这条降级
                # 过去只存在于终端 print，观测层必须如实记录跳过了什么。
                trace = get_current_run_trace()
                if trace is not None:
                    trace.emit(
                        "planner_degraded",
                        "planner.plan_generation",
                        status="degraded",
                        error_code=str(
                            plan.get("fallback_reason")
                            or "PLANNER_FALLBACK_PLAN"
                        ),
                        metadata={
                            "execution_mode": prepared.execution_mode,
                            "reason_code": str(
                                plan.get("fallback_reason")
                                or "PLANNER_FALLBACK_PLAN"
                            ),
                            "skipped_nodes": (
                                ["poi_grounding", "validation"]
                                if prepared.execution_mode == "agent"
                                else ["validation"]
                            ),
                            "completed_nodes": (
                                list(run_state.completed_nodes)
                                if run_state is not None
                                else []
                            ),
                        },
                    )
                return plan

            if prepared.execution_mode == "agent":
                grounding_artifacts = self._run_grounding_node(
                    prepared,
                    intent_artifacts,
                    generation_artifacts,
                    context_artifacts=context_artifacts,
                    request=request,
                    run_state=run_state,
                )
                plan = grounding_artifacts.plan

            validation_artifacts = self._run_validation_node(
                prepared,
                intent_artifacts,
                plan,
                request=request,
                report=_report,
                run_state=run_state,
            )
            if (
                prepared.execution_mode == "agent"
                and get_settings().planner_agent_repair_enabled
            ):
                self._run_repair_node(
                    prepared,
                    intent_artifacts,
                    context_artifacts,
                    plan,
                    validation_artifacts,
                    request=request,
                    run_state=run_state,
                )
            return plan

        except RunControlInterrupted as exc:
            print(
                "[WARN] 规划按运行控制停止: "
                f"{exc.error_code} node={exc.node or 'between_nodes'}"
            )
            trace = get_current_run_trace()
            if trace is not None:
                trace.emit(
                    "planner_degraded",
                    "planner.control",
                    status="degraded",
                    error_code=exc.error_code,
                    metadata={
                        "reason_code": exc.reason,
                        "node": exc.node or "",
                        "execution_mode": (
                            run_state.effective_execution_mode
                            if run_state is not None
                            else request.get("execution_mode", "")
                        ),
                        "completed_nodes": (
                            list(run_state.completed_nodes)
                            if run_state is not None
                            else []
                        ),
                    },
                )
            return self._create_fallback_plan(
                {**request, "fallback_reason": exc.reason}
            )
        except Exception as e:
            print(f"[ERR] 生成活动方案失败: {str(e)}")
            import traceback
            traceback.print_exc()
            # API 路由会把通用 fallback 统一转换为 PLAN_DEGRADED；
            # 此处不再向 SSE 队列写入包含内部异常文本的提前 error。
            # 但观测层必须知道这次规划其实失败了（只留异常类型名，不留原文）。
            trace = get_current_run_trace()
            if trace is not None:
                trace.emit(
                    "planner_degraded",
                    "planner.exception",
                    status="error",
                    error_code=type(e).__name__,
                    metadata={
                        "reason_code": "planner_exception",
                        "execution_mode": (
                            run_state.effective_execution_mode
                            if run_state is not None
                            else request.get("execution_mode", "")
                        ),
                        "completed_nodes": (
                            list(run_state.completed_nodes)
                            if run_state is not None
                            else []
                        ),
                        "active_node": (
                            run_state.active_node or ""
                            if run_state is not None
                            else ""
                        ),
                    },
                )
            return self._create_fallback_plan({**request, "fallback_reason": "planner_exception"})

    def _prepare_planning_input(
        self,
        request: dict,
        *,
        run_state: Optional[AgentRunState] = None,
    ) -> PreparedPlanningInput:
        """Compatibility wrapper around the extracted node runtime."""
        return self._planner_node_runtime().prepare_planning_input(
            request,
            run_state=run_state,
        )

    def _run_intent_node(
        self,
        prepared: PreparedPlanningInput,
        *,
        request: dict,
        report: Callable[[int, int, int, str], None],
        run_state: Optional[AgentRunState] = None,
    ) -> IntentArtifacts:
        """Compatibility wrapper around the extracted node runtime."""
        return self._planner_node_runtime().run_intent(
            prepared,
            request=request,
            report=report,
            run_state=run_state,
        )

    def _run_context_node(
        self,
        prepared: PreparedPlanningInput,
        intent_artifacts: IntentArtifacts,
        *,
        request: dict,
        report: Callable[[int, int, int, str], None],
        run_state: Optional[AgentRunState] = None,
    ) -> PlanningContextArtifacts:
        """Compatibility wrapper around the extracted node runtime."""
        return self._planner_node_runtime().run_context(
            prepared,
            intent_artifacts,
            request=request,
            report=report,
            run_state=run_state,
        )

    def _run_plan_generation_node(
        self,
        prepared: PreparedPlanningInput,
        intent_artifacts: IntentArtifacts,
        context_artifacts: PlanningContextArtifacts,
        *,
        request: dict,
        report: Callable[[int, int, int, str], None],
        run_state: Optional[AgentRunState] = None,
    ) -> PlanGenerationArtifacts:
        """Compatibility wrapper around the extracted node runtime."""
        return self._planner_node_runtime().run_plan_generation(
            prepared,
            intent_artifacts,
            context_artifacts,
            request=request,
            report=report,
            run_state=run_state,
        )

    def _run_grounding_node(
        self,
        prepared: PreparedPlanningInput,
        intent_artifacts: IntentArtifacts,
        generation_artifacts: PlanGenerationArtifacts,
        *,
        context_artifacts: Optional[PlanningContextArtifacts] = None,
        request: dict,
        run_state: Optional[AgentRunState] = None,
    ) -> GroundingArtifacts:
        """Compatibility wrapper around the extracted node runtime."""
        return self._planner_node_runtime().run_grounding(
            prepared,
            intent_artifacts,
            generation_artifacts,
            context_artifacts=context_artifacts,
            request=request,
            run_state=run_state,
        )

    def _run_validation_node(
        self,
        prepared: PreparedPlanningInput,
        intent_artifacts: IntentArtifacts,
        plan: dict,
        *,
        request: dict,
        report: Callable[[int, int, int, str], None],
        run_state: Optional[AgentRunState] = None,
    ) -> ValidationArtifacts:
        """Compatibility wrapper around the extracted node runtime."""
        return self._planner_node_runtime().run_validation(
            prepared,
            intent_artifacts,
            plan,
            request=request,
            report=report,
            run_state=run_state,
        )

    def _run_repair_node(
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
        """Compatibility wrapper around the bounded repair canary."""

        return self._planner_node_runtime().run_repair(
            prepared,
            intent_artifacts,
            context_artifacts,
            plan,
            validation_artifacts,
            request=request,
            run_state=run_state,
        )

    def _new_repair_agent(self) -> SimpleAgent:
        """Create one history-isolated LLM Agent for one repair attempt."""

        return SimpleAgent(
            name="活动方案修复专家",
            llm=self.llm,
            system_prompt=REPAIR_AGENT_PROMPT,
        )

    def _planner_node_runtime(self) -> PlannerNodeRuntime:
        """Build a stateless runtime with the current observable callbacks."""
        configured = get_settings()
        return PlannerNodeRuntime(
            self,
            services=PlannerNodeServices(
                run_observed_operation=_run_observed_operation,
                run_agent_observed=_run_agent_observed,
                sanitize_user_input=sanitize_user_input,
                parse_time_intent=parse_time_intent_from_message,
                safe_parse_json=_safe_parse_json,
                get_scenario_detector=get_scenario_detector,
                get_memory_service=get_memory_service,
                default_date=lambda: datetime.now().strftime("%Y-%m-%d"),
                repair_min_remaining_seconds=(
                    configured.planner_agent_repair_min_remaining_seconds
                ),
            ),
        )

    def _fast_planner_runtime(self) -> FastPlannerRuntime:
        """Build a request-stateless fast planning domain runtime."""
        return FastPlannerRuntime(
            self,
            services=FastPlannerServices(
                run_agent_observed=_run_agent_observed,
                safe_parse_json=_safe_parse_json,
                default_date=lambda: datetime.now().strftime("%Y-%m-%d"),
                new_plan_id=lambda prefix: (
                    f"plan_{prefix}_"
                    f"{datetime.now().strftime('%Y%m%d%H%M%S')}_"
                    f"{uuid.uuid4().hex[:6]}"
                ),
            ),
        )

    def _planner_context_runtime(self) -> PlannerContextRuntime:
        """Build a request-stateless planning context runtime."""
        from ..services.mock_service import get_mock_service

        return PlannerContextRuntime(
            self,
            services=PlannerContextServices(
                get_amap_service=get_amap_service,
                get_mock_service=get_mock_service,
                run_agent_observed=_run_agent_observed,
                observed_context_task=_observed_context_task,
                propagate_run_trace=propagate_run_trace,
                location_to_dict=_location_to_dict,
                location_factory=Location,
                poi_to_candidate=_poi_to_candidate,
                is_avoided_place=_is_avoided_place,
                has_valid_location=_has_valid_location,
                search_cache=self._search_cache,
                search_cache_lock=self._search_cache_lock,
            ),
        )

    def _planner_intent_runtime(self) -> PlannerIntentRuntime:
        """Build a request-stateless intent-domain runtime."""
        return PlannerIntentRuntime(
            self,
            services=PlannerIntentServices(
                run_agent_observed=_run_agent_observed,
                safe_parse_json=_safe_parse_json,
                append_unique=_append_unique,
                canonical_hard_trip_items=_canonical_hard_trip_items,
                message_has_positive_trigger=_message_has_positive_trigger,
            ),
        )

    def _planner_grounding_runtime(self) -> PlannerGroundingRuntime:
        """Build a request-stateless real-POI grounding runtime."""
        return PlannerGroundingRuntime(
            services=PlannerGroundingServices(
                get_amap_service=get_amap_service,
                get_place_authenticity_skill=get_place_authenticity_skill,
            ),
        )

    def _planner_execution_runtime(self) -> PlannerExecutionRuntime:
        """Build a request-stateless Mock execution runtime."""
        from ..services.mock_service import get_mock_service

        return PlannerExecutionRuntime(
            services=PlannerExecutionServices(
                get_mock_service=get_mock_service,
                now=lambda: datetime.now(),
            ),
        )

    def _planner_response_runtime(self) -> PlannerResponseRuntime:
        """Build a request-stateless planner response runtime."""
        return PlannerResponseRuntime(
            services=PlannerResponseServices(
                safe_parse_json=_safe_parse_json,
                offset_location=_offset_location,
                now=lambda: datetime.now(),
                new_uuid_hex=lambda: uuid.uuid4().hex,
            ),
        )

    @staticmethod
    def _public_memory_context(
        user_id: str,
        memory_context: dict,
    ) -> dict:
        """Compatibility wrapper for the extracted safe memory projection."""
        return PlannerNodeRuntime.public_memory_context(user_id, memory_context)

    def _resolve_location_context(self, city: str, district: str, home_location: Optional[dict]) -> tuple[str, str, dict]:
        """Compatibility wrapper for coordinate-first location context."""
        return self._planner_context_runtime().resolve_location_context(
            city,
            district,
            home_location,
        )

    # ------------------------------------------------------------------
    # 2026-06-04: 并行上下文获取与规则质检
    # ------------------------------------------------------------------

    def _get_weather_info(self, city: str) -> str:
        """Compatibility wrapper for agent-mode weather lookup."""
        return self._planner_context_runtime().get_weather_info(city)

    def _get_weather_info_fast(self, city: str) -> str:
        """Compatibility wrapper for REST-only fast weather lookup."""
        return self._planner_context_runtime().get_weather_info_fast(city)

    def _check_restaurant_availability(self, city: str, party_size: int, time: str) -> dict:
        """Compatibility wrapper for Mock restaurant availability."""
        return (
            self._planner_context_runtime()
            .check_restaurant_availability(
                city,
                party_size,
                time,
            )
        )

    def _collect_planning_context_parallel(
        self,
        city: str,
        district: str,
        parsed_intent: dict,
        start_time: str,
        report: Callable[[int, int, int, str], None],
    ) -> dict:
        """Compatibility wrapper for agent-mode context collection."""
        return (
            self._planner_context_runtime()
            .collect_planning_context_parallel(
                city,
                district,
                parsed_intent,
                start_time,
                report,
            )
        )

    def _collect_planning_context_fast(
        self,
        city: str,
        district: str,
        parsed_intent: dict,
        start_time: str,
        avoid_places: Optional[List[str]],
        report: Callable[[int, int, int, str], None],
    ) -> dict:
        """Compatibility wrapper for fast context collection."""
        return (
            self._planner_context_runtime()
            .collect_planning_context_fast(
                city,
                district,
                parsed_intent,
                start_time,
                avoid_places,
                report,
            )
        )

    def _run_cached_agent_search(
        self,
        cache_key: str,
        agent_factory: Callable[[], SimpleAgent],
        query: str,
        category: str = "",
        fallback: Optional[Callable[[], str]] = None,
        ranking_context: Optional["POIRankingContext"] = None,
    ) -> str:
        """Compatibility wrapper for the shared Agent search cache."""
        return self._planner_context_runtime().run_cached_agent_search(
            cache_key,
            agent_factory,
            query,
            category,
            fallback,
            ranking_context,
        )

    def _is_unusable_agent_search_result(self, result: str) -> bool:
        """Compatibility wrapper for unusable Agent search detection."""
        return PlannerContextRuntime.is_unusable_agent_search_result(
            result
        )

    def _search_poi_rest_fallback_text(self, keyword: str, city: str, district: str, category: str) -> str:
        """Compatibility wrapper for REST search fallback text."""
        return (
            self._planner_context_runtime()
            .search_poi_rest_fallback_text(
                keyword,
                city,
                district,
                category,
            )
        )

    def _apply_message_hard_requirements(self, parsed_intent: dict, message: str) -> dict:
        """Compatibility wrapper for explicit message requirements."""
        return self._planner_intent_runtime().apply_message_hard_requirements(
            parsed_intent,
            message,
        )

    def _rule_based_intent(self, message: str, group_type_hint: str, group_info_hint: dict) -> dict:
        """Compatibility wrapper for fast rule-based intent."""
        return self._planner_intent_runtime().rule_based_intent(
            message,
            group_type_hint,
            group_info_hint,
        )

    def _fast_intent_with_llm(self, message: str, group_type_hint: str, group_info_hint: dict) -> dict:
        """Compatibility wrapper for fast LLM intent resolution."""
        return self._planner_intent_runtime().fast_intent_with_llm(
            message,
            group_type_hint,
            group_info_hint,
        )

    def _create_fast_plan(
        self,
        request: dict,
        parsed_intent: dict,
        scenario: dict,
        memory_context: dict,
        poi_candidates: dict,
        weather_response: str,
        availability_info: dict,
    ) -> dict:
        """Compatibility wrapper for the extracted fast planning runtime."""
        return self._fast_planner_runtime().create_plan(
            request=request,
            parsed_intent=parsed_intent,
            scenario=scenario,
            memory_context=memory_context,
            poi_candidates=poi_candidates,
            weather_response=weather_response,
            availability_info=availability_info,
        )

    def _select_fast_candidates_with_llm(
        self,
        request: dict,
        parsed_intent: dict,
        scenario: dict,
        memory_context: dict,
        venues: List[dict],
        restaurants: List[dict],
    ) -> dict:
        """Compatibility wrapper for fast candidate selection."""
        return self._fast_planner_runtime().select_candidates_with_llm(
            request=request,
            parsed_intent=parsed_intent,
            scenario=scenario,
            memory_context=memory_context,
            venues=venues,
            restaurants=restaurants,
        )

    def _bounded_index(self, value: Any, length: int, fallback: int) -> int:
        """Compatibility wrapper for fast candidate index clamping."""
        return FastPlannerRuntime.bounded_index(value, length, fallback)

    def _select_fast_candidates_by_rules(
        self,
        parsed_intent: dict,
        scenario: dict,
        venues: List[dict],
        restaurants: List[dict],
    ) -> dict:
        """Compatibility wrapper for deterministic candidate scoring."""
        return FastPlannerRuntime.select_candidates_by_rules(
            parsed_intent,
            scenario,
            venues,
            restaurants,
        )

    def _find_candidate_index_for_keyword(
        self,
        candidates: List[dict],
        keyword: str,
        exclude: Optional[set[int]] = None,
    ) -> Optional[int]:
        """Compatibility wrapper for hard-keyword candidate lookup."""
        return FastPlannerRuntime.find_candidate_index_for_keyword(
            candidates,
            keyword,
            exclude,
        )

    def _enforce_fast_hard_trip_selection(
        self,
        selection: dict,
        parsed_intent: dict,
        venues: List[dict],
        restaurants: List[dict],
    ) -> dict:
        """Compatibility wrapper for ordered hard-trip enforcement."""
        return self._fast_planner_runtime().enforce_hard_trip_selection(
            selection,
            parsed_intent,
            venues,
            restaurants,
        )

    def _fallback_candidate(self, city: str, name: str, category: str, home_location: Optional[dict], lng_delta: float, lat_delta: float) -> dict:
        """2026-06-05: 极速模式 POI 候选不足时的坐标兜底，仍围绕用户当前位置。"""
        return {
            "id": "",
            "name": name,
            "type": "兜底推荐",
            "address": f"{city}附近",
            "location": _offset_location(home_location, lng_delta, lat_delta),
            "keyword": name,
            "category": category,
        }

    def _create_candidate_shortage_plan(
        self,
        request: dict,
        parsed_intent: dict,
        scenario: dict,
        weather_response: str,
        venue_count: int,
        restaurant_count: int,
    ) -> dict:
        """Compatibility wrapper for the explicit candidate-shortage plan."""
        return self._fast_planner_runtime().create_candidate_shortage_plan(
            request=request,
            parsed_intent=parsed_intent,
            scenario=scenario,
            weather_response=weather_response,
            venue_count=venue_count,
            restaurant_count=restaurant_count,
        )

    def _summarize_weather(self, weather_response: str) -> str:
        """Compatibility wrapper for deterministic weather summarization."""
        return FastPlannerRuntime.summarize_weather(weather_response)

    def _build_group_summary(self, parsed_intent: dict, scenario: dict) -> str:
        """Compatibility wrapper for deterministic group summaries."""
        return FastPlannerRuntime.build_group_summary(
            parsed_intent,
            scenario,
        )

    def _fast_reason(self, candidate: dict, activity_type: str, parsed_intent: dict, scenario: dict) -> str:
        """Compatibility wrapper for deterministic recommendation reasons."""
        return FastPlannerRuntime.fast_reason(
            candidate,
            activity_type,
            parsed_intent,
            scenario,
        )

    def _fast_tags(self, activity_type: str, parsed_intent: dict, scenario: dict, candidate: Optional[dict] = None) -> List[str]:
        """Compatibility wrapper for deterministic fast-plan tags."""
        return FastPlannerRuntime.fast_tags(
            activity_type,
            parsed_intent,
            scenario,
            candidate,
        )

    def _fast_overall_tips(self, scenario_primary: str, weather_summary: str) -> str:
        """Compatibility wrapper for deterministic overall tips."""
        return FastPlannerRuntime.fast_overall_tips(
            scenario_primary,
            weather_summary,
        )

    def _build_exception_strategies(self, weather_summary: str, parsed_intent: dict) -> List[dict]:
        """Compatibility wrapper for shared exception strategies."""
        return build_exception_strategies(
            weather_summary,
            parsed_intent,
        )

    def _build_fast_search_keywords(self, parsed_intent: dict, category: str) -> List[str]:
        """2026-06-04: 快速模式复用场景识别结果生成少量高质量搜索词，控制工具调用数量。"""
        from app.domain.requirement_contract import search_terms
        contract_terms = search_terms(parsed_intent, "food" if category == "restaurant" else "activity")
        if contract_terms:
            return contract_terms[:4]
        scenario = parsed_intent.get("scenario", {}) or {}
        primary = scenario.get("primary", "")
        group_type = parsed_intent.get("group_type", "family")
        preferred = parsed_intent.get("preferred_activities", [])
        dining_prefs = parsed_intent.get("dining_preferences", [])
        hard_activity_keywords = [str(item) for item in parsed_intent.get("hard_activity_keywords", []) if item]
        hard_food_keywords = [str(item) for item in parsed_intent.get("hard_food_keywords", []) if item]
        wants_movie = any("电影" in str(item) or "影院" in str(item) or "影城" in str(item) for item in preferred)

        if category == "restaurant":
            if hard_food_keywords:
                # 2026-06-05: 极速模式以用户本次明确餐饮需求为最高优先级，例如“烧烤”不能被约会记忆改成酒吧。
                return list(dict.fromkeys(hard_food_keywords))
            if primary == "solo_healing":
                base = ["一人食", "安静咖啡馆"]
            elif primary == "couple_date":
                base = ["适合约会餐厅", "商场餐厅"] if wants_movie else ["适合约会餐厅", "氛围感餐厅"]
            elif primary == "friend_drink":
                base = ["小酒馆", "烧烤夜宵"]
            elif primary == "friend_party":
                base = ["火锅", "聚会餐厅"]
            elif group_type == "family":
                base = ["亲子餐厅", "家庭餐厅"]
            else:
                base = ["餐厅", "咖啡馆"]
            for item in dining_prefs:
                if "减肥" in item or "低卡" in item or "健康" in item:
                    base.insert(0, "健康轻食")
                if "烧烤" in item:
                    base.insert(0, "烧烤")
                if "火锅" in item:
                    base.insert(0, "火锅")
            return list(dict.fromkeys(base))[:2]

        if hard_activity_keywords:
            # 2026-06-05: 极速模式以用户本次明确活动需求为最高优先级，例如“看电影”必须优先搜影院。
            base = hard_activity_keywords
        elif primary == "solo_healing":
            base = ["安静公园", "书店咖啡馆", "滨江公园"]
        elif primary == "couple_date":
            base = ["电影院", "影城", "商场"] if wants_movie else ["网红打卡", "夜景", "展览"]
        elif primary == "friend_drink":
            base = ["小酒馆", "夜市", "清吧"]
        elif primary == "solo_fun":
            base = ["展览", "电影院", "电玩"]
        elif group_type == "family":
            base = ["亲子乐园", "儿童公园", "公园"]
        else:
            base = ["展览", "公园", "商圈"]
        for item in preferred:
            if item and item not in base:
                base.append(item)
        # 2026-06-05: 极速模式控制关键词数量，避免高德 REST 短时间多次请求触发 CUQPS 限流。
        unique = list(dict.fromkeys(base))
        return unique if hard_activity_keywords else unique[:2]

    def _dedupe_candidates(self, candidates: List[dict]) -> List[dict]:
        """2026-06-04: 快速候选池按 POI id/name 去重，避免 Planner 看到重复商户。"""
        seen = set()
        deduped: List[dict] = []
        for candidate in candidates:
            key = candidate.get("id") or f"{candidate.get('name')}::{candidate.get('address')}"
            if not key or key in seen:
                continue
            seen.add(key)
            deduped.append(candidate)
        return deduped

    def _format_poi_candidates_for_prompt(self, candidates: List[dict], title: str) -> str:
        """2026-06-04: 将结构化 POI 候选池压缩成 Planner 易遵守的 JSON 文本。"""
        compact = [
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "type": item.get("type"),
                "address": item.get("address"),
                "location": item.get("location"),
                "keyword": item.get("keyword"),
                "category": item.get("category"),
                "average_cost": item.get("average_cost"),
            }
            for item in candidates
        ]
        return f"【{title}｜结构化高德 POI 候选池】\n{json.dumps(compact, ensure_ascii=False)}"

    def _lock_plan_locations_to_candidates(self, plan: dict, poi_candidates: dict) -> None:
        """Compatibility wrapper for candidate-pool location locking."""
        PlannerGroundingRuntime.lock_plan_locations_to_candidates(
            plan,
            poi_candidates,
        )

    def _lock_agent_plan_to_real_pois(
        self,
        plan: dict,
        request: dict,
        parsed_intent: dict,
        *,
        poi_candidates: Optional[dict] = None,
        receipt_sink=None,
    ) -> None:
        """Compatibility wrapper for real-POI agent grounding."""
        self._planner_grounding_runtime().lock_agent_plan_to_real_pois(
            plan,
            request,
            parsed_intent,
            poi_candidates=poi_candidates,
            receipt_sink=receipt_sink,
        )

    def _annotate_timeline_hard_expectations(self, plan: dict, parsed_intent: dict) -> None:
        """Compatibility wrapper for ordered hard-item annotation."""
        annotate_timeline_hard_expectations(plan, parsed_intent)

    def _trim_extra_nodes_after_hard_trip(self, plan: dict, parsed_intent: dict) -> None:
        """Compatibility wrapper for post-hard-trip trimming."""
        trim_extra_nodes_after_hard_trip(plan, parsed_intent)

    def _resolve_real_poi_for_plan_item(
        self,
        item: dict,
        city: str,
        district: str,
        parsed_intent: dict,
        rest_location: Optional[Location],
        avoid_places: Optional[List[str]] = None,
    ) -> Optional[dict]:
        """Compatibility wrapper for single-item real-POI resolution."""
        return self._planner_grounding_runtime().resolve_real_poi_for_plan_item(
            item=item,
            city=city,
            district=district,
            parsed_intent=parsed_intent,
            rest_location=rest_location,
            avoid_places=avoid_places,
        )

    def _build_agent_poi_lock_keywords(self, item: dict, parsed_intent: dict) -> List[str]:
        """Compatibility wrapper for grounding search keywords."""
        return PlannerGroundingRuntime.build_agent_poi_lock_keywords(
            item,
            parsed_intent,
        )

    def _rank_agent_poi_candidates(self, item: dict, candidates: List[dict], parsed_intent: dict) -> dict:
        """Compatibility wrapper for real-POI candidate ranking."""
        return PlannerGroundingRuntime.rank_agent_poi_candidates(
            item,
            candidates,
            parsed_intent,
        )

    def _validate_plan_rules(
        self,
        plan: dict,
        request: dict,
        parsed_intent: dict,
    ) -> dict:
        """Acquire fresh evidence before pure checks, including after plan repair."""
        from app.services.activity_evidence import enrich_activity_evidence
        from app.services.spatial_requirements import assess_spatial, spatial_entries
        enrich_activity_evidence(plan, request)
        if spatial_entries(request):
            from app.services.amap_service import get_amap_service
            assess_spatial(plan, request, get_amap_service())
        return validate_plan_rules(plan, request, parsed_intent)

    def _enrich_plan_reasons(self, plan: dict, parsed_intent: dict, user_message: str) -> None:
        """Compatibility wrapper for deterministic reason enrichment."""
        enrich_plan_reasons(plan, parsed_intent, user_message)

    # ------------------------------------------------------------------
    # 核心方法：执行方案（预约/下单）
    # ------------------------------------------------------------------

    def execute_actions(self, plan: dict, action_ids: Optional[List[str]] = None) -> dict:
        """Compatibility wrapper for extracted Mock action execution."""
        return self._planner_execution_runtime().execute_actions(
            plan,
            action_ids,
        )

    def _build_fallback_action(self, action: dict, plan: dict, result: dict) -> Optional[dict]:
        """Compatibility wrapper for the extracted fallback contract."""
        return build_fallback_action(action, plan, result)

    def _pick_fallback_restaurant_name(self, plan: dict, original_name: str) -> str:
        """Compatibility wrapper for restaurant fallback selection."""
        return pick_fallback_restaurant_name(plan, original_name)

    def _pick_activity_fallback_name(self, plan: dict, original_name: str) -> str:
        """Compatibility wrapper for activity fallback selection."""
        return pick_activity_fallback_name(plan, original_name)

    def _pick_free_activity_name(self, plan: dict, original_name: str) -> str:
        """Compatibility wrapper for free activity fallback selection."""
        return pick_free_activity_name(plan, original_name)

    # ------------------------------------------------------------------
    # 私有方法：构建查询
    # ------------------------------------------------------------------

    def _build_intent_query(
        self,
        message: str,
        city: str,
        district: str,
        date_str: str,
        start_time: str,
        duration_hours: int,
        group_type_hint: str,
        group_info_hint: dict
    ) -> str:
        """Compatibility wrapper for the extracted intent query."""
        return build_intent_query(
            message,
            city,
            district,
            date_str,
            start_time,
            duration_hours,
            group_type_hint,
            group_info_hint,
        )

    def _search_venues(self, city: str, district: str, parsed_intent: dict) -> str:
        """Compatibility wrapper for agent-mode venue search."""
        return self._planner_context_runtime().search_venues(
            city,
            district,
            parsed_intent,
        )

    def _search_restaurants(self, city: str, district: str, parsed_intent: dict) -> str:
        """Compatibility wrapper for agent-mode restaurant search."""
        return self._planner_context_runtime().search_restaurants(
            city,
            district,
            parsed_intent,
        )

    def _build_planner_query(
        self,
        city: str,
        district: str,
        date_str: str,
        start_time: str,
        duration_hours: int,
        user_message: str,
        parsed_intent: dict,
        venue_results: str,
        restaurant_results: str,
        weather_info: str,
        availability_info: str,
        planning_mode: str = "detailed",
        execution_mode: str = "agent",
        home_location: Optional[dict] = None,
        location_resolved: Optional[dict] = None,
        scenario: Optional[dict] = None,
        memory_context: Optional[dict] = None,
    ) -> str:
        """Compatibility wrapper for the extracted planner query."""
        return build_planner_query(
            city=city,
            district=district,
            date_str=date_str,
            start_time=start_time,
            duration_hours=duration_hours,
            user_message=user_message,
            parsed_intent=parsed_intent,
            venue_results=venue_results,
            restaurant_results=restaurant_results,
            weather_info=weather_info,
            availability_info=availability_info,
            planning_mode=planning_mode,
            execution_mode=execution_mode,
            home_location=home_location,
            location_resolved=location_resolved,
            scenario=scenario,
            memory_context=memory_context,
        )

    # ------------------------------------------------------------------
    # 解析与容错
    # ------------------------------------------------------------------

    def _parse_plan_response(self, response: str, request: dict, parsed_intent: dict) -> dict:
        """Compatibility wrapper for extracted plan response parsing."""
        return self._planner_response_runtime().parse_plan_response(
            response,
            request,
            parsed_intent,
        )

    def _default_intent(self, group_type_hint: str, group_info_hint: dict) -> dict:
        """Compatibility wrapper for the fallback intent."""
        return self._planner_intent_runtime().default_intent(
            group_type_hint,
            group_info_hint,
        )

    def _create_fallback_plan(self, request: dict) -> dict:
        """Compatibility wrapper for extracted degraded plan creation."""
        return self._planner_response_runtime().create_fallback_plan(
            request
        )


# ============================================================================
# 全局单例
# ============================================================================

_activity_planner: Optional[MultiAgentActivityPlanner] = None
_planner_lock = threading.Lock()


def get_activity_planner() -> MultiAgentActivityPlanner:
    """获取多智能体活动规划系统实例（线程安全单例）"""
    global _activity_planner

    if _activity_planner is None:
        with _planner_lock:
            if _activity_planner is None:
                _activity_planner = MultiAgentActivityPlanner()

    return _activity_planner
