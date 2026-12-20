import ast
import inspect
import unittest

from app.agents import planner_quality
from app.agents.activity_planner_agent import MultiAgentActivityPlanner


def _timeline_item(
    order,
    activity_type,
    title,
    start,
    end,
    *,
    name="",
    poi_type="",
    cost=0,
):
    item = {
        "order": order,
        "activity_type": activity_type,
        "title": title,
        "start_time": start,
        "end_time": end,
        "estimated_cost": cost,
    }
    if activity_type != "transport":
        item.update({
            "venue_name": name,
            "venue_address": f"北京市{name}地址",
            "venue_location": {
                "longitude": 116.4 + order * 0.001,
                "latitude": 39.9,
            },
            "venue_type": poi_type,
            "poi_type": poi_type,
            "tags": [poi_type] if poi_type else [],
        })
    return item


def _valid_plan():
    return {
        "plan_id": "plan-quality",
        "city": "北京",
        "date": "2026-07-30",
        "start_time": "14:00",
        "end_time": "18:00",
        "timeline": [
            _timeline_item(
                1,
                "transport",
                "出发",
                "14:00",
                "14:20",
                cost=10,
            ),
            {
                **_timeline_item(
                    2,
                    "play",
                    "北京朝阳大悦城金逸影城旗舰店游玩",
                    "14:20",
                    "15:50",
                    name="北京朝阳大悦城金逸影城旗舰店",
                    poi_type="电影院",
                    cost=120,
                ),
                "booking_available": True,
                "booking_type": "activity_ticket",
            },
            _timeline_item(
                3,
                "transport",
                "前往餐厅",
                "15:50",
                "16:10",
                cost=10,
            ),
            {
                **_timeline_item(
                    4,
                    "eat",
                    "炭火烧烤用餐",
                    "16:10",
                    "17:10",
                    name="炭火烧烤",
                    poi_type="烧烤",
                    cost=180,
                ),
                "party_size": 2,
            },
            _timeline_item(
                5,
                "extra",
                "欢乐KTV收尾",
                "17:10",
                "18:00",
                name="欢乐KTV",
                poi_type="KTV",
                cost=60,
            ),
        ],
        "budget": {
            "activities": 120,
            "dining": 180,
            "transportation": 20,
            "extras": 60,
            "total": 380,
        },
        "executable_actions": [
            {
                "action_type": "book_restaurant",
                "description": "预约炭火烧烤",
                "params": {"restaurant_name": "炭火烧烤", "time": "16:10"},
            },
            {
                "action_type": "book_activity",
                "description": "购买星光影城门票",
                "params": {"venue_name": "北京朝阳大悦城金逸影城旗舰店", "time": "14:20"},
            },
        ],
        "share_message": "今天去看电影、吃烧烤、唱KTV。",
        "overall_tips": "提前预约。",
    }


def _hard_intent():
    return {
        "hard_trip_items": [
            {"kind": "venue", "keyword": "电影院"},
            {"kind": "restaurant", "keyword": "烧烤"},
            {"kind": "venue", "keyword": "KTV"},
        ],
        "hard_activity_keywords": ["电影院", "KTV"],
        "hard_food_keywords": ["烧烤"],
        "group_details": {},
    }


