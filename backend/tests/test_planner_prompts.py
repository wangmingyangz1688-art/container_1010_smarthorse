import hashlib
import inspect
import unittest
from unittest.mock import patch

from app.agents import activity_planner_agent
from app.agents import planner_prompts


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _intent_query_args() -> tuple:
    return (
        "老婆孩子周末看电影吃烧烤",
        "北京",
        "朝阳区",
        "2026-08-01",
        "14:00",
        4,
        "family",
        {"has_children": True, "children_ages": [5]},
    )


def _planner_query_kwargs() -> dict:
    return {
        "city": "北京",
        "district": "朝阳区",
        "date_str": "2026-08-01",
        "start_time": "14:00",
        "duration_hours": 4,
        "user_message": "老婆孩子周末看电影吃烧烤",
        "parsed_intent": {
            "group_type": "family",
            "group_size": 3,
            "group_details": {"has_children": True},
            "preferred_activities": ["电影"],
            "dining_preferences": ["烧烤"],
            "constraints": ["别离家太远"],
            "special_requests": ["少排队"],
            "mood": "轻松",
            "hard_activity_keywords": ["电影院"],
            "hard_food_keywords": ["烧烤"],
            "hard_trip_items": [
                {"kind": "venue", "keyword": "电影院"},
                {"kind": "restaurant", "keyword": "烧烤"},
            ],
            "avoid_places": ["旧影院"],
        },
        "venue_results": "【影院候选】真实影院",
        "restaurant_results": "【餐饮候选】真实烧烤店",
        "weather_info": "晴 25°C",
        "availability_info": "可预约",
        "planning_mode": "nearby_quick",
        "execution_mode": "fast",
        "home_location": {
            "longitude": 116.4,
            "latitude": 39.9,
        },
        "location_resolved": {
            "city": "北京",
            "district": "朝阳区",
        },
        "scenario": {
            "primary": "family",
            "secondary": ["weekend"],
            "signals": ["老婆孩子"],
            "prefer": ["亲子友好"],
            "avoid": ["折返"],
            "tone": "轻松实用",
        },
        "memory_context": {
            "prompt": "历史偏好安静",
            "avoid_places": ["旧餐厅"],
            "request_avoid_places": ["旧公园"],
        },
    }


