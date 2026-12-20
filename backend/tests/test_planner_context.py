import ast
import inspect
import threading
import unittest
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from app.agents import planner_context
from app.agents.activity_planner_agent import MultiAgentActivityPlanner
from app.agents.planner_context import (
    CachedAgentSearch,
    PlannerContextRuntime,
    PlannerContextServices,
)
from app.models.schemas import Location, POIInfo
from app.services.poi_evidence_capture import (
    PROCESS_CACHE_REPLAY,
    AgentPOIEvidenceCollector,
    AgentPOIEvidenceRecord,
    bind_poi_evidence_capture,
    capture_agent_poi_response,
)


def _candidate(poi, keyword, category):
    if isinstance(poi, dict):
        source = poi
    else:
        source = vars(poi)
    location = source.get("location", {})
    if hasattr(location, "model_dump"):
        location = location.model_dump()
    elif hasattr(location, "dict"):
        location = location.dict()
    return {
        "id": source.get("id", ""),
        "name": source.get("name", ""),
        "type": source.get("type", ""),
        "address": source.get("address", ""),
        "location": location,
        "search_keyword": keyword,
        "category": category,
    }


def _runtime():
    host = Mock()
    host.venue_agent = object()
    host.restaurant_agent = object()
    host.weather_agent = object()
    host._ensure_tool_agents = Mock()
    host._new_tool_search_agent = Mock(side_effect=lambda category: object())
    host._search_venues = Mock(return_value="venues")
    host._search_restaurants = Mock(return_value="restaurants")
    host._get_weather_info = Mock(return_value="weather")
    host._get_weather_info_fast = Mock(return_value="fast-weather")
    host._check_restaurant_availability = Mock(
        return_value={"available": True}
    )
    host._build_fast_search_keywords = Mock(
        side_effect=lambda _intent, category: (
            ["公园"] if category == "venue" else ["餐厅"]
        )
    )
    host._dedupe_candidates = Mock(
        side_effect=lambda candidates: list(candidates)
    )
    host._format_poi_candidates_for_prompt = Mock(
        side_effect=lambda candidates, title: (
            f"{title}:{','.join(item['name'] for item in candidates)}"
        )
    )
    host._run_cached_agent_search = Mock(return_value="agent-result")
    host._is_unusable_agent_search_result = Mock(return_value=False)
    host._search_poi_rest_fallback_text = Mock(
        return_value="rest-fallback"
    )

    amap_service = Mock()
    mock_service = Mock()
    search_cache = {}
    search_cache_lock = threading.Lock()
    services = PlannerContextServices(
        get_amap_service=Mock(return_value=amap_service),
        get_mock_service=Mock(return_value=mock_service),
        run_agent_observed=Mock(return_value="agent-weather"),
        observed_context_task=lambda _component, callback: callback(),
        propagate_run_trace=lambda callback: callback,
        location_to_dict=lambda location: dict(location),
        location_factory=lambda **kwargs: SimpleNamespace(**kwargs),
        poi_to_candidate=_candidate,
        is_avoided_place=lambda name, avoided: name in (avoided or []),
        has_valid_location=lambda location: bool(
            location
            and location.get("longitude")
            and location.get("latitude")
        ),
        search_cache=search_cache,
        search_cache_lock=search_cache_lock,
    )
    return (
        PlannerContextRuntime(host, services=services),
        host,
        services,
        amap_service,
        mock_service,
    )