class PlannerQualityTests(unittest.TestCase):
    def test_module_does_not_import_main_planner(self):
        tree = ast.parse(inspect.getsource(planner_quality))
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

    def test_hard_expectations_follow_non_transport_kind_order(self):
        plan = _valid_plan()

        planner_quality.annotate_timeline_hard_expectations(
            plan,
            _hard_intent(),
        )

        non_transport = [
            item
            for item in plan["timeline"]
            if item["activity_type"] != "transport"
        ]
        self.assertEqual(
            [item["expected_keyword"] for item in non_transport],
            ["电影院", "烧烤", "KTV"],
        )

    def test_category_only_meal_is_annotated_and_validated_by_kind(self):
        plan = _valid_plan()
        intent = {
            "hard_trip_items": [
                {"kind": "venue", "keyword": "电影院"},
                {"kind": "restaurant", "keyword": ""},
            ],
            "hard_activity_keywords": ["电影院"],
            "hard_food_keywords": [],
            "group_details": {},
        }

        planner_quality.annotate_timeline_hard_expectations(plan, intent)
        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "北京"},
            intent,
        )
        non_transport = [
            item
            for item in plan["timeline"]
            if item["activity_type"] != "transport"
        ]

        self.assertEqual(non_transport[1]["expected_keyword"], "")
        self.assertFalse(any(
            issue.get("category") == "hard_requirement"
            for issue in report["issues"]
        ))

    def test_missing_category_only_meal_has_readable_validation_issue(self):
        plan = _valid_plan()
        plan["timeline"] = [
            item for item in plan["timeline"] if item["activity_type"] != "eat"
        ]
        intent = {
            "hard_trip_items": [
                {"kind": "venue", "keyword": "电影院"},
                {"kind": "restaurant", "keyword": ""},
            ],
            "hard_activity_keywords": ["电影院"],
            "hard_food_keywords": [],
            "group_details": {},
        }

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "北京"},
            intent,
        )
        messages = [
            issue["message"]
            for issue in report["issues"]
            if issue.get("category") == "hard_requirement"
        ]

        self.assertTrue(any("餐饮节点" in message for message in messages))

    def test_ordered_subset_never_authorizes_trimming_other_stops(self):
        plan = _valid_plan()
        plan["timeline"].extend([
            _timeline_item(
                6,
                "transport",
                "去散步",
                "18:00",
                "18:10",
                cost=10,
            ),
            _timeline_item(
                7,
                "extra",
                "公园散步",
                "18:10",
                "18:40",
                name="测试公园",
                poi_type="公园",
                cost=0,
            ),
        ])
        plan["end_time"] = "18:40"

        planner_quality.trim_extra_nodes_after_hard_trip(
            plan,
            _hard_intent(),
        )

        self.assertEqual(len(plan["timeline"]), 7)
        self.assertEqual(plan["end_time"], "18:40")
        self.assertEqual(
            [item["order"] for item in plan["timeline"]],
            [1, 2, 3, 4, 5, 6, 7],
        )
        self.assertEqual(plan["budget"]["total"], 380)

    def test_trim_keeps_plan_when_hard_trip_is_not_fully_covered(self):
        plan = _valid_plan()
        plan["timeline"][-1]["venue_name"] = "普通公园"
        plan["timeline"][-1]["venue_type"] = "公园"

        planner_quality.trim_extra_nodes_after_hard_trip(
            plan,
            _hard_intent(),
        )

        self.assertEqual(len(plan["timeline"]), 5)
        self.assertEqual(plan["end_time"], "18:00")

    def test_weather_exception_strategy_marks_bad_weather_active(self):
        strategies = planner_quality.build_exception_strategies(
            "雷雨，强风",
            {},
        )

        self.assertEqual(len(strategies), 4)
        self.assertTrue(strategies[3]["active"])
        self.assertIn("室内", strategies[3]["strategy"])

    def test_reason_enrichment_replaces_only_vague_copy(self):
        plan = {
            "timeline": [
                {
                    "activity_type": "play",
                    "title": "公园",
                    "venue_name": "朝阳公园",
                    "description": "环境优美",
                },
                {
                    "activity_type": "eat",
                    "title": "餐厅",
                    "venue_name": "家庭餐厅",
                    "description": "这段具体理由已经足够完整，不应被覆盖",
                },
            ]
        }

        planner_quality.enrich_plan_reasons(
            plan,
            {
                "group_type": "family",
                "group_details": {"has_children": True},
            },
            "带孩子轻松玩",
        )

        self.assertIn("孩子跑跳放电", plan["timeline"][0]["description"])
        self.assertEqual(
            plan["timeline"][1]["description"],
            "这段具体理由已经足够完整，不应被覆盖",
        )

    def test_valid_plan_passes_without_validator_errors(self):
        report = planner_quality.validate_plan_rules(
            _valid_plan(),
            {"city": "北京"},
            _hard_intent(),
        )

        self.assertTrue(report["passed"])
        self.assertEqual(report["error_count"], 0)
        self.assertEqual(report["score"], 100)

    def test_validator_reports_geo_time_execution_and_hard_failures(self):
        plan = _valid_plan()
        plan["timeline"][1]["venue_name"] = "附近电影院"
        plan["timeline"][1]["venue_address"] = "北京市普通商场地址"
        plan["timeline"][1]["venue_location"] = {
            "longitude": 0,
            "latitude": 0,
        }
        plan["timeline"][1]["venue_type"] = "购物服务"
        plan["timeline"][1]["poi_type"] = "购物服务"
        plan["timeline"][3]["start_time"] = "15:30"
        plan["timeline"][3]["venue_name"] = "普通餐厅"
        plan["timeline"][3]["venue_address"] = "北京市普通餐厅地址"
        plan["timeline"][3]["venue_type"] = "餐厅"
        plan["timeline"][3]["poi_type"] = "餐厅"
        plan["executable_actions"] = []

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "北京"},
            _hard_intent(),
        )
        categories = {
            issue["category"] for issue in report["issues"]
        }

        self.assertFalse(report["passed"])
        self.assertTrue(
            {"geo", "time", "execution", "hard_requirement"}
            <= categories
        )

    def test_locked_poi_with_uncertain_semantics_is_a_warning_not_an_error(self):
        plan = _valid_plan()
        activity = plan["timeline"][1]
        activity.update({
            "title": "山林轻度徒步",
            "venue_name": "钟山风景名胜区",
            "venue_type": "风景名胜;风景名胜相关",
            "poi_type": "风景名胜;风景名胜相关",
            "poi_id": "mountain-1",
            "poi_grounding_status": "locked",
            "requirement_match_status": "uncertain",
            "expected_keyword": "爬山",
            "hard_requirement": "爬山",
            "booking_available": False,
        })
        # This fixture changes a cinema into a scenic site; do not leave an
        # unrelated cinema booking in a test about semantic uncertainty.
        plan["executable_actions"] = plan["executable_actions"][:1]

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "北京"},
            {
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "爬山"},
                ],
                "hard_activity_keywords": ["爬山"],
            },
        )
        requirement_issues = [
            issue
            for issue in report["issues"]
            if issue.get("category") in {"hard_requirement", "requirement_match"}
        ]

        self.assertTrue(report["passed"])
        self.assertEqual(report["error_count"], 0)
        self.assertEqual(report["warning_count"], 1)
        self.assertEqual(requirement_issues[0]["category"], "requirement_match")
        self.assertIn("已锁定真实高德 POI", requirement_issues[0]["message"])

    def test_shanghai_road_names_do_not_trigger_cross_city_warning(self):
        plan = _valid_plan()
        plan["city"] = "上海"
        non_transport = [
            item
            for item in plan["timeline"]
            if item["activity_type"] != "transport"
        ]
        non_transport[0]["venue_address"] = "南京西路1333号"
        non_transport[0]["poi_city"] = "上海市"
        non_transport[1]["venue_address"] = "南京西路325号"
        non_transport[1]["poi_city"] = "上海市"
        non_transport[2]["venue_address"] = "重庆西路500号"
        non_transport[2]["poi_city"] = "上海市"

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "上海"},
            _hard_intent(),
        )
        geo_warnings = [
            issue
            for issue in report["issues"]
            if (
                issue.get("severity") == "warning"
                and issue.get("category") == "geo"
            )
        ]

        self.assertEqual(geo_warnings, [])
        self.assertEqual(report["score"], 100)

    def test_structured_chongqing_city_triggers_cross_city_warning(self):
        plan = _valid_plan()
        plan["city"] = "上海"
        non_transport = [
            item
            for item in plan["timeline"]
            if item["activity_type"] != "transport"
        ]
        non_transport[0]["venue_address"] = "渝中区中山一路321号"
        non_transport[0]["poi_city"] = "重庆市"
        non_transport[0]["poi_adcode"] = "500103"
        non_transport[1]["venue_address"] = "上海市静安区南京西路325号"
        non_transport[1]["poi_city"] = "上海市"
        non_transport[2]["venue_address"] = "上海市静安区北京西路500号"
        non_transport[2]["poi_city"] = "上海市"

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "上海"},
            _hard_intent(),
        )
        geo_warnings = [
            issue
            for issue in report["issues"]
            if issue.get("category") == "geo"
        ]

        self.assertEqual(len(geo_warnings), 1)
        self.assertIn("重庆市", geo_warnings[0]["message"])
        self.assertIn("与用户城市 上海 不一致", geo_warnings[0]["message"])

    def test_validator_preserves_budget_and_fallback_warning_semantics(self):
        plan = _valid_plan()
        plan["is_fallback"] = True
        plan["fallback_reason"] = "planner_json_parse_failed"
        plan["budget"]["total"] = 900

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "北京", "budget_limit": 400},
            _hard_intent(),
        )
        categories = [
            issue["category"] for issue in report["issues"]
        ]

        self.assertTrue(report["passed"])
        self.assertIn("fallback", categories)
        self.assertIn("budget", categories)
        self.assertEqual(report["error_count"], 0)
        self.assertGreaterEqual(report["warning_count"], 2)

    def test_family_scenario_metadata_does_not_trigger_self_conflict(self):
        plan = _valid_plan()
        scenario = {
            "primary": "family_kid",
            "prefer": ["亲子友好", "有休息点"],
            "avoid": [
                "不适合孩子",
                "酒吧",
                "恐怖密室",
                "长时间排队",
            ],
        }
        plan["scenario"] = scenario
        plan["parsed_intent"] = {"scenario": scenario}
        plan["memory_context"] = {
            "scenario": scenario,
            "stable_preferences": ["避开酒吧和恐怖密室"],
        }
        plan["exception_strategies"] = [
            {"strategy": "若密室不适合则切换亲子乐园"},
        ]
        intent = {
            "group_details": {"has_children": True},
            "scenario": scenario,
        }

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "北京"},
            intent,
        )
        scenario_issues = [
            issue
            for issue in report["issues"]
            if issue.get("category") == "scenario_match"
        ]

        self.assertEqual(scenario_issues, [])
        self.assertTrue(report["passed"])
        self.assertEqual(report["score"], 100)

    def test_family_scenario_still_flags_real_forbidden_itinerary(self):
        plan = _valid_plan()
        plan["timeline"][-1].update({
            "title": "恐怖密室逃脱",
            "description": "进入恐怖主题密室完成解谜",
            "venue_name": "惊悚密室逃脱馆",
            "venue_type": "密室逃脱",
            "poi_type": "密室逃脱",
            "tags": ["恐怖", "密室"],
        })
        intent = {"group_details": {"has_children": True}}

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "北京"},
            intent,
        )
        scenario_issues = [
            issue
            for issue in report["issues"]
            if issue.get("category") == "scenario_match"
        ]

        self.assertEqual(len(scenario_issues), 1)
        self.assertIn("密室", scenario_issues[0]["message"])
        self.assertIn("恐怖", scenario_issues[0]["message"])
        self.assertEqual(report["score"], 82)

    def test_validator_flags_healing_copy_and_scenario_conflict(self):
        plan = _valid_plan()
        plan["share_message"] = "保证治好失恋，晚上去酒吧。"
        intent = {
            **_hard_intent(),
            "mood": "失恋，想安静散心",
        }

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "北京"},
            intent,
        )
        categories = {
            issue["category"] for issue in report["issues"]
        }

        self.assertFalse(report["passed"])
        self.assertIn("scenario_match", categories)
        self.assertIn("copy_safety", categories)

    def test_healing_avoid_copy_does_not_count_as_actual_couple_content(self):
        plan = _valid_plan()
        plan["timeline"][-1].update({
            "title": "河畔公园散步",
            "description": "沿水边慢走，安静放松。",
            "venue_name": "河畔公园",
            "venue_type": "公园",
            "poi_type": "公园",
            "tags": ["散步", "安静"],
        })
        plan["share_message"] = "今天避开情侣约会氛围，去看展和喝咖啡。"
        plan["overall_tips"] = "不要前往情侣打卡点，按自己的节奏来。"

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "北京"},
            {
                "mood": "情绪疗愈",
                "constraints": ["避开情侣约会场景"],
                "group_details": {},
            },
        )
        scenario_issues = [
            issue
            for issue in report["issues"]
            if issue.get("category") == "scenario_match"
        ]

        self.assertEqual(scenario_issues, [])
        self.assertEqual(report["score"], 100)

    def test_art_museum_satisfies_one_exhibition_semantic_requirement(self):
        plan = _valid_plan()
        plan["timeline"][1].update({
            "title": "沉浸看展",
            "venue_name": "江苏省工艺美术馆",
            "venue_type": "科教文化服务;美术馆",
            "poi_type": "科教文化服务;美术馆",
            "venue_address": "南京市江宁区天元西路199号",
            "tags": ["看展", "文艺"],
        })

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "南京"},
            {
                "hard_activity_keywords": [
                    "博物馆",
                    "展览馆",
                    "美术馆",
                ],
                "group_details": {},
            },
        )

        self.assertFalse(any(
            issue.get("category") == "hard_requirement"
            for issue in report["issues"]
        ))

    def test_explicit_two_gallery_stops_still_require_two_nodes(self):
        plan = _valid_plan()
        plan["timeline"][1].update({
            "title": "沉浸看展",
            "venue_name": "江苏省工艺美术馆",
            "venue_type": "科教文化服务;美术馆",
            "poi_type": "科教文化服务;美术馆",
            "venue_address": "南京市江宁区天元西路199号",
            "tags": ["看展", "文艺"],
        })

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "南京"},
            {
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "博物馆"},
                    {"kind": "venue", "keyword": "展览馆"},
                ],
                "hard_activity_keywords": ["博物馆", "展览馆"],
                "group_details": {},
            },
        )

        hard_issues = [
            issue
            for issue in report["issues"]
            if issue.get("category") == "hard_requirement"
        ]
        self.assertEqual(len(hard_issues), 1)
        self.assertIn("展览馆", hard_issues[0]["message"])

    def test_main_quality_wrappers_keep_private_compatibility(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        plan = _valid_plan()

        report = planner._validate_plan_rules(
            plan,
            {"city": "北京"},
            _hard_intent(),
        )
        strategies = planner._build_exception_strategies("晴", {})

        self.assertTrue(report["passed"])
        self.assertEqual(len(strategies), 4)


    def test_grounded_park_description_satisfies_walking_experience(self):
        plan = _valid_plan()
        park = plan["timeline"][1]
        park.update({
            "title": "长青公园游玩",
            "venue_name": "长青公园",
            "venue_type": "公园",
            "poi_type": "公园",
            "description": "陪爸妈沿公园步道慢走散步，累了可以坐下休息。",
            "tags": ["安静", "适老"],
        })

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "上海"},
            {
                "hard_experience_requirements": ["散步"],
                "group_details": {},
            },
        )

        self.assertFalse(any(
            issue.get("category") == "experience_requirement"
            for issue in report["issues"]
        ))

    def test_transport_walking_does_not_satisfy_walking_experience(self):
        plan = _valid_plan()
        plan["timeline"][0].update({
            "title": "步行散步前往活动地点",
            "description": "步行约20分钟",
            "transportation": "步行",
        })

        report = planner_quality.validate_plan_rules(
            plan,
            {"city": "北京"},
            {
                "hard_experience_requirements": ["散步"],
                "group_details": {},
            },
        )

        experience_issues = [
            issue
            for issue in report["issues"]
            if issue.get("category") == "experience_requirement"
        ]
        self.assertEqual(len(experience_issues), 1)
        self.assertIn("散步", experience_issues[0]["message"])


if __name__ == "__main__":
    unittest.main()
