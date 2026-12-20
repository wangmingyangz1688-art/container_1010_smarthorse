import ast
import inspect
import io
import unittest
from contextlib import redirect_stdout
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.agents import activity_planner_agent, planner_intent
from app.agents.activity_planner_agent import MultiAgentActivityPlanner
from app.agents.planner_intent import (
    PlannerIntentRuntime,
    PlannerIntentServices,
)
from app.agents.planner_poi_rules import (
    _append_unique,
    _canonical_hard_trip_items,
    _message_has_positive_trigger,
)


def _runtime(*, parsed=None, run_side_effect=None):
    host = SimpleNamespace(intent_agent=object())
    run_agent_observed = Mock(
        return_value="model-response",
        side_effect=run_side_effect,
    )
    safe_parse_json = Mock(return_value=parsed)
    services = PlannerIntentServices(
        run_agent_observed=run_agent_observed,
        safe_parse_json=safe_parse_json,
        append_unique=_append_unique,
        canonical_hard_trip_items=_canonical_hard_trip_items,
        message_has_positive_trigger=_message_has_positive_trigger,
    )
    return (
        PlannerIntentRuntime(host, services=services),
        host,
        services,
    )


class PlannerIntentTests(unittest.TestCase):
    def test_module_does_not_import_main_planner(self):
        tree = ast.parse(inspect.getsource(planner_intent))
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
        runtime, host, services = _runtime()

        self.assertIs(runtime._host, host)
        self.assertIs(runtime._services, services)
        for attribute in (
            "message",
            "request",
            "parsed_intent",
            "group_type_hint",
            "run_state",
        ):
            self.assertFalse(hasattr(runtime, attribute))
        with self.assertRaises(FrozenInstanceError):
            services.safe_parse_json = Mock()
        self.assertFalse(hasattr(services, "__dict__"))

    def test_main_factory_is_fresh_and_uses_existing_dependencies(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        planner.intent_agent = object()

        first = planner._planner_intent_runtime()
        second = planner._planner_intent_runtime()

        self.assertIsNot(first, second)
        self.assertIs(first._host, planner)
        self.assertIs(second._host, planner)
        self.assertIs(
            first._services.run_agent_observed,
            activity_planner_agent._run_agent_observed,
        )
        self.assertIs(
            first._services.safe_parse_json,
            activity_planner_agent._safe_parse_json,
        )
        self.assertIs(
            first._services.append_unique,
            activity_planner_agent._append_unique,
        )
        self.assertIs(
            first._services.canonical_hard_trip_items,
            activity_planner_agent._canonical_hard_trip_items,
        )
        self.assertIs(
            first._services.message_has_positive_trigger,
            activity_planner_agent._message_has_positive_trigger,
        )

    def test_hard_requirements_copy_input_and_preserve_existing_order(self):
        runtime, _, _ = _runtime()
        original = {
            "preferred_activities": ["公园", "", None],
            "dining_preferences": ["清淡"],
            "hard_activity_keywords": ["公园"],
            "hard_food_keywords": ["素食"],
            "mood": "安静",
        }

        result = runtime.apply_message_hard_requirements(
            original,
            "想看电影再吃烧烤",
        )

        self.assertIsNot(result, original)
        self.assertEqual(
            result["preferred_activities"],
            ["公园", "电影院"],
        )
        self.assertEqual(
            result["dining_preferences"],
            ["清淡", "烧烤"],
        )
        self.assertEqual(
            result["hard_activity_keywords"],
            ["公园", "电影院"],
        )
        self.assertEqual(
            result["hard_food_keywords"],
            ["素食", "烧烤"],
        )
        self.assertEqual(original["preferred_activities"], ["公园", "", None])
        self.assertEqual(result["mood"], "安静")

    def test_hard_requirements_cover_activity_and_food_rules(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {},
            "看展后唱歌打台球，再吃日料喝咖啡和夜宵",
        )

        self.assertEqual(
            result["hard_activity_keywords"],
            ["展览馆", "KTV", "台球厅"],
        )
        self.assertEqual(
            result["preferred_activities"],
            ["展览", "KTV", "台球"],
        )
        self.assertEqual(
            result["hard_food_keywords"],
            ["日本料理", "日料", "咖啡馆", "夜宵"],
        )
        self.assertEqual(
            result["dining_preferences"],
            ["日料", "咖啡", "夜宵"],
        )

    def test_art_gallery_aliases_form_one_message_backed_requirement(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {
                "hard_activity_keywords": [
                    "博物馆",
                    "展览馆",
                    "美术馆",
                ]
            },
            "想去艺术馆看展",
        )

        self.assertEqual(result["hard_activity_keywords"], ["展览馆"])
        self.assertEqual(
            result["hard_trip_items"],
            [{"kind": "venue", "keyword": "展览馆"}],
        )

    def test_climbing_and_massage_aliases_form_two_ordered_requirements(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {
                "hard_activity_keywords": [
                    "爬山",
                    "按摩店",
                    "足疗按摩",
                ]
            },
            "先爬山，再去按摩店做足疗按摩",
        )

        self.assertEqual(
            result["hard_trip_items"],
            [
                {"kind": "venue", "keyword": "爬山"},
                {"kind": "venue", "keyword": "足疗按摩"},
            ],
        )
        self.assertEqual(
            result["hard_activity_keywords"],
            ["爬山", "足疗按摩"],
        )

    def test_explicit_museum_then_exhibition_keeps_two_ordered_stops(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {},
            "先去博物馆，再去展览馆",
        )

        self.assertEqual(
            result["hard_trip_items"],
            [
                {"kind": "venue", "keyword": "博物馆"},
                {"kind": "venue", "keyword": "展览馆"},
            ],
        )

    def test_hard_requirements_keep_message_trip_order(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {},
            "先吃火锅，然后打麻将，最后看电影",
        )

        self.assertEqual(
            [item["keyword"] for item in result["hard_trip_items"]],
            ["火锅", "棋牌室", "电影院"],
        )

    def test_probe_message_keeps_venue_and_structural_meal_order(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {},
            "安排一个公园散步，再找一家适合晚餐的餐厅。",
        )

        self.assertEqual(
            result["hard_trip_items"],
            [
                {"kind": "venue", "keyword": "公园"},
                {"kind": "restaurant", "keyword": ""},
            ],
        )
        self.assertIn("公园", result["hard_activity_keywords"])

    def test_probe_message_collapses_model_park_variants_into_ordered_stop(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {
                "hard_activity_keywords": [
                    "公园散步",
                    "城市公园",
                    "户外散步",
                ]
            },
            "安排一个公园散步，再找一家适合晚餐的餐厅。",
        )

        self.assertEqual(result["hard_activity_keywords"], ["公园"])
        self.assertEqual(
            result["hard_trip_items"],
            [
                {"kind": "venue", "keyword": "公园"},
                {"kind": "restaurant", "keyword": ""},
            ],
        )

    def test_structural_meal_words_do_not_refine_generic_meal_slot(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {"hard_food_keywords": ["晚餐", "餐厅"]},
            "安排一个公园散步，再找一家适合晚餐的餐厅。",
        )

        self.assertEqual(result["hard_food_keywords"], [])
        self.assertEqual(
            result["hard_trip_items"],
            [
                {"kind": "venue", "keyword": "公园"},
                {"kind": "restaurant", "keyword": ""},
            ],
        )

    def test_specific_food_still_refines_structural_meal_slot(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {"hard_food_keywords": ["晚餐", "烧烤"]},
            "去公园，晚餐吃烧烤。",
        )

        self.assertEqual(result["hard_food_keywords"], ["烧烤"])
        self.assertEqual(
            [item["keyword"] for item in result["hard_trip_items"]],
            ["公园", "烧烤"],
        )

    def test_distinct_ordered_activities_are_not_collapsed(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {"hard_activity_keywords": ["户外散步", "看电影"]},
            "先去公园散步，然后看电影。",
        )

        self.assertEqual(
            result["hard_activity_keywords"],
            ["公园", "电影院"],
        )
        self.assertEqual(
            [item["keyword"] for item in result["hard_trip_items"]],
            ["公园", "电影院"],
        )

    def test_negated_food_and_activity_do_not_become_hard_keywords(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {},
            "不去公园，不吃火锅，也不要安排晚餐",
        )

        self.assertEqual(result["hard_trip_items"], [])
        self.assertNotIn("公园", result["hard_activity_keywords"])
        self.assertNotIn("火锅", result["hard_food_keywords"])

    def test_photo_and_drink_do_not_infer_movie_or_mahjong(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {},
            "拍拍照，然后去小酒馆喝酒",
        )

        self.assertNotIn("电影院", result["hard_activity_keywords"])
        self.assertNotIn("棋牌室", result["hard_activity_keywords"])
        self.assertIn("拍照打卡", result["hard_activity_keywords"])
        self.assertIn("小酒馆", result["hard_food_keywords"])

    def test_rule_intent_recognizes_family_children_and_elderly(self):
        runtime, _, _ = _runtime()

        result = runtime.rule_based_intent(
            "带爸妈和孩子去公园，吃得清淡一点",
            "",
            {},
        )

        self.assertEqual(result["group_type"], "family")
        self.assertEqual(result["group_size"], 4)
        self.assertTrue(result["group_details"]["has_children"])
        self.assertTrue(result["group_details"]["has_elderly"])
        self.assertEqual(
            result["dining_preferences"],
            ["健康低卡", "清淡少油"],
        )
        self.assertEqual(
            result["preferred_activities"],
            ["公园", "亲子乐园"],
        )

    def test_rule_intent_recognizes_date_and_explicit_activities(self):
        runtime, _, _ = _runtime()

        result = runtime.rule_based_intent(
            "和女朋友晚上看电影拍照",
            "",
            {},
        )

        self.assertEqual(result["group_type"], "friends")
        self.assertEqual(result["group_size"], 2)
        self.assertEqual(
            result["preferred_activities"],
            ["电影院", "网红打卡", "夜景"],
        )

    def test_rule_intent_recognizes_solo_diet_and_nearby(self):
        runtime, _, _ = _runtime()

        result = runtime.rule_based_intent(
            "我一个人在附近散步，想吃素食低卡餐",
            "",
            {},
        )

        self.assertEqual(result["group_size"], 1)
        self.assertEqual(result["constraints"], ["别太远"])
        self.assertEqual(
            result["dining_preferences"],
            ["健康低卡", "清淡少油", "素食"],
        )
        self.assertEqual(result["preferred_activities"], ["公园"])

    def test_rule_intent_preserves_group_hints_and_explicit_count(self):
        runtime, _, _ = _runtime()
        group_info = {"has_children": False, "source": "form"}

        result = runtime.rule_based_intent(
            "我们6个人去看展",
            "family",
            group_info,
        )

        self.assertEqual(result["group_type"], "family")
        self.assertEqual(result["group_size"], 6)
        self.assertIs(result["group_details"], group_info)
        self.assertEqual(result["preferred_activities"], ["展览"])

    def test_default_intent_preserves_family_contract(self):
        runtime, _, _ = _runtime()

        result = runtime.default_intent("", {})

        self.assertEqual(result["group_type"], "family")
        self.assertEqual(result["group_size"], 3)
        self.assertEqual(
            result["preferred_activities"],
            ["公园", "亲子乐园"],
        )
        self.assertEqual(result["dining_preferences"], ["适合孩子"])
        self.assertEqual(result["group_details"]["children_ages"], [5])

    def test_default_intent_preserves_friends_hint_and_group_info(self):
        runtime, _, _ = _runtime()
        group_info = {"has_children": False, "source": "form"}

        result = runtime.default_intent("friends", group_info)

        self.assertEqual(result["group_type"], "friends")
        self.assertEqual(result["group_size"], 4)
        self.assertIs(result["group_details"], group_info)
        self.assertEqual(
            result["preferred_activities"],
            ["展览", "citywalk"],
        )
        self.assertEqual(result["dining_preferences"], [])

    def test_fast_llm_uses_observed_metadata_and_preserves_prompt(self):
        parsed = {
            "group_type": "friends",
            "group_size": 2,
            "preferred_activities": ["电影院"],
            "dining_preferences": ["烧烤"],
            "hard_activity_keywords": ["电影院"],
            "hard_food_keywords": ["烧烤"],
        }
        runtime, host, services = _runtime(parsed=parsed)

        result = runtime.fast_intent_with_llm(
            "和女朋友看电影吃烧烤",
            "friends",
            {"source": "form"},
        )

        self.assertEqual(result["fast_intent_source"], "llm")
        services.run_agent_observed.assert_called_once()
        args, kwargs = services.run_agent_observed.call_args
        self.assertIs(args[0], host.intent_agent)
        for text in (
            "和女朋友看电影吃烧烤",
            "表单群体类型：friends",
            '"source": "form"',
            "硬需求只能来自用户本次原话",
        ):
            self.assertIn(text, args[1])
        self.assertEqual(
            kwargs,
            {
                "component": "planner.llm.fast_intent",
                "purpose": "fast_intent_parse",
            },
        )
        services.safe_parse_json.assert_called_once_with("model-response")

    def test_fast_llm_keeps_rule_fallback_for_empty_preference_lists(self):
        runtime, _, _ = _runtime(
            parsed={
                "preferred_activities": [],
                "dining_preferences": [],
                "hard_activity_keywords": ["影城"],
                "hard_food_keywords": ["烤肉"],
            }
        )

        result = runtime.fast_intent_with_llm(
            "和女朋友看电影",
            "",
            {},
        )

        self.assertEqual(result["preferred_activities"], ["电影院"])
        self.assertEqual(result["dining_preferences"], [])
        self.assertEqual(result["hard_activity_keywords"], ["影城"])
        self.assertEqual(result["hard_food_keywords"], ["烤肉"])
        self.assertEqual(result["fast_intent_source"], "llm")

    def test_fast_llm_deduplicates_model_hard_requirements(self):
        runtime, _, _ = _runtime(
            parsed={
                "hard_activity_keywords": [
                    "电影院",
                    "电影院",
                    "影城",
                ],
                "hard_food_keywords": ["烧烤", "烧烤"],
            }
        )

        result = runtime.fast_intent_with_llm(
            "看电影吃烧烤",
            "",
            {},
        )

        self.assertEqual(
            result["hard_activity_keywords"],
            ["电影院", "影城"],
        )
        self.assertEqual(result["hard_food_keywords"], ["烧烤"])

    def test_fast_llm_non_dict_result_returns_rule_fallback(self):
        runtime, _, _ = _runtime(parsed=["unexpected"])

        result = runtime.fast_intent_with_llm(
            "一个人在附近散步",
            "",
            {},
        )

        self.assertEqual(result["group_size"], 1)
        self.assertEqual(result["preferred_activities"], ["公园"])
        self.assertNotIn("fast_intent_source", result)

    def test_fast_llm_failure_marks_rules_source_and_logs_warning(self):
        runtime, _, _ = _runtime(
            run_side_effect=RuntimeError("offline"),
        )
        output = io.StringIO()

        with redirect_stdout(output):
            result = runtime.fast_intent_with_llm(
                "一个人在附近散步",
                "",
                {},
            )

        self.assertEqual(result["fast_intent_source"], "rules")
        self.assertEqual(result["group_size"], 1)
        self.assertIn("回退规则意图: offline", output.getvalue())

    def test_main_private_wrappers_delegate_to_intent_runtime(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        runtime = Mock()
        runtime.apply_message_hard_requirements.return_value = {
            "hard": True
        }
        runtime.rule_based_intent.return_value = {"rule": True}
        runtime.fast_intent_with_llm.return_value = {"llm": True}
        runtime.default_intent.return_value = {"default": True}

        with patch.object(
            MultiAgentActivityPlanner,
            "_planner_intent_runtime",
            return_value=runtime,
        ):
            self.assertEqual(
                planner._apply_message_hard_requirements(
                    {"existing": True},
                    "message",
                ),
                {"hard": True},
            )
            self.assertEqual(
                planner._rule_based_intent("message", "friends", {}),
                {"rule": True},
            )
            self.assertEqual(
                planner._fast_intent_with_llm(
                    "message",
                    "friends",
                    {},
                ),
                {"llm": True},
            )
            self.assertEqual(
                planner._default_intent("friends", {}),
                {"default": True},
            )

        runtime.apply_message_hard_requirements.assert_called_once_with(
            {"existing": True},
            "message",
        )
        runtime.rule_based_intent.assert_called_once_with(
            "message",
            "friends",
            {},
        )
        runtime.fast_intent_with_llm.assert_called_once_with(
            "message",
            "friends",
            {},
        )
        runtime.default_intent.assert_called_once_with("friends", {})


    def test_bare_walking_is_experience_not_poi_hard_keyword(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {
                "hard_activity_keywords": ["散步"],
                "hard_experience_requirements": ["慢走"],
            },
            "想在附近慢走散步，放松一下",
        )

        self.assertEqual(result["hard_activity_keywords"], [])
        self.assertEqual(
            result["hard_experience_requirements"],
            ["散步"],
        )
        self.assertEqual(result["hard_trip_items"], [])

    def test_negated_walking_is_not_promoted_to_experience(self):
        runtime, _, _ = _runtime()

        result = runtime.apply_message_hard_requirements(
            {
                "hard_activity_keywords": ["散步"],
                "hard_experience_requirements": ["散步"],
            },
            "今天不要散步，直接吃饭",
        )

        self.assertEqual(result["hard_activity_keywords"], [])
        self.assertEqual(
            result["hard_experience_requirements"],
            [],
        )


if __name__ == "__main__":
    unittest.main()
