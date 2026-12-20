import ast
import inspect
import json
import unittest
from dataclasses import FrozenInstanceError
from unittest.mock import Mock, patch

from app.agents import fast_planner as fast_planner_module
from app.agents.activity_planner_agent import MultiAgentActivityPlanner
from app.agents.fast_planner import FastPlannerRuntime, FastPlannerServices


def _candidate(
    candidate_id,
    name,
    poi_type,
    keyword,
    category,
    longitude,
):
    return {
        "id": candidate_id,
        "name": name,
        "type": poi_type,
        "address": f"{name}地址",
        "location": {
            "longitude": longitude,
            "latitude": 39.9,
        },
        "keyword": keyword,
        "category": category,
    }


def _candidates():
    return {
        "venues": [
            _candidate(
                "venue-mall",
                "普通购物中心",
                "购物服务",
                "商场",
                "venue",
                116.40,
            ),
            _candidate(
                "venue-movie",
                "星光影城",
                "电影院",
                "电影院",
                "venue",
                116.41,
            ),
            _candidate(
                "venue-ktv",
                "欢乐KTV",
                "KTV",
                "KTV",
                "venue",
                116.42,
            ),
        ],
        "restaurants": [
            _candidate(
                "food-cafe",
                "安静咖啡馆",
                "咖啡厅",
                "咖啡",
                "restaurant",
                116.43,
            ),
            _candidate(
                "food-bbq",
                "炭火烧烤",
                "烧烤",
                "烧烤",
                "restaurant",
                116.44,
            ),
        ],
    }


def _intent():
    return {
        "group_size": 2,
        "group_type": "friends",
        "preferred_activities": ["电影"],
        "hard_activity_keywords": ["电影院"],
        "hard_food_keywords": ["烧烤"],
        "hard_trip_items": [
            {"kind": "venue", "keyword": "电影院"},
            {"kind": "restaurant", "keyword": "烧烤"},
            {"kind": "venue", "keyword": "KTV"},
        ],
    }


class _Host:
    def __init__(self):
        self.planner_agent = object()
        self.annotation_calls = []
        self.exception_calls = []

    def _annotate_timeline_hard_expectations(self, plan, parsed_intent):
        self.annotation_calls.append((plan, parsed_intent))

    def _build_exception_strategies(
        self,
        weather_summary,
        parsed_intent,
    ):
        self.exception_calls.append((weather_summary, parsed_intent))
        return [{"type": "test"}]


def _services(**overrides):
    values = {
        "run_agent_observed": Mock(
            return_value=json.dumps(
                {
                    "main_venue_index": 1,
                    "restaurant_index": 1,
                    "extra_venue_index": 2,
                    "reasons": {
                        "play": "LLM主活动理由",
                        "eat": "LLM餐厅理由",
                        "extra": "LLM收尾理由",
                    },
                },
                ensure_ascii=False,
            )
        ),
        "safe_parse_json": json.loads,
        "default_date": Mock(return_value="2026-07-29"),
        "new_plan_id": Mock(
            side_effect=lambda prefix: f"plan_{prefix}_fixed",
        ),
    }
    values.update(overrides)
    return FastPlannerServices(**values)


