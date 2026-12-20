"""Context collection and search runtime for activity planning."""

from __future__ import annotations

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Protocol

from ..domain.poi_ranking import (
    POIRankingContext,
    POI_RANKING_POLICY_VERSION,
)
from ..services.poi_evidence_capture import (
    AMAP_REST_EXISTING_FALLBACK,
    AgentPOIEvidenceCollector,
    AgentPOIEvidenceRecord,
    bind_poi_evidence_capture,
    get_current_poi_evidence_collector,
    propagate_poi_evidence_capture,
)


class PlannerContextHost(Protocol):
    """Planner capabilities used by the context runtime."""

    venue_agent: Any
    restaurant_agent: Any
    weather_agent: Any

    def _ensure_tool_agents(self) -> None: ...

    def _new_tool_search_agent(self, category: str) -> Any: ...

    def _search_venues(
        self,
        city: str,
        district: str,
        parsed_intent: dict,
    ) -> str: ...

    def _search_restaurants(
        self,
        city: str,
        district: str,
        parsed_intent: dict,
    ) -> str: ...

    def _get_weather_info(self, city: str) -> str: ...

    def _get_weather_info_fast(self, city: str) -> str: ...

    def _check_restaurant_availability(
        self,
        city: str,
        party_size: int,
        time: str,
    ) -> dict: ...

    def _build_fast_search_keywords(
        self,
        parsed_intent: dict,
        category: str,
    ) -> List[str]: ...

    def _dedupe_candidates(self, candidates: List[dict]) -> List[dict]: ...

    def _format_poi_candidates_for_prompt(
        self,
        candidates: List[dict],
        title: str,
    ) -> str: ...

    def _run_cached_agent_search(
        self,
        cache_key: str,
        agent_factory: Callable[[], Any],
        query: str,
        category: str = "",
        fallback: Optional[Callable[[], str]] = None,
        ranking_context: Optional[POIRankingContext] = None,
    ) -> str: ...

    def _is_unusable_agent_search_result(self, result: str) -> bool: ...

    def _search_poi_rest_fallback_text(
        self,
        keyword: str,
        city: str,
        district: str,
        category: str,
    ) -> str: ...


@dataclass(frozen=True, slots=True)
class PlannerContextServices:
    """External and shared process dependencies for context collection."""

    get_amap_service: Callable[[], Any]
    get_mock_service: Callable[[], Any]
    run_agent_observed: Callable[..., str]
    observed_context_task: Callable[[str, Callable[[], Any]], Any]
    propagate_run_trace: Callable[[Callable[[], Any]], Callable[[], Any]]
    location_to_dict: Callable[[Any], dict]
    location_factory: Callable[..., Any]
    poi_to_candidate: Callable[[Any, str, str], dict]
    is_avoided_place: Callable[[str, Optional[List[str]]], bool]
    has_valid_location: Callable[[Any], bool]
    search_cache: dict
    search_cache_lock: Any


@dataclass(frozen=True, slots=True)
class CachedAgentSearch:
    """The prompt-facing text and same-call structured evidence cached together."""

    text: str
    evidence: tuple[AgentPOIEvidenceRecord, ...] = ()


