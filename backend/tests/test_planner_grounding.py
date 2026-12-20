import ast
import inspect
import unittest
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.agents import planner_grounding
from app.agents.activity_planner_agent import MultiAgentActivityPlanner
from app.agents.planner_grounding import (
    PlannerGroundingRuntime,
    PlannerGroundingServices,
)
from app.domain.place_evidence import assess_place_candidates
from app.services.tool_gateway import TOOL_TIMEOUT, ToolResult


def _poi(
    poi_id,
    name,
    poi_type,
    address,
    longitude,
    latitude=39.9,
):
    return SimpleNamespace(
        id=poi_id,
        name=name,
        type=poi_type,
        address=address,
        location=SimpleNamespace(
            longitude=longitude,
            latitude=latitude,
        ),
        tel="",
        rating=4.8,
    )


def _candidate(
    candidate_id,
    name,
    poi_type,
    keyword,
    category,
):
    return {
        "id": candidate_id,
        "name": name,
        "type": poi_type,
        "address": f"北京市{name}地址",
        "location": {
            "longitude": 116.4,
            "latitude": 39.9,
        },
        "keyword": keyword,
        "category": category,
    }


class _DomainSkill:
    def __init__(self, *, failure=False):
        self.failure = failure
        self.requests = []

    def assess(self, request):
        self.requests.append(request)
        if self.failure:
            return ToolResult(
                data=None,
                error_code=TOOL_TIMEOUT,
                retryable=True,
                attempts=1,
                duration_ms=1.0,
            )
        return ToolResult(
            data=assess_place_candidates(request),
            error_code=None,
            retryable=False,
            attempts=1,
            duration_ms=0.0,
        )


def _runtime(amap_service=None, skill=None):
    service = amap_service or Mock()
    services = PlannerGroundingServices(
        get_amap_service=Mock(return_value=service),
        get_place_authenticity_skill=(
            Mock(return_value=skill)
            if skill is not None
            else None
        ),
    )
    return PlannerGroundingRuntime(services=services), services


