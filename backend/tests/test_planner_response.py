import ast
import inspect
import unittest
from dataclasses import FrozenInstanceError
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.agents import planner_response
from app.agents.activity_planner_agent import MultiAgentActivityPlanner
from app.agents.run_control import (
    RUN_DEADLINE_EXCEEDED_ERROR_CODE,
    RunDeadlineExceededError,
)
from app.agents.planner_response import (
    PlannerResponseRuntime,
    PlannerResponseServices,
)
from app.services.plan_outcome import is_degraded_plan


FIXED_NOW = datetime(2026, 7, 30, 12, 34, 56)


def _offset_location(location, lng_delta=0.0, lat_delta=0.0):
    return {
        "source": location,
        "lng_delta": lng_delta,
        "lat_delta": lat_delta,
    }


def _runtime(parsed=None):
    safe_parse_json = Mock(return_value=parsed)
    offset_location = Mock(side_effect=_offset_location)
    now = Mock(return_value=FIXED_NOW)
    new_uuid_hex = Mock(return_value="abcdef123456")
    services = PlannerResponseServices(
        safe_parse_json=safe_parse_json,
        offset_location=offset_location,
        now=now,
        new_uuid_hex=new_uuid_hex,
    )
    return (
        PlannerResponseRuntime(services=services),
        services,
    )