class PlannerContextRuntime:
    """Collect planning evidence without retaining request-scoped state."""

    __slots__ = ("_host", "_services")

    def __init__(
        self,
        host: PlannerContextHost,
        *,
        services: PlannerContextServices,
    ) -> None:
        self._host = host
        self._services = services

    def resolve_location_context(
        self,
        city: str,
        district: str,
        home_location: Optional[dict],
    ) -> tuple[str, str, dict]:
        """Resolve a coordinate-first request to a city and district."""
        resolved = {
            "source": "manual_city" if city else "unknown",
            "city": city,
            "district": district,
            "formatted_address": "",
        }
        if not home_location:
            return city, district, resolved

        try:
            geo = self._services.get_amap_service().reverse_geocode(
                longitude=float(home_location.get("longitude")),
                latitude=float(home_location.get("latitude")),
            )
        except Exception as exc:
            print(f"  [WARN] 当前位置反查城市失败: {exc}")
            geo = {}

        resolved_city = city or str(geo.get("city") or "").replace("市", "")
        resolved_district = district or str(geo.get("district") or "")
        resolved.update(
            {
                "source": (
                    "home_location_regeo" if geo else "home_location"
                ),
                "city": resolved_city,
                "district": resolved_district,
                "formatted_address": (
                    geo.get("formatted_address", "") if geo else ""
                ),
            }
        )
        return resolved_city, resolved_district, resolved

    def get_weather_info(self, city: str) -> str:
        """Prefer direct weather lookup and fall back to the weather Agent."""
        try:
            weather_list = self._services.get_amap_service().get_weather(city)
            if weather_list:
                weather_data = [
                    {
                        "date": weather.date,
                        "day_weather": weather.day_weather,
                        "night_weather": weather.night_weather,
                        "day_temp": weather.day_temp,
                        "night_temp": weather.night_temp,
                        "wind_direction": weather.wind_direction,
                        "wind_power": weather.wind_power,
                    }
                    for weather in weather_list
                ]
                return json.dumps(weather_data, ensure_ascii=False)
            return f"未获取到{city}的天气数据"
        except Exception as weather_err:
            print(f"  [WARN] 天气查询直接调用失败: {weather_err}")
            weather_query = f"请查询{city}的天气信息"
            self._host._ensure_tool_agents()
            return self._services.run_agent_observed(
                self._host.weather_agent,
                weather_query,
                component="planner.llm.weather",
                purpose="weather_tool_session",
            )

    def get_weather_info_fast(self, city: str) -> str:
        """Use only REST weather in fast mode and never start tool Agents."""
        try:
            weather_list = (
                self._services.get_amap_service().get_weather_rest(city)
            )
            if weather_list:
                weather_data = [
                    {
                        "date": weather.date,
                        "day_weather": weather.day_weather,
                        "night_weather": weather.night_weather,
                        "day_temp": weather.day_temp,
                        "night_temp": weather.night_temp,
                        "wind_direction": weather.wind_direction,
                        "wind_power": weather.wind_power,
                    }
                    for weather in weather_list
                ]
                return json.dumps(weather_data, ensure_ascii=False)
        except Exception as exc:
            print(f"  [WARN] 极速天气 REST 查询失败: {exc}")
        return f"未获取到{city}的天气数据"

    def check_restaurant_availability(
        self,
        city: str,
        party_size: int,
        time: str,
    ) -> dict:
        """Query the existing Mock restaurant availability boundary."""
        return (
            self._services.get_mock_service()
            .batch_check_restaurant_availability(
                city=city,
                party_size=party_size,
                time=time,
            )
        )

    def collect_planning_context_parallel(
        self,
        city: str,
        district: str,
        parsed_intent: dict,
        start_time: str,
        report: Callable[[int, int, int, str], None],
    ) -> dict:
        """Collect agent-mode venue, dining, weather, and availability."""
        self._host._ensure_tool_agents()
        print(
            "[PARALLEL] 步骤2: "
            "并行搜索场所、餐厅、天气和可用性..."
        )
        report(
            2,
            7,
            20,
            "[SEARCH] 正在并行搜索附近场所、餐厅和天气...",
        )

        evidence_collectors = {
            "venue": AgentPOIEvidenceCollector(),
            "restaurant": AgentPOIEvidenceCollector(),
        }

        def collect_category(category: str, callback: Callable[[], str]) -> str:
            with bind_poi_evidence_capture(
                evidence_collectors[category],
                category=category,
            ):
                return callback()

        tasks = {
            "venue_results": (
                "场所搜索",
                lambda: collect_category(
                    "venue",
                    lambda: self._host._search_venues(
                        city,
                        district,
                        parsed_intent,
                    ),
                ),
            ),
            "restaurant_results": (
                "餐厅搜索",
                lambda: collect_category(
                    "restaurant",
                    lambda: self._host._search_restaurants(
                        city,
                        district,
                        parsed_intent,
                    ),
                ),
            ),
            "weather_response": (
                "天气查询",
                lambda: self._host._get_weather_info(city),
            ),
            "availability_info": (
                "餐厅可用性",
                lambda: self._host._check_restaurant_availability(
                    city=city,
                    party_size=parsed_intent.get("group_size", 3),
                    time=start_time,
                ),
            ),
        }

        results: dict = {
            "venue_results": "",
            "restaurant_results": "",
            "weather_response": f"未获取到{city}的天气数据",
            "availability_info": {},
        }
        progress_map = {
            "venue_results": 32,
            "restaurant_results": 40,
            "weather_response": 46,
            "availability_info": 52,
        }

        with ThreadPoolExecutor(max_workers=4) as executor:
            future_map = {
                executor.submit(
                    self._services.propagate_run_trace(
                        lambda fn=fn, key=key: (
                            self._services.observed_context_task(
                                f"planner.tool.{key}",
                                fn,
                            )
                        )
                    )
                ): (key, label)
                for key, (label, fn) in tasks.items()
            }
            for future in as_completed(future_map):
                key, label = future_map[future]
                try:
                    results[key] = future.result()
                    report(
                        2,
                        7,
                        progress_map[key],
                        f"[OK] {label}完成",
                    )
                    print(f"  [OK] {label}完成")
                except Exception as exc:
                    print(f"  [WARN] {label}失败: {exc}")
                    report(
                        2,
                        7,
                        progress_map[key],
                        f"[WARN] {label}失败，使用降级结果",
                    )
                    if key in ("venue_results", "restaurant_results"):
                        results[key] = f"【{label}】搜索失败"

        poi_candidates = {"venues": [], "restaurants": []}
        evidence_summary: dict[str, Any] = {"categories": {}}
        all_records: list[AgentPOIEvidenceRecord] = []
        for category, collector in evidence_collectors.items():
            records = collector.snapshot()
            all_records.extend(records)
            group = "venues" if category == "venue" else "restaurants"
            candidates = []
            for record in records:
                if not record.parsed:
                    continue
                candidates.extend(
                    self._services.poi_to_candidate(
                        poi,
                        record.keyword,
                        category,
                    )
                    for poi in record.pois
                )
            poi_candidates[group] = self._host._dedupe_candidates(candidates)
            parsed_count = sum(1 for record in records if record.parsed)
            failed_count = len(records) - parsed_count
            if parsed_count and not failed_count:
                category_status = "AVAILABLE"
            elif parsed_count:
                category_status = "PARTIAL"
            else:
                category_status = "UNAVAILABLE"
            category_summary = {
                "status": category_status,
                "attempt_count": len(records),
                "parsed_count": parsed_count,
                "candidate_count": len(poi_candidates[group]),
            }
            ranked_records = [
                record for record in records if record.ranking_decisions
            ]
            if ranked_records:
                category_summary.update(
                    {
                        "ranking_observation_count": len(ranked_records),
                        "ranked_candidate_count": sum(
                            len(record.ranking_decisions)
                            for record in ranked_records
                        ),
                        "selected_candidate_count": sum(
                            sum(
                                1
                                for decision in record.ranking_decisions
                                if decision.selected
                            )
                            for record in ranked_records
                        ),
                    }
                )
            evidence_summary["categories"][category] = category_summary

        category_statuses = {
            item["status"]
            for item in evidence_summary["categories"].values()
        }
        if category_statuses == {"AVAILABLE"}:
            evidence_summary["status"] = "AVAILABLE"
        elif category_statuses == {"UNAVAILABLE"}:
            evidence_summary["status"] = "UNAVAILABLE"
        else:
            evidence_summary["status"] = "PARTIAL"
        evidence_summary["source"] = "agent_tool_same_call"
        evidence_summary["source_counts"] = dict(
            sorted(Counter(record.source for record in all_records).items())
        )
        if any(record.ranking_decisions for record in all_records):
            evidence_summary["ranking_policy_version"] = (
                POI_RANKING_POLICY_VERSION
            )
        results["poi_candidates"] = poi_candidates
        results["poi_candidate_evidence"] = evidence_summary
        results["fast_candidate_quality"] = {}

        report(3, 7, 58, "[OK] 场所、餐厅、天气和可用性已汇总")
        print(
            "  场所搜索结果: "
            f"{str(results['venue_results'])[:300]}...\n"
        )
        print(
            "  餐厅搜索结果: "
            f"{str(results['restaurant_results'])[:300]}...\n"
        )
        print(
            "  天气结果: "
            f"{str(results['weather_response'])[:200]}...\n"
        )
        print(
            "  可用性信息: "
            f"{json.dumps(results['availability_info'], ensure_ascii=False)[:300]}"
            "...\n"
        )
        return results

    def collect_planning_context_fast(
        self,
        city: str,
        district: str,
        parsed_intent: dict,
        start_time: str,
        avoid_places: Optional[List[str]],
        report: Callable[[int, int, int, str], None],
    ) -> dict:
        """Collect structured REST candidates without starting tool Agents."""
        print("[FAST] 步骤2: 极速模式采集高德结构化候选池...")
        report(
            2,
            7,
            20,
            "[FAST] 正在直接检索真实场所和餐厅...",
        )

        venue_keywords = self._host._build_fast_search_keywords(
            parsed_intent,
            category="venue",
        )
        restaurant_keywords = self._host._build_fast_search_keywords(
            parsed_intent,
            category="restaurant",
        )
        from app.services.memory_read import search_branches
        memory = parsed_intent.get("_memory_read_context", {})
        venue_keywords = search_branches(memory, "venue", venue_keywords)
        restaurant_keywords = search_branches(memory, "restaurant", restaurant_keywords)
        search_city = city or ""
        location_prefix = district.strip()
        candidates = {"venues": [], "restaurants": []}

        def search_group(
            category: str,
            keywords: List[str],
        ) -> List[dict]:
            group_results: List[dict] = []
            amap_service = self._services.get_amap_service()
            home_location = parsed_intent.get("_home_location")
            rest_location = None
            if home_location:
                try:
                    location = self._services.location_to_dict(
                        home_location
                    )
                    rest_location = self._services.location_factory(
                        longitude=location["longitude"],
                        latitude=location["latitude"],
                    )
                except Exception:
                    rest_location = None
            for keyword in keywords:
                full_keyword = (
                    f"{location_prefix}{keyword}".strip()
                    if location_prefix
                    else keyword
                )
                from app.services.memory_read import record_search
                record_search(memory, category, keyword, "attempted")
                try:
                    pois = amap_service.search_poi_rest(
                        full_keyword, search_city, citylimit=bool(search_city),
                        offset=6, location=rest_location, radius=5000)
                    record_search(memory, category, keyword, "completed", len(pois))
                except Exception:
                    record_search(memory, category, keyword, "failed")
                    if any(b["category"] == category and b["query"] == keyword for b in memory.get("search_branches", [])):
                        continue  # Optional preference search cannot discard baseline results.
                    raise
                for poi in pois[:5]:
                    candidate = self._services.poi_to_candidate(
                        poi,
                        full_keyword,
                        category,
                    )
                    location = candidate.get("location", {})
                    if (
                        candidate["name"]
                        and location.get("longitude")
                        and location.get("latitude")
                        and not self._services.is_avoided_place(
                            candidate["name"],
                            avoid_places,
                        )
                    ):
                        group_results.append(candidate)
            return self._host._dedupe_candidates(group_results)[
                : max(10, len(keywords) * 3)
            ]

        tasks = {
            "venues": (
                "真实场所",
                lambda: search_group("venue", venue_keywords),
            ),
            "restaurants": (
                "真实餐厅",
                lambda: search_group(
                    "restaurant",
                    restaurant_keywords,
                ),
            ),
            "weather_response": (
                "天气查询",
                lambda: self._host._get_weather_info_fast(city),
            ),
            "availability_info": (
                "餐厅可用性",
                lambda: self._host._check_restaurant_availability(
                    city=city,
                    party_size=parsed_intent.get("group_size", 3),
                    time=start_time,
                ),
            ),
        }
        results: dict = {
            "weather_response": f"未获取到{city}的天气数据",
            "availability_info": {},
        }

        with ThreadPoolExecutor(max_workers=4) as executor:
            future_map = {
                executor.submit(
                    self._services.propagate_run_trace(
                        lambda fn=fn, key=key: (
                            self._services.observed_context_task(
                                f"planner.tool.{key}",
                                fn,
                            )
                        )
                    )
                ): (key, label)
                for key, (label, fn) in tasks.items()
            }
            for future in as_completed(future_map):
                key, label = future_map[future]
                try:
                    results[key] = future.result()
                    print(f"  [FAST] {label}完成")
                except Exception as exc:
                    print(f"  [WARN] 快速模式{label}失败: {exc}")
                    results[key] = (
                        []
                        if key in ("venues", "restaurants")
                        else results.get(key)
                    )

        candidates["venues"] = results.get("venues", [])
        candidates["restaurants"] = results.get("restaurants", [])
        venue_results = self._host._format_poi_candidates_for_prompt(
            candidates["venues"],
            "玩乐候选 POI",
        )
        restaurant_results = (
            self._host._format_poi_candidates_for_prompt(
                candidates["restaurants"],
                "餐饮候选 POI",
            )
        )
        low_candidate_quality = (
            len(candidates["venues"]) < 3
            or len(candidates["restaurants"]) < 2
        )
        if low_candidate_quality:
            print(
                "  [FAST] 候选池偏少，将使用确定性兜底排程，"
                "不触发深度搜索。"
            )

        report(
            3,
            7,
            58,
            "[FAST] 真实地点、餐厅、天气和可用性已汇总",
        )
        print(
            f"  [FAST] 玩乐候选: {len(candidates['venues'])} 个，"
            f"餐饮候选: {len(candidates['restaurants'])} 个"
        )
        return {
            "venue_results": venue_results,
            "restaurant_results": restaurant_results,
            "weather_response": results.get("weather_response", ""),
            "availability_info": results.get("availability_info", {}),
            "poi_candidates": candidates,
            "fast_candidate_quality": {
                "low": low_candidate_quality,
                "venue_count": len(candidates["venues"]),
                "restaurant_count": len(candidates["restaurants"]),
            },
        }

    def _format_mcp_evidence_for_prompt(
        self,
        evidence: tuple[AgentPOIEvidenceRecord, ...],
        category: str,
    ) -> str:
        """Build canonical Planner input directly from captured MCP POIs."""

        candidates: List[dict] = []
        source_keyword = ""
        for record in evidence:
            if not record.parsed or not record.pois:
                continue
            record_category = (
                record.category
                if record.category in {"venue", "restaurant"}
                else category
            )
            source_keyword = source_keyword or record.keyword
            for poi in record.pois:
                candidate = self._services.poi_to_candidate(
                    poi,
                    record.keyword,
                    record_category,
                )
                if not (
                    str(candidate.get("id") or "").strip()
                    and str(candidate.get("name") or "").strip()
                    and str(candidate.get("address") or "").strip()
                    and self._services.has_valid_location(
                        candidate.get("location")
                    )
                ):
                    continue
                candidates.append(candidate)
        candidates = self._host._dedupe_candidates(candidates)
        if not candidates:
            return ""
        title = (
            f"{source_keyword} MCP 结构化 POI 结果"
            if source_keyword
            else "MCP 结构化 POI 结果"
        )
        return self._host._format_poi_candidates_for_prompt(candidates, title)

    def run_cached_agent_search(
        self,
        cache_key: str,
        agent_factory: Callable[[], Any],
        query: str,
        category: str = "",
        fallback: Optional[Callable[[], str]] = None,
        ranking_context: Optional[POIRankingContext] = None,
    ) -> str:
        """Run an isolated search and accept text only with structured evidence."""
        parent_collector = get_current_poi_evidence_collector()
        with self._services.search_cache_lock:
            if cache_key in self._services.search_cache:
                cached = self._services.search_cache[cache_key]
                if isinstance(cached, CachedAgentSearch):
                    if parent_collector is not None:
                        parent_collector.replay_cached(cached.evidence)
                    return cached.text
                return str(cached)

        local_collector = AgentPOIEvidenceCollector()
        with bind_poi_evidence_capture(
            local_collector,
            category=category,
            ranking_context=ranking_context,
        ):
            agent_error: Optional[Exception] = None
            try:
                result = self._services.run_agent_observed(
                    agent_factory(),
                    query,
                    component="planner.llm.search",
                    purpose="search_tool_session",
                )
            except Exception as exc:
                agent_error = exc
                result = ""
            evidence = local_collector.snapshot()
            mcp_structured_result = self._format_mcp_evidence_for_prompt(
                evidence,
                category,
            )
            unusable_result = self.is_unusable_agent_search_result(result)
            if mcp_structured_result:
                if agent_error is not None:
                    print(
                        "  [OK] MCP 已返回有效结构化 POI；"
                        "忽略搜索 Agent 后续异常，不触发 REST"
                    )
                elif unusable_result:
                    print(
                        "  [OK] MCP 已返回有效结构化 POI；"
                        "忽略搜索 Agent 的不合格文本，不触发 REST"
                    )
                result = mcp_structured_result
            elif fallback is not None:
                if agent_error is not None:
                    print(
                        "  [WARN] MCP 或搜索 Agent 调用异常，"
                        "且无有效结构化 POI，触发 REST 兜底"
                    )
                elif any(record.parsed for record in evidence):
                    print(
                        "  [WARN] MCP 结构化 POI 缺少有效 ID、名称、"
                        "地址或坐标，触发 REST 兜底"
                    )
                else:
                    print(
                        "  [WARN] MCP 未返回可解析的结构化 POI，"
                        "触发 REST 兜底"
                    )
                result = fallback()
            elif agent_error is not None:
                raise agent_error
        evidence = local_collector.snapshot()
        if parent_collector is not None:
            parent_collector.extend(evidence)
        if fallback is not None and not any(
            record.parsed and bool(record.pois)
            for record in evidence
        ):
            return result
        cached = CachedAgentSearch(text=result, evidence=evidence)
        with self._services.search_cache_lock:
            if len(self._services.search_cache) > 80:
                self._services.search_cache.clear()
            self._services.search_cache[cache_key] = cached
        return result

    @staticmethod
    def is_unusable_agent_search_result(result: str) -> bool:
        """Recognize apologies and other unusable Agent search text."""
        text = result or ""
        bad_patterns = [
            "搜索工具暂时无法使用",
            "无法为您获取实时",
            "无法获取实时",
            "工具暂时无法",
            "请您直接在美团",
            "大众点评等平台搜索",
            "搜索失败",
        ]
        return (
            not text.strip()
            or any(pattern in text for pattern in bad_patterns)
        )

    def search_poi_rest_fallback_text(
        self,
        keyword: str,
        city: str,
        district: str,
        category: str,
    ) -> str:
        """Return real REST POI text after an Agent search failure."""
        full_keyword = (
            f"{district}{keyword}".strip()
            if district and district not in keyword
            else keyword
        )
        try:
            pois = self._services.get_amap_service().search_poi_rest(
                full_keyword,
                city,
                citylimit=bool(city),
                offset=8,
            )
            candidates = [
                self._services.poi_to_candidate(
                    poi,
                    full_keyword,
                    category,
                )
                for poi in pois
            ]
            collector = get_current_poi_evidence_collector()
            if collector is not None:
                collector.add(
                    AgentPOIEvidenceRecord(
                        category=category,
                        keyword=full_keyword,
                        parsed=True,
                        pois=tuple(pois),
                        source=AMAP_REST_EXISTING_FALLBACK,
                    )
                )
            candidates = [
                item
                for item in candidates
                if (
                    item.get("name")
                    and item.get("address")
                    and self._services.has_valid_location(
                        item.get("location")
                    )
                )
            ]
            if not candidates:
                return "高德 REST 兜底未找到可用真实 POI。"
            return self._host._format_poi_candidates_for_prompt(
                candidates,
                (
                    "因 MCP 失败或搜索结果不合要求，"
                    "触发 REST 兜底"
                ),
            )
        except Exception as exc:
            print(f"  [WARN] 高德 REST 兜底搜索 {keyword} 失败: {exc}")
            return "高德 REST 兜底搜索失败。"

    @staticmethod
    def _build_poi_ranking_context(
        *,
        category: str,
        keyword: str,
        full_keyword: str,
        city: str,
        district: str,
        parsed_intent: dict,
        is_hard_requirement: bool,
    ) -> POIRankingContext:
        """Build one immutable retrieval target for one tool invocation."""

        home_location = parsed_intent.get("_home_location")
        if isinstance(home_location, dict):
            longitude = home_location.get("longitude")
            latitude = home_location.get("latitude")
        else:
            longitude = getattr(home_location, "longitude", None)
            latitude = getattr(home_location, "latitude", None)
        try:
            origin_longitude = (
                float(longitude) if longitude is not None else None
            )
            origin_latitude = (
                float(latitude) if latitude is not None else None
            )
        except (TypeError, ValueError):
            origin_longitude = None
            origin_latitude = None

        return POIRankingContext(
            category=category,
            expected_keyword=keyword,
            keyword_source=(
                "hard_requirement"
                if is_hard_requirement
                else "context_preference"
            ),
            search_query=full_keyword,
            city=city,
            district=district,
            origin_longitude=origin_longitude,
            origin_latitude=origin_latitude,
            avoid_places=tuple(
                str(item)
                for item in parsed_intent.get("avoid_places", [])
                if item
            ),
        )

    def search_venues(
        self,
        city: str,
        district: str,
        parsed_intent: dict,
    ) -> str:
        """Search activity venues with hard requirements first."""
        preferred = parsed_intent.get("preferred_activities", [])
        group_type = parsed_intent.get("group_type", "family")
        mood = parsed_intent.get("mood", "")
        constraints = parsed_intent.get("constraints", [])
        special_requests = parsed_intent.get("special_requests", [])
        scenario = parsed_intent.get("scenario", {}) or {}
        hard_keywords = [
            str(item)
            for item in parsed_intent.get(
                "hard_activity_keywords",
                [],
            )
            if item
        ]
        from app.domain.requirement_contract import search_terms
        search_keywords: List[str] = list(dict.fromkeys([*search_terms(parsed_intent, "activity"), *hard_keywords]))
        emotional_text = " ".join(
            [mood, *preferred, *constraints, *special_requests]
        )
        if (
            scenario.get("primary") == "solo_healing"
            or any(
                word in emotional_text
                for word in [
                    "情绪疗愈",
                    "散心",
                    "失恋",
                    "分手",
                    "心情不好",
                ]
            )
        ):
            search_keywords.extend(
                ["安静公园", "滨江公园", "书店 咖啡馆"]
            )
        elif scenario.get("primary") == "couple_date":
            search_keywords.extend(
                ["安静咖啡馆", "网红打卡地", "展览"]
            )
        elif scenario.get("primary") == "friend_drink":
            search_keywords.extend(["小酒馆", "烧烤 夜宵", "清吧"])
        elif scenario.get("primary") == "solo_fun":
            search_keywords.extend(["展览", "电影院", "电玩城"])
        elif group_type == "family":
            has_children = (
                parsed_intent.get("group_details", {})
                .get("has_children", True)
            )
            if has_children:
                search_keywords.extend(["亲子乐园", "儿童公园"])
            else:
                search_keywords.extend(["公园", "景区"])
        else:
            search_keywords.extend(["展览", "公园"])

        keyword_map = {
            "亲子乐园": "亲子乐园",
            "公园": "公园",
            "展览": "展览馆",
            "citywalk": "步行街 商圈",
            "逛街": "购物中心",
            "博物馆": "博物馆",
            "安静公园": "安静公园",
            "水边散步": "滨江公园",
            "书店咖啡馆": "书店 咖啡馆",
            "游乐场": "游乐场",
            "电影": "电影院",
            "运动": "运动馆",
            "密室逃脱": "密室逃脱",
            "剧本杀": "剧本杀",
            "KTV": "KTV",
        }
        for preference in preferred:
            for key, value in keyword_map.items():
                if (
                    key in preference
                    and value not in search_keywords
                ):
                    search_keywords.append(value)

        hard_unique = list(dict.fromkeys(hard_keywords))
        extra_keywords = [
            keyword
            for keyword in search_keywords
            if keyword not in hard_unique
        ]
        search_keywords = (
            hard_unique
            if hard_unique
            else list(dict.fromkeys(extra_keywords[:3]))
        )
        if not search_keywords:
            search_keywords = ["公园", "景点"]

        from app.services.memory_read import search_branches
        search_keywords = search_branches(parsed_intent.get("_memory_read_context", {}), "venue", search_keywords)
        location_suffix = f"{district}" if district else ""
        tasks = []
        for keyword in search_keywords:
            full_keyword = (
                f"{location_suffix}{keyword}".strip()
                if location_suffix
                else keyword
            )
            query = (
                f"请使用amap工具搜索{city}的{full_keyword}。\n"
                '[TOOL_CALL:amap:{"action":"call_tool",'
                '"tool_name":"maps_text_search","arguments":'
                f'{{"keywords":"{full_keyword}","city":"{city}"}}}}]'
            )
            ranking_context = self._build_poi_ranking_context(
                category="venue",
                keyword=keyword,
                full_keyword=full_keyword,
                city=city,
                district=district,
                parsed_intent=parsed_intent,
                is_hard_requirement=keyword in hard_unique,
            )
            tasks.append((keyword, full_keyword, query, ranking_context))

        all_results: List[str] = []
        with ThreadPoolExecutor(
            max_workers=min(3, len(tasks) or 1)
        ) as executor:
            future_map = {
                executor.submit(
                    propagate_poi_evidence_capture(
                        lambda keyword=keyword,
                        full_keyword=full_keyword,
                        query=query,
                        ranking_context=ranking_context: (
                            self._host._run_cached_agent_search(
                                f"venue::{city}::{full_keyword}",
                                lambda: self._host._new_tool_search_agent(
                                    "venue"
                                ),
                                query,
                                "venue",
                                lambda keyword=keyword: (
                                    self._host._search_poi_rest_fallback_text(
                                        keyword,
                                        city,
                                        district,
                                        "venue",
                                    )
                                ),
                                ranking_context,
                            )
                        )
                    )
                ): keyword
                for keyword, full_keyword, query, ranking_context in tasks
            }
            for future in as_completed(future_map):
                keyword = future_map[future]
                from app.services.memory_read import record_search
                record_search(parsed_intent.get("_memory_read_context", {}), "venue", keyword, "attempted")
                try:
                    result = future.result()
                    all_results.append(
                        f"【{keyword}搜索结果】\n{result}"
                    )
                except Exception as exc:
                    print(f"  [WARN] 搜索 {keyword} 失败: {exc}")
                    fallback = (
                        self._host._search_poi_rest_fallback_text(
                            keyword,
                            city,
                            district,
                            "venue",
                        )
                    )
                    all_results.append(
                        f"【{keyword}搜索结果】\n{fallback}"
                    )
        return "\n\n".join(all_results)

    def search_restaurants(
        self,
        city: str,
        district: str,
        parsed_intent: dict,
    ) -> str:
        """Search restaurants with hard food requirements first."""
        dining_preferences = parsed_intent.get(
            "dining_preferences",
            [],
        )
        group_type = parsed_intent.get("group_type", "family")
        mood = parsed_intent.get("mood", "")
        constraints = parsed_intent.get("constraints", [])
        special_requests = parsed_intent.get("special_requests", [])
        scenario = parsed_intent.get("scenario", {}) or {}
        hard_keywords = [
            str(item)
            for item in parsed_intent.get("hard_food_keywords", [])
            if item
        ]
        from app.domain.requirement_contract import search_terms
        search_keywords: List[str] = list(dict.fromkeys([*search_terms(parsed_intent, "food"), *hard_keywords]))
        emotional_text = " ".join(
            [
                mood,
                *dining_preferences,
                *constraints,
                *special_requests,
            ]
        )
        if (
            scenario.get("primary") == "solo_healing"
            or any(
                word in emotional_text
                for word in [
                    "情绪疗愈",
                    "散心",
                    "失恋",
                    "分手",
                    "心情不好",
                ]
            )
        ):
            search_keywords.extend(["一人食", "安静咖啡馆"])
        elif scenario.get("primary") == "couple_date":
            search_keywords.extend(["氛围感餐厅", "适合约会餐厅"])
        elif scenario.get("primary") == "friend_drink":
            search_keywords.extend(["小酒馆", "烧烤"])
        elif scenario.get("primary") == "friend_party":
            search_keywords.extend(["火锅", "聚会餐厅"])
        elif group_type == "family":
            search_keywords.append("亲子餐厅")
        else:
            search_keywords.append("餐厅")

        keyword_map = {
            "健康低卡": "轻食 沙拉",
            "减肥": "健康餐",
            "火锅": "火锅",
            "日料": "日本料理",
            "烧烤": "烧烤",
            "西餐": "西餐厅",
            "中餐": "中餐馆",
            "川菜": "川菜",
            "粤菜": "粤菜",
        }
        for preference in dining_preferences:
            for key, value in keyword_map.items():
                if (
                    key in preference
                    and value not in search_keywords
                ):
                    search_keywords.append(value)

        hard_unique = list(dict.fromkeys(hard_keywords))
        extra_keywords = [
            keyword
            for keyword in search_keywords
            if keyword not in hard_unique
        ]
        search_keywords = list(
            dict.fromkeys(
                [
                    *hard_unique,
                    *extra_keywords[
                        : max(0, 2 - len(hard_unique))
                    ],
                ]
            )
        )
        if not search_keywords:
            search_keywords = ["餐厅"]

        from app.services.memory_read import search_branches
        search_keywords = search_branches(parsed_intent.get("_memory_read_context", {}), "restaurant", search_keywords)
        location_suffix = f"{district}" if district else ""
        tasks = []
        for keyword in search_keywords:
            full_keyword = (
                f"{location_suffix}{keyword}".strip()
                if location_suffix
                else keyword
            )
            query = (
                f"请使用amap工具搜索{city}的{full_keyword}。\n"
                '[TOOL_CALL:amap:{"action":"call_tool",'
                '"tool_name":"maps_text_search","arguments":'
                f'{{"keywords":"{full_keyword}","city":"{city}"}}}}]'
            )
            ranking_context = self._build_poi_ranking_context(
                category="restaurant",
                keyword=keyword,
                full_keyword=full_keyword,
                city=city,
                district=district,
                parsed_intent=parsed_intent,
                is_hard_requirement=keyword in hard_unique,
            )
            tasks.append((keyword, full_keyword, query, ranking_context))

        all_results: List[str] = []
        with ThreadPoolExecutor(
            max_workers=min(2, len(tasks) or 1)
        ) as executor:
            future_map = {
                executor.submit(
                    propagate_poi_evidence_capture(
                        lambda keyword=keyword,
                        full_keyword=full_keyword,
                        query=query,
                        ranking_context=ranking_context: (
                            self._host._run_cached_agent_search(
                                f"restaurant::{city}::{full_keyword}",
                                lambda: self._host._new_tool_search_agent(
                                    "restaurant"
                                ),
                                query,
                                "restaurant",
                                lambda keyword=keyword: (
                                    self._host._search_poi_rest_fallback_text(
                                        keyword,
                                        city,
                                        district,
                                        "restaurant",
                                    )
                                ),
                                ranking_context,
                            )
                        )
                    )
                ): keyword
                for keyword, full_keyword, query, ranking_context in tasks
            }
            for future in as_completed(future_map):
                keyword = future_map[future]
                from app.services.memory_read import record_search
                record_search(parsed_intent.get("_memory_read_context", {}), "restaurant", keyword, "attempted")
                try:
                    result = future.result()
                    all_results.append(
                        f"【{keyword}搜索结果】\n{result}"
                    )
                except Exception as exc:
                    print(f"  [WARN] 搜索 {keyword} 失败: {exc}")
                    fallback = (
                        self._host._search_poi_rest_fallback_text(
                            keyword,
                            city,
                            district,
                            "restaurant",
                        )
                    )
                    all_results.append(
                        f"【{keyword}搜索结果】\n{fallback}"
                    )
        return "\n\n".join(all_results)