class PlannerGroundingTests(unittest.TestCase):
    def test_module_does_not_import_main_planner(self):
        tree = ast.parse(inspect.getsource(planner_grounding))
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
        runtime, services = _runtime()

        self.assertIs(runtime._services, services)
        for attribute in ("request", "plan", "run_state", "parsed_intent"):
            self.assertFalse(hasattr(runtime, attribute))
        with self.assertRaises(FrozenInstanceError):
            services.get_amap_service = Mock()
        self.assertFalse(hasattr(services, "__dict__"))

    def test_main_factory_is_fresh_and_captures_current_amap_factory(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        first_factory = Mock()
        second_factory = Mock()
        skill_factory = Mock()

        with (
            patch(
                "app.agents.activity_planner_agent.get_amap_service",
                first_factory,
            ),
            patch(
                "app.agents.activity_planner_agent.get_place_authenticity_skill",
                skill_factory,
            ),
        ):
            first = planner._planner_grounding_runtime()
        with (
            patch(
                "app.agents.activity_planner_agent.get_amap_service",
                second_factory,
            ),
            patch(
                "app.agents.activity_planner_agent.get_place_authenticity_skill",
                skill_factory,
            ),
        ):
            second = planner._planner_grounding_runtime()

        self.assertIsNot(first, second)
        self.assertIs(
            first._services.get_amap_service,
            first_factory,
        )
        self.assertIs(
            second._services.get_amap_service,
            second_factory,
        )
        self.assertIs(
            first._services.get_place_authenticity_skill,
            skill_factory,
        )

    def test_valid_existing_real_poi_short_circuits_search(self):
        runtime, services = _runtime()
        receipts = []
        item = {
            "activity_type": "play",
            "title": "北京朝阳大悦城金逸影城旗舰店游玩",
            "venue_name": "北京朝阳大悦城金逸影城旗舰店",
            "venue_address": "北京市测试路1号",
            "venue_location": {
                "longitude": 116.4,
                "latitude": 39.9,
            },
            "poi_id": "movie-1",
            "poi_provider": "amap",
            "poi_grounding_status": "locked",
            "venue_type": "电影院",
            "poi_keyword": "电影院",
            "expected_keyword": "电影院",
        }

        result = runtime.resolve_real_poi_for_plan_item(
            item=item,
            city="北京",
            district="朝阳区",
            parsed_intent={"hard_activity_keywords": ["电影院"]},
            rest_location=None,
            receipt_sink=receipts.append,
        )

        self.assertEqual(result["id"], "movie-1")
        self.assertEqual(
            result["name"],
            "北京朝阳大悦城金逸影城旗舰店",
        )
        services.get_amap_service.assert_not_called()
        self.assertEqual(receipts, [])

    def test_search_filters_avoided_candidates_and_keeps_hard_match(self):
        amap_service = Mock()
        amap_service.search_poi_rest.return_value = [
            _poi(
                "old",
                "旧星光影城",
                "电影院",
                "北京市旧路",
                116.39,
            ),
            _poi(
                "movie",
                "新星光影城",
                "电影院",
                "北京市新路",
                116.41,
            ),
            _poi(
                "mall",
                "普通商场",
                "购物服务",
                "北京市商场路",
                116.42,
            ),
        ]
        runtime, _ = _runtime(amap_service)
        receipts = []
        item = {
            "activity_type": "play",
            "title": "附近电影院",
            "venue_name": "附近电影院",
            "expected_keyword": "电影院",
        }

        result = runtime.resolve_real_poi_for_plan_item(
            item=item,
            city="北京",
            district="朝阳区",
            parsed_intent={"hard_activity_keywords": ["电影院"]},
            rest_location=None,
            avoid_places=["旧星光影城"],
            receipt_sink=receipts.append,
        )

        self.assertEqual(result["id"], "movie")
        self.assertEqual(result["name"], "新星光影城")
        amap_service.search_poi_rest.assert_called_once()
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0].candidate_id, "amap:movie")
        self.assertEqual(receipts[0].category, "venue")
        self.assertEqual(receipts[0].source, "amap_rest_grounding")
        self.assertEqual(
            receipts[0].location.source.value,
            "provider_fact",
        )

    def test_invalid_searched_candidate_does_not_emit_provider_receipt(self):
        invalid = _candidate(
            "",
            "候选地点",
            "风景名胜",
            "景点",
            "venue",
        )
        invalid["location"] = {"longitude": 0.0, "latitude": 0.0}

        self.assertIsNone(
            PlannerGroundingRuntime._grounding_receipt(invalid)
        )

    def test_grounding_receipt_rejects_unsupported_category(self):
        candidate = _candidate(
            "poi-1",
            "测试地点",
            "购物服务",
            "商场",
            "shopping",
        )

        self.assertIsNone(
            PlannerGroundingRuntime._grounding_receipt(candidate)
        )

    def test_skill_rejects_existing_poi_then_accepts_searched_replacement(self):
        skill = _DomainSkill()
        amap_service = Mock()
        amap_service.search_poi_rest.return_value = [
            _poi(
                "movie",
                "新星光影城",
                "电影院",
                "北京市朝阳区新路",
                116.41,
            )
        ]
        runtime, _ = _runtime(amap_service, skill)
        item = {
            "activity_type": "play",
            "title": "看电影",
            "venue_name": "普通购物中心",
            "venue_address": "北京市朝阳区旧路",
            "venue_location": {"longitude": 116.4, "latitude": 39.9},
            "poi_id": "mall",
            "venue_type": "购物服务",
            "expected_keyword": "电影院",
        }

        result = runtime.resolve_real_poi_for_plan_item(
            item=item,
            city="北京",
            district="朝阳区",
            parsed_intent={"hard_activity_keywords": ["电影院"]},
            rest_location=None,
        )

        self.assertEqual(result["id"], "movie")
        self.assertEqual(len(skill.requests), 1)
        amap_service.search_poi_rest.assert_called_once()

    def test_skill_success_with_zero_accepts_continues_next_search(self):
        skill = _DomainSkill()
        amap_service = Mock()
        amap_service.search_poi_rest.side_effect = [
            [
                _poi(
                    "mall",
                    "普通购物中心",
                    "购物服务",
                    "北京市朝阳区商场路",
                    116.4,
                )
            ],
            [
                _poi(
                    "movie",
                    "星光影城",
                    "电影院",
                    "北京市朝阳区影院路",
                    116.41,
                )
            ],
        ]
        runtime, _ = _runtime(amap_service, skill)

        result = runtime.resolve_real_poi_for_plan_item(
            item={
                "activity_type": "play",
                "title": "看电影",
                "venue_name": "附近电影院",
                "expected_keyword": "电影院",
            },
            city="北京",
            district="朝阳区",
            parsed_intent={"hard_activity_keywords": ["电影院"]},
            rest_location=None,
        )

        self.assertEqual(result["id"], "movie")
        self.assertEqual(len(skill.requests), 2)
        self.assertEqual(amap_service.search_poi_rest.call_count, 2)

    def test_skill_failure_uses_compatibility_rules_without_repeated_calls(self):
        skill = _DomainSkill(failure=True)
        amap_service = Mock()
        amap_service.search_poi_rest.side_effect = [
            [
                _poi(
                    "mall",
                    "普通购物中心",
                    "购物服务",
                    "北京市朝阳区商场路",
                    116.4,
                )
            ],
            [
                _poi(
                    "movie",
                    "星光影城",
                    "电影院",
                    "北京市朝阳区影院路",
                    116.41,
                )
            ],
        ]
        runtime, _ = _runtime(amap_service, skill)

        result = runtime.resolve_real_poi_for_plan_item(
            item={
                "activity_type": "play",
                "title": "看电影",
                "venue_name": "附近电影院",
                "expected_keyword": "电影院",
            },
            city="北京",
            district="朝阳区",
            parsed_intent={"hard_activity_keywords": ["电影院"]},
            rest_location=None,
        )

        self.assertEqual(result["id"], "movie")
        self.assertEqual(len(skill.requests), 1)
        self.assertEqual(amap_service.search_poi_rest.call_count, 2)

    def test_no_hard_keyword_keeps_existing_grounding_without_skill_call(self):
        skill = _DomainSkill()
        runtime, services = _runtime(skill=skill)
        item = {
            "activity_type": "play",
            "title": "公园散步",
            "venue_name": "朝阳公园",
            "venue_address": "北京市朝阳区朝阳公园南路",
            "venue_location": {"longitude": 116.48, "latitude": 39.94},
            "poi_id": "park",
            "poi_provider": "amap",
            "poi_grounding_status": "locked",
            "venue_type": "公园",
        }

        result = runtime.resolve_real_poi_for_plan_item(
            item=item,
            city="北京",
            district="朝阳区",
            parsed_intent={},
            rest_location=None,
        )

        self.assertEqual(result["id"], "park")
        self.assertEqual(skill.requests, [])
        services.get_amap_service.assert_not_called()

    def test_unproven_model_poi_id_is_not_trusted(self):
        amap_service = Mock()
        amap_service.search_poi_rest.return_value = []
        runtime, _ = _runtime(amap_service=amap_service)
        item = {
            "activity_type": "play",
            "title": "山林轻度徒步",
            "venue_name": "模型生成的山庄",
            "venue_address": "南京市玄武区测试路1号",
            "venue_location": {"longitude": 118.8, "latitude": 32.0},
            "poi_id": "hallucinated-id",
            "venue_type": "风景名胜",
            "expected_keyword": "爬山",
        }

        result = runtime.resolve_real_poi_for_plan_item(
            item=item,
            city="南京",
            district="玄武区",
            parsed_intent={"hard_activity_keywords": ["爬山"]},
            rest_location=None,
        )

        self.assertIsNone(result)
        self.assertGreater(amap_service.search_poi_rest.call_count, 0)


    def test_keywords_put_expected_hard_item_first(self):
        venue_keywords = (
            PlannerGroundingRuntime.build_agent_poi_lock_keywords(
                {
                    "activity_type": "play",
                    "title": "唱歌收尾",
                    "expected_keyword": "KTV",
                },
                {"hard_activity_keywords": ["电影院", "KTV"]},
            )
        )
        food_keywords = (
            PlannerGroundingRuntime.build_agent_poi_lock_keywords(
                {
                    "activity_type": "eat",
                    "title": "晚餐",
                    "expected_keyword": "烧烤",
                },
                {"hard_food_keywords": ["烧烤"]},
            )
        )

        self.assertEqual(venue_keywords[0], "KTV")
        self.assertIn("量贩KTV", venue_keywords)
        self.assertEqual(food_keywords[0], "烧烤")

    def test_ranking_prioritizes_actual_hard_requirement(self):
        candidates = [
            _candidate(
                "mall",
                "普通购物中心",
                "购物服务",
                "电影院",
                "venue",
            ),
            _candidate(
                "movie",
                "星光影城",
                "电影院",
                "电影院",
                "venue",
            ),
        ]

        selected = PlannerGroundingRuntime.rank_agent_poi_candidates(
            {
                "activity_type": "play",
                "expected_keyword": "电影院",
            },
            candidates,
            {"hard_activity_keywords": ["电影院"]},
        )

        self.assertEqual(selected["id"], "movie")

    def test_candidate_pool_locking_applies_matching_real_poi(self):
        plan = {
            "timeline": [
                {
                    "activity_type": "play",
                    "title": "星光影城游玩",
                    "venue_name": "星光影城",
                },
                {
                    "activity_type": "eat",
                    "title": "晚餐",
                    "venue_name": "附近餐厅",
                },
            ]
        }
        candidates = {
            "venues": [
                _candidate(
                    "movie",
                    "星光影城",
                    "电影院",
                    "电影院",
                    "venue",
                )
            ],
            "restaurants": [
                _candidate(
                    "food",
                    "炭火烧烤",
                    "烧烤",
                    "烧烤",
                    "restaurant",
                )
            ],
        }

        PlannerGroundingRuntime.lock_plan_locations_to_candidates(
            plan,
            candidates,
        )

        self.assertEqual(plan["timeline"][0]["poi_id"], "movie")
        self.assertEqual(plan["timeline"][1]["poi_id"], "food")

    def test_agent_lock_records_success_and_failure(self):
        amap_service = Mock()

        def search(keyword, *args, **kwargs):
            if "电影院" in keyword:
                return [
                    _poi(
                        "movie",
                        "星光影城",
                        "电影院",
                        "北京市测试路",
                        116.41,
                    )
                ]
            return []

        amap_service.search_poi_rest.side_effect = search
        runtime, _ = _runtime(amap_service)
        plan = {
            "timeline": [
                {
                    "activity_type": "play",
                    "title": "看电影",
                    "venue_name": "附近电影院",
                },
                {
                    "activity_type": "eat",
                    "title": "吃烧烤",
                    "venue_name": "附近餐厅",
                },
            ]
        }
        intent = {
            "hard_trip_items": [
                {"kind": "venue", "keyword": "电影院"},
                {"kind": "restaurant", "keyword": "烧烤"},
            ],
            "hard_activity_keywords": ["电影院"],
            "hard_food_keywords": ["烧烤"],
        }

        runtime.lock_agent_plan_to_real_pois(
            plan,
            {"city": "北京", "district": "朝阳区"},
            intent,
        )

        self.assertEqual(plan["poi_lock_report"]["locked"], 1)
        self.assertEqual(
            plan["poi_lock_report"]["failed"],
            ["吃烧烤"],
        )
        self.assertEqual(plan["timeline"][0]["poi_id"], "movie")
        self.assertTrue(plan["timeline"][1]["poi_lock_failed"])

    def test_same_call_catalog_locks_identity_with_uncertain_semantics(self):
        runtime, services = _runtime()
        receipts = []
        plan = {
            "timeline": [
                {
                    "activity_type": "play",
                    "title": "山林轻度徒步",
                    "poi_lock_failed": True,
                    "venue_name": "钟山风景名胜区",
                },
                {
                    "activity_type": "play",
                    "title": "足疗按摩放松",
                    "venue_name": "月宫足道",
                },
            ]
        }
        candidates = {
            "venues": [
                {
                    "id": "mountain-1",
                    "name": "钟山风景名胜区",
                    "type": "风景名胜;风景名胜相关",
                    "address": "南京市玄武区石象路7号",
                    "location": {"longitude": 118.84, "latitude": 32.06},
                    "category": "venue",
                },
                {
                    "id": "massage-1",
                    "name": "月宫足道",
                    "type": "生活服务;洗浴推拿场所",
                    "address": "南京市管家桥65号",
                    "location": {"longitude": 118.78, "latitude": 32.04},
                    "category": "venue",
                },
            ],
            "restaurants": [],
        }
        intent = {
            "hard_trip_items": [
                {"kind": "venue", "keyword": "爬山"},
                {"kind": "venue", "keyword": "足疗按摩"},
            ],
            "hard_activity_keywords": ["爬山", "足疗按摩"],
        }

        runtime.lock_agent_plan_to_real_pois(
            plan,
            {"city": "南京", "district": "玄武区"},
            intent,
            poi_candidates=candidates,
            receipt_sink=receipts.append,
        )

        self.assertEqual(plan["poi_lock_report"], {"locked": 2, "failed": []})
        self.assertEqual(
            [item["poi_grounding_status"] for item in plan["timeline"]],
            ["locked", "locked"],
        )
        self.assertEqual(
            [item["requirement_match_status"] for item in plan["timeline"]],
            ["uncertain", "matched"],
        )
        self.assertTrue(all("poi_lock_failed" not in item for item in plan["timeline"]))
        self.assertEqual([receipt.source for receipt in receipts], [
            "amap_context_candidate",
            "amap_context_candidate",
        ])
        services.get_amap_service.assert_not_called()

    def test_main_grounding_wrapper_delegates_to_runtime(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        runtime = Mock()
        planner._planner_grounding_runtime = Mock(return_value=runtime)
        plan = {"timeline": []}
        request = {"city": "北京"}
        intent = {}

        planner._lock_agent_plan_to_real_pois(
            plan,
            request,
            intent,
        )

        runtime.lock_agent_plan_to_real_pois.assert_called_once_with(
            plan,
            request,
            intent,
            poi_candidates=None,
            receipt_sink=None,
        )


    def test_walking_copy_is_removed_from_poi_identity_keywords(self):
        keywords = PlannerGroundingRuntime.build_agent_poi_lock_keywords(
            {
                "activity_type": "play",
                "title": "长青公园慢走散步",
                "venue_name": "长青公园",
            },
            {"hard_experience_requirements": ["散步"]},
        )

        self.assertEqual(keywords[0], "长青公园")
        self.assertNotIn("长青公园慢走散步", keywords)
        self.assertNotIn("散步", keywords)

    def test_compound_district_is_split_without_separator(self):
        queries = PlannerGroundingRuntime.build_agent_poi_search_queries(
            "长青公园",
            "浦东/黄浦",
        )

        self.assertEqual(
            queries,
            ["浦东长青公园", "黄浦长青公园", "长青公园"],
        )
        self.assertTrue(all("/" not in query for query in queries))

    def test_compound_district_can_ground_specific_park(self):
        amap_service = Mock()

        def search(keyword, *args, **kwargs):
            if keyword == "浦东长青公园":
                return [
                    _poi(
                        "park-1",
                        "长青公园",
                        "风景名胜;公园广场;公园",
                        "上海市浦东新区长清路11号",
                        121.5,
                        31.18,
                    )
                ]
            return []

        amap_service.search_poi_rest.side_effect = search
        runtime, _ = _runtime(amap_service)

        result = runtime.resolve_real_poi_for_plan_item(
            item={
                "activity_type": "play",
                "title": "长青公园慢走散步",
                "venue_name": "长青公园",
                "expected_keyword": "公园",
            },
            city="上海",
            district="浦东/黄浦",
            parsed_intent={
                "hard_activity_keywords": ["公园"],
                "hard_experience_requirements": ["散步"],
            },
            rest_location=None,
        )

        self.assertEqual(result["id"], "park-1")
        searched = [
            call.args[0]
            for call in amap_service.search_poi_rest.call_args_list
        ]
        self.assertTrue(all("/" not in query for query in searched))


if __name__ == "__main__":
    unittest.main()