class PlannerPromptTests(unittest.TestCase):
    def test_module_does_not_import_main_planner(self):
        source = inspect.getsource(planner_prompts)
        self.assertNotIn("activity_planner_agent", source)

    def test_system_prompt_hashes_preserve_migration_baseline(self):
        expected = {

            "VENUE_SEARCH_AGENT_PROMPT": (
                621,
                "dc3cd6d224c7880b3e1e8d7bf49c05a753dcdb1ea0691b1ad8f6134d6cf85509",
            ),
            "RESTAURANT_SEARCH_AGENT_PROMPT": (
                573,
                "c76728e7c6f2de9fc16f026e4d255ce0e564916d9d19dfbd9c766ba0e02d3cc7",
            ),
            "WEATHER_AGENT_PROMPT": (
                387,
                "e00bcf4a3c265b1c6597f377b8e5888ecddeea017a56c24cf5b45035c1061ddd",
            ),

        }

        for name, (length, digest) in expected.items():
            value = getattr(planner_prompts, name)
            self.assertEqual(len(value), length)
            self.assertEqual(_digest(value), digest)

    def test_tool_prompts_keep_amap_protocol_contracts(self):
        venue = planner_prompts.VENUE_SEARCH_AGENT_PROMPT
        restaurant = planner_prompts.RESTAURANT_SEARCH_AGENT_PROMPT
        weather = planner_prompts.WEATHER_AGENT_PROMPT

        self.assertIn("[TOOL_CALL:amap:", venue)
        self.assertIn('"tool_name":"maps_text_search"', venue)
        self.assertIn('"tool_name":"maps_text_search"', restaurant)
        self.assertIn('"tool_name":"maps_weather"', weather)

    def test_planner_system_prompt_keeps_output_schema_and_rules(self):
        prompt = planner_prompts.PLANNER_AGENT_PROMPT

        self.assertIn('"poi_id"', prompt)
        for field in (
            '"plan_id"',
            '"timeline"',
            '"venue_location"',
            '"budget"',
            '"executable_actions"',
            '"share_message"',
        ):
            self.assertIn(field, prompt)
        self.assertIn("所有描述必须是推荐理由", prompt)
        self.assertIn("JSON 必须完整闭合", prompt)
        self.assertIn("真实地点名称只写入 venue_name", prompt)
        self.assertIn("不得强制加入", prompt)
        self.assertIn("只提取尚未结构化的内容", planner_prompts.INTENT_AGENT_PROMPT)
        self.assertIn("不得由心情推断人数", planner_prompts.INTENT_AGENT_PROMPT)
        self.assertNotIn("必须包含至少 1 个玩乐活动", prompt)

    def test_intent_query_includes_full_context_and_hints(self):
        query = planner_prompts.build_intent_query(
            *_intent_query_args()
        )

        self.assertIn('**用户消息：** "老婆孩子周末看电影吃烧烤"', query)
        self.assertIn("- 城市：北京", query)
        self.assertIn("- 区域：朝阳区", query)
        self.assertIn("- 日期：2026-08-01", query)
        self.assertIn("- 可用时间：14:00 开始，约 4 小时", query)
        self.assertIn("- 用户选择的群体类型：family", query)
        self.assertIn('"children_ages": [5]', query)
        self.assertTrue(query.endswith("请返回 JSON（只返回 JSON，不要其他文字）。"))

    def test_intent_query_omits_empty_optional_hints(self):
        query = planner_prompts.build_intent_query(
            "随便逛逛",
            "上海",
            "",
            "2026-08-02",
            "10:00",
            3,
            "",
            {},
        )

        self.assertIn("- 区域：未指定", query)
        self.assertNotIn("用户选择的群体类型", query)
        self.assertNotIn("用户提供的群体信息", query)

    def test_representative_query_hashes_preserve_migration_baseline(self):
        intent_query = planner_prompts.build_intent_query(
            *_intent_query_args()
        )
        planner_query = planner_prompts.build_planner_query(
            **_planner_query_kwargs()
        )

        self.assertEqual(len(intent_query), 219)
        self.assertEqual(
            _digest(intent_query),
            "42632e424659319574d1050306d31cd9a41a95ffb483a44f507dc0bf33c97f22",
        )
        self.assertIn("有序硬行程只是顺序约束", planner_query)
        self.assertIn("没有用餐节点时不得生成餐厅预约", planner_query)
        self.assertIn("权威需求契约", planner_query)
        self.assertIn("检索任务及关联需求", planner_query)
        self.assertIn("禁止模型估算坐标", planner_query)
        self.assertNotIn("合理偏移", planner_query)

    def test_planner_query_fast_mode_uses_resolved_location(self):
        query = planner_prompts.build_planner_query(
            **_planner_query_kwargs()
        )

        self.assertIn("- 规划模式：附近快排", query)
        self.assertIn("- 执行模式：极速生成", query)
        self.assertIn("结构化高德 POI 候选池", query)
        self.assertIn('"longitude": 116.4', query)
        self.assertIn('"district": "朝阳区"', query)
        self.assertIn("当前位置 3-5 公里内", query)

    def test_planner_query_agent_mode_handles_missing_location_and_end_cap(self):
        kwargs = _planner_query_kwargs()
        kwargs.update(
            {
                "start_time": "22:00",
                "duration_hours": 4,
                "planning_mode": "detailed",
                "execution_mode": "agent",
                "home_location": None,
                "location_resolved": None,
            }
        )

        query = planner_prompts.build_planner_query(**kwargs)

        self.assertIn("- 规划模式：精细规划", query)
        self.assertIn("- 执行模式：深度思考", query)
        self.assertIn("- 时间范围：22:00 至 23:00（约 4 小时）", query)
        self.assertIn("用户当前位置坐标：未提供", query)
        self.assertIn("保留多智能体搜索结果", query)

    def test_planner_query_merges_ordered_hard_items_and_avoid_places(self):
        query = planner_prompts.build_planner_query(
            **_planner_query_kwargs()
        )

        self.assertIn(
            '用户本次有序硬行程：[{"kind": "venue", "keyword": "电影院"}, '
            '{"kind": "restaurant", "keyword": "烧烤"}]',
            query,
        )
        self.assertIn(
            "本次必须避开的地点/餐厅：旧餐厅, 旧影院, 旧公园",
            query,
        )

    def test_planner_query_injects_scenario_memory_candidates_and_context(self):
        query = planner_prompts.build_planner_query(
            **_planner_query_kwargs()
        )

        for text in (
            "主场景：family",
            "场景偏好：亲子友好",
            "历史偏好安静",
            "【影院候选】真实影院",
            "【餐饮候选】真实烧烤店",
            "晴 25°C",
            "可预约",
        ):
            self.assertIn(text, query)

    def test_main_module_aliases_and_private_wrappers_remain_compatible(self):
        self.assertIs(
            activity_planner_agent.INTENT_AGENT_PROMPT,
            planner_prompts.INTENT_AGENT_PROMPT,
        )
        self.assertIs(
            activity_planner_agent.PLANNER_AGENT_PROMPT,
            planner_prompts.PLANNER_AGENT_PROMPT,
        )
        planner = activity_planner_agent.MultiAgentActivityPlanner.__new__(
            activity_planner_agent.MultiAgentActivityPlanner
        )

        with patch.object(
            activity_planner_agent,
            "build_intent_query",
            return_value="intent-query",
        ) as intent_builder:
            result = planner._build_intent_query(*_intent_query_args())
        self.assertEqual(result, "intent-query")
        intent_builder.assert_called_once_with(*_intent_query_args())

        kwargs = _planner_query_kwargs()
        with patch.object(
            activity_planner_agent,
            "build_planner_query",
            return_value="planner-query",
        ) as planner_builder:
            result = planner._build_planner_query(**kwargs)
        self.assertEqual(result, "planner-query")
        planner_builder.assert_called_once_with(**kwargs)


if __name__ == "__main__":
    unittest.main()