class PlannerContextTests(unittest.TestCase):
    def test_search_agent_factory_creates_history_isolated_instances(self):
        planner = MultiAgentActivityPlanner.__new__(MultiAgentActivityPlanner)
        planner.llm = object()
        planner.amap_tool = object()
        planner.venue_agent = object()
        planner.restaurant_agent = object()
        planner.weather_agent = object()
        first = Mock()
        second = Mock()

        with patch(
            "app.agents.activity_planner_agent.SimpleAgent",
            side_effect=[first, second],
        ) as agent_type:
            first_result = planner._new_tool_search_agent("venue")
            second_result = planner._new_tool_search_agent("venue")

        self.assertIs(first_result, first)
        self.assertIs(second_result, second)
        self.assertIsNot(first_result, second_result)
        self.assertEqual(agent_type.call_count, 2)
        first.add_tool.assert_called_once_with(
            planner.amap_tool,
            auto_expand=False,
        )
        second.add_tool.assert_called_once_with(
            planner.amap_tool,
            auto_expand=False,
        )

    def test_module_does_not_import_main_planner(self):
        tree = ast.parse(inspect.getsource(planner_context))
        imports = {
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        }

        self.assertNotIn(
            "app.agents.activity_planner_agent",
            imports,
        )
        self.assertNotIn("activity_planner_agent", imports)

    def test_runtime_is_request_stateless_and_services_are_immutable(self):
        runtime, host, services, _, _ = _runtime()

        self.assertIs(runtime._host, host)
        self.assertIs(runtime._services, services)
        for attribute in (
            "request",
            "city",
            "parsed_intent",
            "results",
            "run_state",
        ):
            self.assertFalse(hasattr(runtime, attribute))
        with self.assertRaises(FrozenInstanceError):
            services.search_cache = {}
        self.assertFalse(hasattr(services, "__dict__"))

    def test_main_factory_is_fresh_and_reuses_process_cache(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        planner._search_cache = {}
        planner._search_cache_lock = threading.Lock()
        first_amap = Mock()
        second_amap = Mock()

        with patch(
            "app.agents.activity_planner_agent.get_amap_service",
            return_value=first_amap,
        ) as first_factory:
            first = planner._planner_context_runtime()
        with patch(
            "app.agents.activity_planner_agent.get_amap_service",
            return_value=second_amap,
        ) as second_factory:
            second = planner._planner_context_runtime()

        self.assertIsNot(first, second)
        self.assertIs(
            first._services.search_cache,
            planner._search_cache,
        )
        self.assertIs(
            second._services.search_cache_lock,
            planner._search_cache_lock,
        )
        self.assertIs(first._services.get_amap_service, first_factory)
        self.assertIs(second._services.get_amap_service, second_factory)

    def test_location_without_coordinates_preserves_manual_context(self):
        runtime, _, services, _, _ = _runtime()

        result = runtime.resolve_location_context(
            "北京",
            "朝阳区",
            None,
        )

        self.assertEqual(
            result,
            (
                "北京",
                "朝阳区",
                {
                    "source": "manual_city",
                    "city": "北京",
                    "district": "朝阳区",
                    "formatted_address": "",
                },
            ),
        )
        services.get_amap_service.assert_not_called()

    def test_location_reverse_geocode_fills_missing_city_and_district(self):
        runtime, _, _, amap_service, _ = _runtime()
        amap_service.reverse_geocode.return_value = {
            "city": "深圳市",
            "district": "南山区",
            "formatted_address": "深圳市南山区测试路",
        }

        city, district, resolved = runtime.resolve_location_context(
            "",
            "",
            {"longitude": "113.9", "latitude": "22.5"},
        )

        self.assertEqual(city, "深圳")
        self.assertEqual(district, "南山区")
        self.assertEqual(resolved["source"], "home_location_regeo")
        self.assertEqual(
            resolved["formatted_address"],
            "深圳市南山区测试路",
        )
        amap_service.reverse_geocode.assert_called_once_with(
            longitude=113.9,
            latitude=22.5,
        )

    def test_location_reverse_geocode_failure_keeps_coordinates_source(self):
        runtime, _, _, amap_service, _ = _runtime()
        amap_service.reverse_geocode.side_effect = RuntimeError("offline")

        city, district, resolved = runtime.resolve_location_context(
            "",
            "",
            {"longitude": 1, "latitude": 2},
        )

        self.assertEqual((city, district), ("", ""))
        self.assertEqual(resolved["source"], "home_location")

    def test_agent_weather_serializes_direct_service_result(self):
        runtime, host, services, amap_service, _ = _runtime()
        amap_service.get_weather.return_value = [
            SimpleNamespace(
                date="2026-07-31",
                day_weather="晴",
                night_weather="多云",
                day_temp="32",
                night_temp="25",
                wind_direction="南",
                wind_power="3",
            )
        ]

        result = runtime.get_weather_info("广州")

        self.assertIn('"day_weather": "晴"', result)
        host._ensure_tool_agents.assert_not_called()
        services.run_agent_observed.assert_not_called()

    def test_agent_weather_failure_uses_existing_weather_agent(self):
        runtime, host, services, amap_service, _ = _runtime()
        amap_service.get_weather.side_effect = RuntimeError("offline")

        result = runtime.get_weather_info("广州")

        self.assertEqual(result, "agent-weather")
        host._ensure_tool_agents.assert_called_once_with()
        services.run_agent_observed.assert_called_once_with(
            host.weather_agent,
            "请查询广州的天气信息",
            component="planner.llm.weather",
            purpose="weather_tool_session",
        )

    def test_fast_weather_failure_never_starts_tool_agents(self):
        runtime, host, services, amap_service, _ = _runtime()
        amap_service.get_weather_rest.side_effect = RuntimeError(
            "offline"
        )

        result = runtime.get_weather_info_fast("成都")

        self.assertEqual(result, "未获取到成都的天气数据")
        host._ensure_tool_agents.assert_not_called()
        services.run_agent_observed.assert_not_called()

    def test_restaurant_availability_preserves_arguments(self):
        runtime, _, services, _, mock_service = _runtime()
        mock_service.batch_check_restaurant_availability.return_value = {
            "available": False
        }

        result = runtime.check_restaurant_availability(
            "上海",
            4,
            "18:30",
        )

        self.assertEqual(result, {"available": False})
        services.get_mock_service.assert_called_once_with()
        mock_service.batch_check_restaurant_availability.assert_called_once_with(
            city="上海",
            party_size=4,
            time="18:30",
        )

    def test_process_cache_hit_miss_and_size_cleanup(self):
        runtime, _, services, _, _ = _runtime()
        services.search_cache["hit"] = "cached"

        self.assertEqual(
            runtime.run_cached_agent_search("hit", lambda: object(), "query"),
            "cached",
        )
        services.run_agent_observed.assert_not_called()

        services.search_cache.update(
            {f"old-{index}": "value" for index in range(81)}
        )
        result = runtime.run_cached_agent_search(
            "new",
            lambda: "agent",
            "query",
        )

        self.assertEqual(result, "agent-weather")
        self.assertEqual(
            services.search_cache,
            {"new": CachedAgentSearch(text="agent-weather")},
        )
        services.run_agent_observed.assert_called_once_with(
            "agent",
            "query",
            component="planner.llm.search",
            purpose="search_tool_session",
        )

    def test_unusable_agent_search_patterns_remain_stable(self):
        self.assertTrue(
            PlannerContextRuntime.is_unusable_agent_search_result("")
        )
        self.assertTrue(
            PlannerContextRuntime.is_unusable_agent_search_result(
                "搜索工具暂时无法使用"
            )
        )
        self.assertTrue(
            PlannerContextRuntime.is_unusable_agent_search_result(
                "请您直接在美团查询"
            )
        )
        self.assertFalse(
            PlannerContextRuntime.is_unusable_agent_search_result(
                "找到三个真实地点"
            )
        )

    def test_valid_mcp_evidence_overrides_unusable_text_without_rest(self):
        runtime, _, services, _, _ = _runtime()
        poi = POIInfo(
            id="poi-mcp",
            name="测试公园",
            type="公园",
            address="测试路1号",
            location=Location(longitude=116.4, latitude=39.9),
        )

        def capture_mcp_result(*_args, **_kwargs):
            capture_agent_poi_response(
                keyword="公园",
                parsed=True,
                pois=(poi,),
            )
            return "搜索工具暂时无法使用"

        services.run_agent_observed.side_effect = capture_mcp_result
        fallback = Mock(return_value="rest-result")
        collector = AgentPOIEvidenceCollector()

        with bind_poi_evidence_capture(collector, category="venue"):
            result = runtime.run_cached_agent_search(
                "mcp-priority",
                lambda: object(),
                "query",
                "venue",
                fallback,
            )

        self.assertEqual(result, "公园 MCP 结构化 POI 结果:测试公园")
        fallback.assert_not_called()
        self.assertEqual(len(collector.snapshot()), 1)
        self.assertEqual(services.search_cache["mcp-priority"].text, result)

    def test_valid_mcp_evidence_overrides_agent_exception_without_rest(self):
        runtime, _, services, _, _ = _runtime()
        poi = POIInfo(
            id="poi-mcp",
            name="测试公园",
            type="公园",
            address="测试路1号",
            location=Location(longitude=116.4, latitude=39.9),
        )

        def capture_then_fail(*_args, **_kwargs):
            capture_agent_poi_response(
                keyword="公园",
                parsed=True,
                pois=(poi,),
            )
            raise RuntimeError("agent finalization failed")

        services.run_agent_observed.side_effect = capture_then_fail
        fallback = Mock(return_value="rest-result")
        collector = AgentPOIEvidenceCollector()

        with bind_poi_evidence_capture(collector, category="venue"):
            result = runtime.run_cached_agent_search(
                "mcp-before-agent-error",
                lambda: object(),
                "query",
                "venue",
                fallback,
            )

        self.assertEqual(result, "公园 MCP 结构化 POI 结果:测试公园")
        fallback.assert_not_called()
        self.assertEqual(len(collector.snapshot()), 1)



    def test_rest_fallback_filters_invalid_candidates_and_formats_valid(self):
        runtime, host, _, amap_service, _ = _runtime()
        amap_service.search_poi_rest.return_value = [
            {
                "name": "真实公园",
                "address": "测试路1号",
                "location": {"longitude": 113.1, "latitude": 23.1},
            },
            {
                "name": "无地址地点",
                "address": "",
                "location": {"longitude": 113.2, "latitude": 23.2},
            },
        ]

        result = runtime.search_poi_rest_fallback_text(
            "公园",
            "广州",
            "天河区",
            "venue",
        )

        self.assertEqual(
            result,
            "因 MCP 失败或搜索结果不合要求，触发 REST 兜底:真实公园",
        )
        amap_service.search_poi_rest.assert_called_once_with(
            "天河区公园",
            "广州",
            citylimit=True,
            offset=8,
        )
        host._format_poi_candidates_for_prompt.assert_called_once()

    def test_rest_fallback_preserves_empty_and_error_text(self):
        runtime, _, _, amap_service, _ = _runtime()
        amap_service.search_poi_rest.return_value = []

        self.assertEqual(
            runtime.search_poi_rest_fallback_text(
                "公园",
                "广州",
                "",
                "venue",
            ),
            "高德 REST 兜底未找到可用真实 POI。",
        )
        amap_service.search_poi_rest.side_effect = RuntimeError("offline")
        self.assertEqual(
            runtime.search_poi_rest_fallback_text(
                "公园",
                "广州",
                "",
                "venue",
            ),
            "高德 REST 兜底搜索失败。",
        )

    def test_parallel_context_preserves_four_tasks_and_progress(self):
        runtime, host, _, _, _ = _runtime()
        progress = []

        result = runtime.collect_planning_context_parallel(
            "北京",
            "朝阳区",
            {"group_size": 5},
            "18:00",
            lambda *args: progress.append(args),
        )

        self.assertEqual(
            result,
            {
                "venue_results": "venues",
                "restaurant_results": "restaurants",
                "weather_response": "weather",
                "availability_info": {"available": True},
                "poi_candidates": {"venues": [], "restaurants": []},
                "poi_candidate_evidence": {
                    "status": "UNAVAILABLE",
                    "source": "agent_tool_same_call",
                    "source_counts": {},
                    "categories": {
                        "venue": {
                            "status": "UNAVAILABLE",
                            "attempt_count": 0,
                            "parsed_count": 0,
                            "candidate_count": 0,
                        },
                        "restaurant": {
                            "status": "UNAVAILABLE",
                            "attempt_count": 0,
                            "parsed_count": 0,
                            "candidate_count": 0,
                        },
                    },
                },
                "fast_candidate_quality": {},
            },
        )
        host._ensure_tool_agents.assert_called_once_with()
        host._check_restaurant_availability.assert_called_once_with(
            city="北京",
            party_size=5,
            time="18:00",
        )
        self.assertIn(
            (3, 7, 58, "[OK] 场所、餐厅、天气和可用性已汇总"),
            progress,
        )
        self.assertEqual(len(progress), 6)

    def test_cache_hit_replays_same_call_evidence_into_new_request(self):
        runtime, _, services, _, _ = _runtime()
        poi = POIInfo(
            id="poi-1",
            name="测试公园",
            type="公园",
            address="测试路1号",
            location=Location(longitude=116.4, latitude=39.9),
        )
        record = AgentPOIEvidenceRecord(
            category="venue",
            keyword="公园",
            parsed=True,
            pois=(poi,),
        )
        services.search_cache["hit"] = CachedAgentSearch(
            text="cached",
            evidence=(record,),
        )
        collector = AgentPOIEvidenceCollector()

        with bind_poi_evidence_capture(collector, category="venue"):
            result = runtime.run_cached_agent_search(
                "hit",
                lambda: object(),
                "query",
                "venue",
            )

        self.assertEqual(result, "cached")
        replayed = collector.snapshot()
        self.assertEqual(len(replayed), 1)
        self.assertEqual(replayed[0].source, PROCESS_CACHE_REPLAY)
        self.assertEqual(replayed[0].pois, record.pois)
        services.run_agent_observed.assert_not_called()

    def test_parallel_context_reports_same_call_and_cache_sources(self):
        runtime, host, services, _, _ = _runtime()
        poi = POIInfo(
            id="poi-1",
            name="测试公园",
            type="公园",
            address="测试路1号",
            location=Location(longitude=116.4, latitude=39.9),
        )

        def capture_venue(*_args):
            capture_agent_poi_response(
                keyword="公园",
                parsed=True,
                pois=(poi,),
            )
            return "venues"

        host._search_venues.side_effect = capture_venue
        first = runtime.collect_planning_context_parallel(
            "北京",
            "朝阳区",
            {"group_size": 2},
            "18:00",
            Mock(),
        )
        self.assertEqual(
            first["poi_candidate_evidence"]["source_counts"],
            {"amap_mcp_same_call": 1},
        )

        record = AgentPOIEvidenceRecord(
            category="venue",
            keyword="公园",
            parsed=True,
            pois=(poi,),
        )
        services.search_cache["venue-cache"] = CachedAgentSearch(
            text="cached venues",
            evidence=(record,),
        )

        def replay_venue(*_args):
            return runtime.run_cached_agent_search(
                "venue-cache",
                lambda: object(),
                "query",
                "venue",
            )

        host._search_venues.side_effect = replay_venue
        second = runtime.collect_planning_context_parallel(
            "北京",
            "朝阳区",
            {"group_size": 2},
            "18:00",
            Mock(),
        )
        self.assertEqual(
            second["poi_candidate_evidence"]["source_counts"],
            {PROCESS_CACHE_REPLAY: 1},
        )

    def test_agent_text_without_structured_evidence_uses_and_caches_fallback(self):
        runtime, _, services, _, _ = _runtime()
        poi = POIInfo(
            id="poi-rest",
            name="测试公园",
            type="公园",
            address="测试路1号",
            location=Location(longitude=116.4, latitude=39.9),
        )
        created_agents = []

        def agent_factory():
            agent = object()
            created_agents.append(agent)
            return agent

        def fallback():
            collector = AgentPOIEvidenceRecord(
                category="venue",
                keyword="公园",
                parsed=True,
                pois=(poi,),
                source="amap_rest_existing_fallback",
            )
            from app.services.poi_evidence_capture import (
                get_current_poi_evidence_collector,
            )

            get_current_poi_evidence_collector().add(collector)
            return "rest-result"

        services.run_agent_observed.return_value = "plausible prose only"
        first_collector = AgentPOIEvidenceCollector()
        with bind_poi_evidence_capture(first_collector, category="venue"):
            first = runtime.run_cached_agent_search(
                "venue-key",
                agent_factory,
                "query",
                "venue",
                fallback,
            )

        second_collector = AgentPOIEvidenceCollector()
        with bind_poi_evidence_capture(second_collector, category="venue"):
            second = runtime.run_cached_agent_search(
                "venue-key",
                agent_factory,
                "query",
                "venue",
                fallback,
            )

        self.assertEqual(first, "rest-result")
        self.assertEqual(second, "rest-result")
        self.assertEqual(len(created_agents), 1)
        self.assertEqual(
            first_collector.snapshot()[0].source,
            "amap_rest_existing_fallback",
        )
        self.assertEqual(
            second_collector.snapshot()[0].source,
            PROCESS_CACHE_REPLAY,
        )

    def test_identity_only_mcp_evidence_uses_location_bearing_fallback(self):
        runtime, _, services, _, _ = _runtime()
        fallback_poi = POIInfo(
            id="poi-rest",
            name="测试公园",
            type="公园",
            address="测试路1号",
            location=Location(longitude=116.4, latitude=39.9),
        )

        def capture_identity_only(*_args, **_kwargs):
            capture_agent_poi_response(
                keyword="公园",
                parsed=True,
                pois=(),
            )
            return "provider identity-only result"

        def fallback():
            from app.services.poi_evidence_capture import (
                get_current_poi_evidence_collector,
            )

            get_current_poi_evidence_collector().add(
                AgentPOIEvidenceRecord(
                    category="venue",
                    keyword="公园",
                    parsed=True,
                    pois=(fallback_poi,),
                    source="amap_rest_existing_fallback",
                )
            )
            return "location-bearing REST result"

        services.run_agent_observed.side_effect = capture_identity_only
        collector = AgentPOIEvidenceCollector()
        with bind_poi_evidence_capture(collector, category="venue"):
            result = runtime.run_cached_agent_search(
                "venue-identity-only",
                lambda: object(),
                "query",
                "venue",
                fallback,
            )

        records = collector.snapshot()
        self.assertEqual(result, "location-bearing REST result")
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].pois, ())
        self.assertEqual(
            records[1].source,
            "amap_rest_existing_fallback",
        )

    def test_uncached_searches_use_distinct_agent_factory_results(self):
        runtime, _, services, _, _ = _runtime()
        created_agents = []

        def agent_factory():
            agent = object()
            created_agents.append(agent)
            return agent

        services.run_agent_observed.return_value = "result"
        runtime.run_cached_agent_search("one", agent_factory, "q1")
        runtime.run_cached_agent_search("two", agent_factory, "q2")

        self.assertEqual(len(created_agents), 2)
        first_agent = services.run_agent_observed.call_args_list[0].args[0]
        second_agent = services.run_agent_observed.call_args_list[1].args[0]
        self.assertIsNot(first_agent, second_agent)

    def test_failed_agent_and_fallback_result_is_not_cached(self):
        runtime, _, services, _, _ = _runtime()
        services.run_agent_observed.side_effect = RuntimeError("offline")
        fallback = Mock(return_value="fallback unavailable")

        result = runtime.run_cached_agent_search(
            "failed-key",
            lambda: object(),
            "query",
            "venue",
            fallback,
        )

        self.assertEqual(result, "fallback unavailable")
        self.assertNotIn("failed-key", services.search_cache)
        fallback.assert_called_once_with()

    def test_fast_context_filters_avoided_poi_and_marks_quality(self):
        runtime, host, _, amap_service, _ = _runtime()
        amap_service.search_poi_rest.side_effect = [
            [
                {
                    "name": "旧公园",
                    "address": "旧路",
                    "location": {
                        "longitude": 113.1,
                        "latitude": 23.1,
                    },
                },
                {
                    "name": "新公园",
                    "address": "新路",
                    "location": {
                        "longitude": 113.2,
                        "latitude": 23.2,
                    },
                },
            ],
            [
                {
                    "name": "新餐厅",
                    "address": "餐厅路",
                    "location": {
                        "longitude": 113.3,
                        "latitude": 23.3,
                    },
                }
            ],
        ]
        progress = []

        result = runtime.collect_planning_context_fast(
            "广州",
            "天河区",
            {
                "group_size": 2,
                "_home_location": {
                    "longitude": 113.0,
                    "latitude": 23.0,
                },
            },
            "19:00",
            ["旧公园"],
            lambda *args: progress.append(args),
        )

        self.assertEqual(
            [item["name"] for item in result["poi_candidates"]["venues"]],
            ["新公园"],
        )
        self.assertEqual(
            [item["name"] for item in result["poi_candidates"]["restaurants"]],
            ["新餐厅"],
        )
        self.assertEqual(
            result["fast_candidate_quality"],
            {
                "low": True,
                "venue_count": 1,
                "restaurant_count": 1,
            },
        )
        self.assertEqual(amap_service.search_poi_rest.call_count, 2)
        for invocation in amap_service.search_poi_rest.call_args_list:
            self.assertEqual(invocation.kwargs["offset"], 6)
            self.assertEqual(invocation.kwargs["radius"], 5000)
            self.assertEqual(
                invocation.kwargs["location"].longitude,
                113.0,
            )
        host._ensure_tool_agents.assert_not_called()
        self.assertIn(
            (3, 7, 58, "[FAST] 真实地点、餐厅、天气和可用性已汇总"),
            progress,
        )

    def test_venue_search_keeps_all_hard_keywords_and_uses_rest_fallback(self):
        runtime, host, _, _, _ = _runtime()
        host._run_cached_agent_search.side_effect = [
            "rest-fallback",
            "电影院结果",
            "KTV结果",
            "桌游结果",
        ]
        host._is_unusable_agent_search_result.side_effect = (
            lambda value: "无法使用" in value
        )

        result = runtime.search_venues(
            "深圳",
            "南山区",
            {
                "group_type": "friends",
                "hard_activity_keywords": [
                    "密室逃脱",
                    "电影院",
                    "KTV",
                    "桌游",
                ],
            },
        )

        cache_keys = {
            invocation.args[0]
            for invocation in host._run_cached_agent_search.call_args_list
        }
        self.assertEqual(
            cache_keys,
            {
                "venue::深圳::南山区密室逃脱",
                "venue::深圳::南山区电影院",
                "venue::深圳::南山区KTV",
                "venue::深圳::南山区桌游",
            },
        )
        host._search_poi_rest_fallback_text.assert_not_called()
        self.assertIn("【密室逃脱搜索结果】\nrest-fallback", result)
        query = host._run_cached_agent_search.call_args_list[0].args[2]
        self.assertIn('"tool_name":"maps_text_search"', query)
        self.assertTrue(query.endswith("}}]"))

    def test_single_hard_venue_keyword_does_not_expand_optional_searches(self):
        runtime, host, _, _, _ = _runtime()

        runtime.search_venues(
            "深圳",
            "南山区",
            {
                "group_type": "friends",
                "hard_activity_keywords": ["公园"],
                "preferred_activities": ["公园"],
            },
        )

        cache_keys = [
            invocation.args[0]
            for invocation in host._run_cached_agent_search.call_args_list
        ]
        self.assertEqual(cache_keys, ["venue::深圳::南山区公园"])

    def test_restaurant_search_keeps_all_hard_food_keywords(self):
        runtime, host, _, _, _ = _runtime()

        result = runtime.search_restaurants(
            "成都",
            "锦江区",
            {
                "group_type": "friends",
                "hard_food_keywords": ["烧烤", "火锅", "日料"],
            },
        )

        cache_keys = {
            invocation.args[0]
            for invocation in host._run_cached_agent_search.call_args_list
        }
        self.assertEqual(
            cache_keys,
            {
                "restaurant::成都::锦江区烧烤",
                "restaurant::成都::锦江区火锅",
                "restaurant::成都::锦江区日料",
            },
        )
        self.assertEqual(result.count("搜索结果】"), 3)
        host._search_poi_rest_fallback_text.assert_not_called()

    def test_main_compatibility_wrappers_delegate(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        runtime = Mock()
        runtime.resolve_location_context.return_value = (
            "北京",
            "朝阳区",
            {},
        )
        runtime.get_weather_info.return_value = "weather"
        runtime.get_weather_info_fast.return_value = "fast-weather"
        runtime.check_restaurant_availability.return_value = {}
        runtime.collect_planning_context_parallel.return_value = {
            "mode": "agent"
        }
        runtime.collect_planning_context_fast.return_value = {
            "mode": "fast"
        }
        runtime.run_cached_agent_search.return_value = "cached"
        runtime.search_poi_rest_fallback_text.return_value = "fallback"
        runtime.search_venues.return_value = "venues"
        runtime.search_restaurants.return_value = "restaurants"
        report = Mock()

        with patch.object(
            planner,
            "_planner_context_runtime",
            return_value=runtime,
        ):
            self.assertEqual(
                planner._resolve_location_context(
                    "北京",
                    "朝阳区",
                    None,
                )[0],
                "北京",
            )
            self.assertEqual(planner._get_weather_info("北京"), "weather")
            self.assertEqual(
                planner._get_weather_info_fast("北京"),
                "fast-weather",
            )
            planner._check_restaurant_availability(
                "北京",
                3,
                "18:00",
            )
            planner._collect_planning_context_parallel(
                "北京",
                "朝阳区",
                {},
                "18:00",
                report,
            )
            planner._collect_planning_context_fast(
                "北京",
                "朝阳区",
                {},
                "18:00",
                [],
                report,
            )
            planner._run_cached_agent_search(
                "key",
                lambda: "agent",
                "query",
            )
            self.assertTrue(
                planner._is_unusable_agent_search_result(
                    "搜索失败"
                )
            )
            planner._search_poi_rest_fallback_text(
                "公园",
                "北京",
                "朝阳区",
                "venue",
            )
            planner._search_venues("北京", "朝阳区", {})
            planner._search_restaurants("北京", "朝阳区", {})

        runtime.collect_planning_context_parallel.assert_called_once()
        runtime.collect_planning_context_fast.assert_called_once()
        runtime.search_venues.assert_called_once_with(
            "北京",
            "朝阳区",
            {},
        )
        runtime.search_restaurants.assert_called_once_with(
            "北京",
            "朝阳区",
            {},
        )


if __name__ == "__main__":
    unittest.main()