class FastPlannerTests(unittest.TestCase):
    def setUp(self):
        self.host = _Host()
        self.services = _services()
        self.runtime = FastPlannerRuntime(
            self.host,
            services=self.services,
        )

    def test_extracted_module_does_not_import_main_planner(self):
        tree = ast.parse(inspect.getsource(fast_planner_module))
        imported_modules = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        imported_modules.update(
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        )

        self.assertNotIn(
            "app.agents.activity_planner_agent",
            imported_modules,
        )
        self.assertNotIn("activity_planner_agent", imported_modules)

    def test_runtime_is_request_stateless_and_services_are_immutable(self):
        self.assertIs(self.runtime._host, self.host)
        self.assertIs(self.runtime._services, self.services)
        for attribute in ("request", "plan", "run_state", "parsed_intent"):
            self.assertFalse(hasattr(self.runtime, attribute))
        with self.assertRaises(FrozenInstanceError):
            self.services.default_date = Mock()
        self.assertFalse(hasattr(self.services, "__dict__"))

    def test_main_factory_is_fresh_and_captures_current_observer(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        planner.planner_agent = object()
        first_observer = Mock()
        second_observer = Mock()

        with patch(
            "app.agents.activity_planner_agent._run_agent_observed",
            first_observer,
        ):
            first = planner._fast_planner_runtime()
        with patch(
            "app.agents.activity_planner_agent._run_agent_observed",
            second_observer,
        ):
            second = planner._fast_planner_runtime()

        self.assertIsNot(first, second)
        self.assertIs(
            first._services.run_agent_observed,
            first_observer,
        )
        self.assertIs(
            second._services.run_agent_observed,
            second_observer,
        )

    def test_main_create_plan_wrapper_delegates_to_runtime(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        runtime = Mock()
        runtime.create_plan.return_value = {"plan_id": "delegated"}
        planner._fast_planner_runtime = Mock(return_value=runtime)
        kwargs = {
            "request": {"city": "北京"},
            "parsed_intent": {},
            "scenario": {},
            "memory_context": {},
            "poi_candidates": {},
            "weather_response": "",
            "availability_info": {},
        }

        result = planner._create_fast_plan(**kwargs)

        self.assertEqual(result, {"plan_id": "delegated"})
        runtime.create_plan.assert_called_once_with(**kwargs)

    def test_bounded_index_clamps_and_uses_fallback(self):
        self.assertEqual(
            FastPlannerRuntime.bounded_index(99, 3, 0),
            2,
        )
        self.assertEqual(
            FastPlannerRuntime.bounded_index("bad", 3, 1),
            1,
        )
        self.assertEqual(
            FastPlannerRuntime.bounded_index(1, 0, 1),
            0,
        )

    def test_rule_selection_prioritizes_explicit_movie_and_barbecue(self):
        candidates = _candidates()

        result = FastPlannerRuntime.select_candidates_by_rules(
            _intent(),
            {"primary": "couple_date", "prefer": ["咖啡"]},
            candidates["venues"],
            candidates["restaurants"],
        )

        self.assertEqual(result["main_venue_index"], 1)
        self.assertEqual(result["restaurant_index"], 1)
        self.assertEqual(result["source"], "fast_rules")

    def test_llm_selection_clamps_indices_and_records_observation(self):
        candidates = _candidates()
        self.services.run_agent_observed.return_value = json.dumps({
            "main_venue_index": 99,
            "restaurant_index": -3,
            "extra_venue_index": "bad",
            "reasons": {"play": "具体理由"},
        })

        result = self.runtime.select_candidates_with_llm(
            request={"message": "看电影吃烧烤"},
            parsed_intent=_intent(),
            scenario={"primary": "couple_date"},
            memory_context={"used_labels": ["历史标签"]},
            venues=candidates["venues"],
            restaurants=candidates["restaurants"],
        )

        self.assertEqual(result["main_venue_index"], 2)
        self.assertEqual(result["restaurant_index"], 0)
        self.assertIn(result["extra_venue_index"], range(3))
        self.assertEqual(result["source"], "fast_llm")
        self.services.run_agent_observed.assert_called_once()
        call = self.services.run_agent_observed.call_args
        self.assertEqual(
            call.kwargs["component"],
            "planner.llm.fast_selection",
        )

    def test_llm_failure_falls_back_to_rule_selection(self):
        candidates = _candidates()
        services = _services(
            run_agent_observed=Mock(side_effect=RuntimeError("offline")),
        )
        runtime = FastPlannerRuntime(self.host, services=services)

        result = runtime.select_candidates_with_llm(
            request={"message": "看电影吃烧烤"},
            parsed_intent=_intent(),
            scenario={"primary": "couple_date"},
            memory_context={},
            venues=candidates["venues"],
            restaurants=candidates["restaurants"],
        )

        self.assertEqual(result["source"], "fast_rules")
        self.assertEqual(result["main_venue_index"], 1)
        self.assertEqual(result["restaurant_index"], 1)

    def test_hard_trip_enforcement_preserves_requested_order(self):
        candidates = _candidates()

        result = self.runtime.enforce_hard_trip_selection(
            {
                "main_venue_index": 0,
                "restaurant_index": 0,
                "extra_venue_index": 0,
            },
            _intent(),
            candidates["venues"],
            candidates["restaurants"],
        )

        self.assertEqual(result["main_venue_index"], 1)
        self.assertEqual(result["restaurant_index"], 1)
        self.assertEqual(result["extra_venue_index"], 2)
        self.assertTrue(result["hard_trip_enforced"])

    def test_candidate_shortage_is_explicit_and_does_not_call_llm(self):
        plan = self.runtime.create_plan(
            request={
                "city": "北京",
                "start_time": "14:00",
                "duration_hours": 4,
            },
            parsed_intent=_intent(),
            scenario={"primary": "friend_party"},
            memory_context={},
            poi_candidates={"venues": [], "restaurants": []},
            weather_response="",
            availability_info={},
        )

        self.assertEqual(plan["plan_id"], "plan_shortage_fixed")
        self.assertEqual(plan["timeline"], [])
        self.assertFalse(plan["quality_report"]["passed"])
        self.assertTrue(
            plan["poi_candidate_summary"]["low_candidate_quality"],
        )
        self.services.run_agent_observed.assert_not_called()

    def test_full_plan_uses_real_candidates_and_shared_host_policies(self):
        candidates = _candidates()
        candidates["venues"][1]["average_cost"] = 50
        candidates["restaurants"][1]["average_cost"] = 120
        intent = _intent()

        plan = self.runtime.create_plan(
            request={
                "message": "先看电影，再吃烧烤，最后唱KTV",
                "city": "北京",
                "district": "朝阳区",
                "date": "2026-07-30",
                "start_time": "14:00",
                "duration_hours": 4,
                "home_location": {
                    "longitude": 116.39,
                    "latitude": 39.89,
                },
            },
            parsed_intent=intent,
            scenario={"primary": "friend_party", "prefer": []},
            memory_context={"used_labels": ["不应进入选择"]},
            poi_candidates=candidates,
            weather_response=json.dumps([
                {
                    "day_weather": "晴",
                    "day_temp": "30",
                    "night_temp": "22",
                }
            ]),
            availability_info={"source": "test"},
        )

        self.assertEqual(plan["plan_id"], "plan_fast_fixed")
        self.assertEqual(
            [item["venue_name"] for item in plan["timeline"]],
            ["", "星光影城", "", "炭火烧烤", "欢乐KTV"],
        )
        self.assertEqual(
            [plan["timeline"][index]["title"] for index in (1, 3, 4)],
            ["游玩安排", "用餐安排", "轻松收尾"],
        )
        for item in plan["timeline"]:
            if item.get("venue_name"):
                self.assertNotIn(item["venue_name"], item["title"])
        self.assertEqual(plan["start_time"], "14:00")
        self.assertEqual(plan["end_time"], "18:00")
        self.assertEqual(plan["timeline"][1]["estimated_cost"], 100)
        self.assertEqual(plan["timeline"][1]["price_source"], "amap_reference")
        self.assertEqual(plan["timeline"][3]["estimated_cost"], 240)
        self.assertEqual(plan["timeline"][3]["reference_unit_price"], 120)
        self.assertEqual(plan["timeline"][4]["price_source"], "system_estimate")
        self.assertEqual(plan["budget"]["total"], 420)
        self.assertEqual(len(plan["executable_actions"]), 2)
        self.assertEqual(plan["exception_strategies"], [{"type": "test"}])
        self.assertEqual(len(self.host.annotation_calls), 1)
        self.assertEqual(len(self.host.exception_calls), 1)
        prompt = self.services.run_agent_observed.call_args.args[1]
        self.assertNotIn("不应进入选择", prompt)

    def test_helpers_keep_weather_group_reason_and_tag_semantics(self):
        weather = FastPlannerRuntime.summarize_weather(json.dumps([
            {
                "day_weather": "小雨",
                "day_temp": "25",
                "night_temp": "19",
            }
        ]))
        group = FastPlannerRuntime.build_group_summary(
            {"group_size": 2},
            {"primary": "couple_date"},
        )
        reason = FastPlannerRuntime.fast_reason(
            {"name": "星光影城"},
            "play",
            {},
            {"primary": "couple_date"},
        )
        tags = FastPlannerRuntime.fast_tags(
            "play",
            {},
            {"primary": "couple_date"},
            _candidates()["venues"][1],
        )

        self.assertIn("小雨", weather)
        self.assertEqual(group, "2人情侣约会")
        self.assertIn("拍照和聊天", reason)
        self.assertEqual(
            tags,
            ["真实POI", "玩乐", "电影院", "约会", "出片"],
        )


if __name__ == "__main__":
    unittest.main()