class PlannerResponseTests(unittest.TestCase):
    def test_module_does_not_import_main_planner(self):
        tree = ast.parse(inspect.getsource(planner_response))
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
        runtime, services = _runtime({})

        self.assertIs(runtime._services, services)
        for attribute in (
            "response",
            "request",
            "plan",
            "parsed_intent",
            "run_state",
        ):
            self.assertFalse(hasattr(runtime, attribute))
        with self.assertRaises(FrozenInstanceError):
            services.now = Mock()
        self.assertFalse(hasattr(services, "__dict__"))

    def test_main_factory_is_fresh_and_captures_current_helpers(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        first_parser = Mock()
        first_offset = Mock()
        second_parser = Mock()
        second_offset = Mock()

        with (
            patch(
                "app.agents.activity_planner_agent._safe_parse_json",
                first_parser,
            ),
            patch(
                "app.agents.activity_planner_agent._offset_location",
                first_offset,
            ),
        ):
            first = planner._planner_response_runtime()
        with (
            patch(
                "app.agents.activity_planner_agent._safe_parse_json",
                second_parser,
            ),
            patch(
                "app.agents.activity_planner_agent._offset_location",
                second_offset,
            ),
        ):
            second = planner._planner_response_runtime()

        self.assertIsNot(first, second)
        self.assertIs(
            first._services.safe_parse_json,
            first_parser,
        )
        self.assertIs(
            first._services.offset_location,
            first_offset,
        )
        self.assertIs(
            second._services.safe_parse_json,
            second_parser,
        )
        self.assertIs(
            second._services.offset_location,
            second_offset,
        )
        self.assertIsInstance(first._services.now(), datetime)
        self.assertEqual(len(first._services.new_uuid_hex()), 32)

    def test_valid_response_fills_existing_defaults(self):
        parsed = {}
        runtime, services = _runtime(parsed)

        result = runtime.parse_plan_response(
            '{"timeline":[]}',
            {"city": "上海", "start_time": "15:00"},
            {"group_type": "friends"},
        )

        services.safe_parse_json.assert_called_once_with(
            '{"timeline":[]}'
        )
        self.assertIs(result, parsed)
        self.assertEqual(
            result["plan_id"],
            "plan_20260730123456_abcdef",
        )
        self.assertEqual(result["city"], "上海")
        self.assertEqual(result["date"], "2026-07-30")
        self.assertEqual(result["group_type"], "friends")
        self.assertEqual(result["start_time"], "15:00")
        self.assertEqual(result["end_time"], "20:00")
        self.assertEqual(result["timeline"], [])
        self.assertEqual(
            result["budget"],
            {
                "activities": 0,
                "dining": 0,
                "transportation": 0,
                "extras": 0,
                "total": 0,
            },
        )
        self.assertEqual(result["executable_actions"], [])
        self.assertNotIn("is_fallback", result)

    def test_valid_response_preserves_fields_and_eager_default_calls(self):
        parsed = {
            "plan_id": "existing-plan",
            "city": "已有城市",
            "date": "2026-08-01",
            "group_type": "solo",
            "timeline": [{"order": 1}],
            "budget": {"total": 99},
        }
        runtime, services = _runtime(parsed)

        result = runtime.parse_plan_response(
            "{}",
            {"city": "请求城市", "date": "2026-08-02"},
            {"group_type": "family"},
        )

        self.assertIs(result, parsed)
        self.assertEqual(result["plan_id"], "existing-plan")
        self.assertEqual(result["city"], "已有城市")
        self.assertEqual(result["date"], "2026-08-01")
        self.assertEqual(result["group_type"], "solo")
        self.assertEqual(result["timeline"], [{"order": 1}])
        self.assertEqual(result["budget"], {"total": 99})
        self.assertEqual(services.now.call_count, 2)
        services.new_uuid_hex.assert_called_once_with()

    def test_invalid_response_uses_json_parse_failure_reason(self):
        runtime, services = _runtime(None)
        request = {
            "city": "深圳",
            "date": "2026-08-03",
            "start_time": "14:00",
        }

        result = runtime.parse_plan_response(
            "not-json",
            request,
            {"group_type": "friends"},
        )

        services.safe_parse_json.assert_called_once_with("not-json")
        self.assertTrue(result["is_fallback"])
        self.assertEqual(
            result["fallback_reason"],
            "planner_json_parse_failed",
        )
        self.assertNotIn("fallback_reason", request)
        self.assertTrue(is_degraded_plan(result))

    def test_fallback_plan_preserves_request_timeline_and_budget(self):
        runtime, _ = _runtime()

        result = runtime.create_fallback_plan(
            {
                "city": "广州",
                "district": "天河区",
                "date": "2026-08-04",
                "group_type": "friends",
                "start_time": "19:00",
                "duration_hours": 8,
                "fallback_reason": "planner_exception",
            }
        )

        self.assertEqual(
            result["plan_id"],
            "plan_20260730123456_abcdef",
        )
        self.assertEqual(result["fallback_reason"], "planner_exception")
        self.assertEqual(result["city"], "广州")
        self.assertEqual(result["district"], "天河区")
        self.assertEqual(result["date"], "2026-08-04")
        self.assertEqual(result["group_type"], "friends")
        self.assertEqual(result["start_time"], "19:00")
        self.assertEqual(result["end_time"], "23:00")
        self.assertEqual(len(result["timeline"]), 5)
        self.assertEqual(
            [item["activity_type"] for item in result["timeline"]],
            ["transport", "play", "transport", "eat", "extra"],
        )
        self.assertEqual(result["budget"]["total"], 250)
        action = result["executable_actions"][0]
        self.assertEqual(action["action_id"], "act_fallback_001")
        self.assertEqual(action["params"]["time"], "21:15")

    def test_fallback_plan_preserves_all_location_offsets(self):
        home = {"longitude": 113.3, "latitude": 23.1}
        runtime, services = _runtime()

        result = runtime.create_fallback_plan(
            {
                "home_location": home,
                "start_time": "14:00",
            }
        )

        self.assertEqual(
            services.offset_location.call_args_list,
            [
                unittest.mock.call(home),
                unittest.mock.call(home, 0.003, 0.003),
                unittest.mock.call(home, 0.004, 0.004),
                unittest.mock.call(home, 0.004, 0.004),
                unittest.mock.call(home, 0.005, 0.005),
            ],
        )
        self.assertEqual(
            result["timeline"][1]["venue_location"],
            {
                "source": home,
                "lng_delta": 0.003,
                "lat_delta": 0.003,
            },
        )

    def test_fallback_defaults_remain_explicitly_degraded(self):
        runtime, services = _runtime()

        result = runtime.create_fallback_plan({})

        self.assertTrue(is_degraded_plan(result))
        self.assertEqual(
            result["fallback_reason"],
            "planner_failed_or_json_parse_failed",
        )
        self.assertEqual(result["city"], "当前位置")
        self.assertEqual(result["date"], "2026-07-30")
        self.assertEqual(result["start_time"], "14:00")
        self.assertEqual(result["end_time"], "18:00")
        self.assertEqual(services.now.call_count, 2)
        services.new_uuid_hex.assert_called_once_with()

    def test_main_compatibility_wrappers_delegate_to_fresh_runtime(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        runtime = Mock()
        runtime.parse_plan_response.return_value = {
            "plan_id": "parsed"
        }
        runtime.create_fallback_plan.return_value = {
            "plan_id": "fallback"
        }

        with patch.object(
            planner,
            "_planner_response_runtime",
            return_value=runtime,
        ):
            parsed = planner._parse_plan_response(
                "{}",
                {"city": "北京"},
                {"group_type": "family"},
            )
            fallback = planner._create_fallback_plan(
                {"city": "北京"}
            )

        self.assertEqual(parsed, {"plan_id": "parsed"})
        self.assertEqual(fallback, {"plan_id": "fallback"})
        runtime.parse_plan_response.assert_called_once_with(
            "{}",
            {"city": "北京"},
            {"group_type": "family"},
        )
        runtime.create_fallback_plan.assert_called_once_with(
            {"city": "北京"}
        )

    def test_main_planner_stops_after_generation_parse_fallback(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        fallback = {
            "is_fallback": True,
            "fallback_reason": "planner_json_parse_failed",
        }
        planner._prepare_planning_input = Mock(
            return_value=SimpleNamespace(execution_mode="agent")
        )
        planner._run_intent_node = Mock(return_value=object())
        planner._run_context_node = Mock(return_value=object())
        planner._run_plan_generation_node = Mock(
            return_value=SimpleNamespace(plan=fallback)
        )
        planner._run_grounding_node = Mock()
        planner._run_validation_node = Mock()
        progress = []

        result = planner.plan_activity(
            {"city": "北京"},
            progress_callback=progress.append,
        )

        self.assertIs(result, fallback)
        planner._run_grounding_node.assert_not_called()
        planner._run_validation_node.assert_not_called()
        self.assertEqual(
            progress[-1]["message"],
            "[WARN] 方案数据解析失败，已进入降级状态",
        )

    def test_main_planner_turns_control_interrupt_into_stable_fallback_reason(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        planner._prepare_planning_input = Mock(
            side_effect=RunDeadlineExceededError(
                error_code=RUN_DEADLINE_EXCEEDED_ERROR_CODE,
                reason="total_deadline_exceeded",
                node="context_collection",
            )
        )
        planner._create_fallback_plan = Mock(
            return_value={
                "is_fallback": True,
                "fallback_reason": "total_deadline_exceeded",
            }
        )

        result = planner.plan_activity({"city": "北京"})

        self.assertEqual(
            result["fallback_reason"],
            "total_deadline_exceeded",
        )
        planner._create_fallback_plan.assert_called_once_with(
            {
                "city": "北京",
                "fallback_reason": "total_deadline_exceeded",
            }
        )


if __name__ == "__main__":
    unittest.main()
