import ast
import inspect
import unittest
from dataclasses import FrozenInstanceError
from datetime import datetime
from unittest.mock import Mock, patch

from app.agents import planner_execution
from app.agents.activity_planner_agent import MultiAgentActivityPlanner
from app.agents.planner_execution import (
    PlannerExecutionRuntime,
    PlannerExecutionServices,
    build_fallback_action,
    pick_activity_fallback_name,
    pick_fallback_restaurant_name,
    pick_free_activity_name,
)


class FakeMockService:
    def __init__(self, responses=None, errors=None):
        self.responses = responses or {}
        self.errors = errors or {}
        self.calls = []

    def _call(self, operation, kwargs):
        self.calls.append((operation, kwargs))
        if operation in self.errors:
            raise self.errors[operation]
        return dict(
            self.responses.get(
                operation,
                {"success": True, "message": f"{operation} ok"},
            )
        )

    def book_restaurant(self, **kwargs):
        return self._call("book_restaurant", kwargs)

    def book_activity_tickets(self, **kwargs):
        return self._call("book_activity_tickets", kwargs)

    def order_delivery(self, **kwargs):
        return self._call("order_delivery", kwargs)

    def check_queue_status(self, **kwargs):
        return self._call("check_queue_status", kwargs)


def _runtime(service=None, moments=None):
    fake_service = service or FakeMockService()
    timestamps = iter(
        moments
        or [
            datetime(2026, 7, 30, 10, 0, 0),
            datetime(2026, 7, 30, 10, 0, 1),
        ]
    )
    services = PlannerExecutionServices(
        get_mock_service=Mock(return_value=fake_service),
        now=lambda: next(timestamps),
    )
    return (
        PlannerExecutionRuntime(services=services),
        services,
        fake_service,
    )


def _action(action_id, action_type, **params):
    return {
        "action_id": action_id,
        "action_type": action_type,
        "description": f"执行{action_id}",
        "params": params,
        "is_optional": False,
        "estimated_cost": 88,
    }


class PlannerExecutionTests(unittest.TestCase):
    def test_module_does_not_import_main_planner(self):
        tree = ast.parse(inspect.getsource(planner_execution))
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
        runtime, services, _ = _runtime()

        self.assertIs(runtime._services, services)
        for attribute in (
            "request",
            "plan",
            "action_ids",
            "results",
            "run_state",
        ):
            self.assertFalse(hasattr(runtime, attribute))
        with self.assertRaises(FrozenInstanceError):
            services.now = Mock()
        self.assertFalse(hasattr(services, "__dict__"))

    def test_main_factory_is_fresh_and_captures_current_dependencies(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        first_factory = Mock()
        second_factory = Mock()

        with patch(
            "app.services.mock_service.get_mock_service",
            first_factory,
        ):
            first = planner._planner_execution_runtime()
        with patch(
            "app.services.mock_service.get_mock_service",
            second_factory,
        ):
            second = planner._planner_execution_runtime()

        self.assertIsNot(first, second)
        self.assertIs(
            first._services.get_mock_service,
            first_factory,
        )
        self.assertIs(
            second._services.get_mock_service,
            second_factory,
        )
        self.assertIsInstance(first._services.now(), datetime)

    def test_action_ids_preserve_plan_order_and_none_or_empty_semantics(self):
        moments = [datetime(2026, 7, 30, 10, 0, index) for index in range(8)]
        runtime, _, service = _runtime(moments=moments)
        plan = {
            "plan_id": "plan-filter",
            "city": "北京",
            "executable_actions": [
                _action("first", "check_queue", restaurant_name="甲"),
                _action("second", "check_queue", restaurant_name="乙"),
            ],
        }

        selected = runtime.execute_actions(plan, ["second", "first"])
        empty = runtime.execute_actions(plan, [])
        all_actions = runtime.execute_actions(plan)

        self.assertEqual(
            [result["action_id"] for result in selected["results"]],
            ["first", "second"],
        )
        self.assertEqual(empty["results"], [])
        self.assertTrue(empty["all_success"])
        self.assertEqual(len(all_actions["results"]), 2)
        self.assertEqual(len(service.calls), 4)

    def test_restaurant_dispatch_and_success_result_contract(self):
        service = FakeMockService(
            responses={
                "book_restaurant": {
                    "success": True,
                    "message": "预约成功",
                    "order_id": "RST-1",
                }
            }
        )
        runtime, services, _ = _runtime(service=service)
        plan = {
            "plan_id": "plan-rest",
            "city": "上海",
            "executable_actions": [
                _action(
                    "rest",
                    "book_restaurant",
                    restaurant_name="测试餐厅",
                    party_size=4,
                    time="18:30",
                    contact_name="王",
                    contact_phone="13800000000",
                )
            ],
        }

        result = runtime.execute_actions(plan, ["rest"])

        services.get_mock_service.assert_called_once_with()
        self.assertEqual(
            service.calls,
            [
                (
                    "book_restaurant",
                    {
                        "restaurant_name": "测试餐厅",
                        "city": "上海",
                        "party_size": 4,
                        "time": "18:30",
                        "contact_name": "王",
                        "contact_phone": "13800000000",
                    },
                )
            ],
        )
        item = result["results"][0]
        self.assertTrue(result["all_success"])
        self.assertEqual(item["status"], "success")
        self.assertEqual(item["status_text"], "已完成")
        self.assertEqual(item["started_at"], "2026-07-30T10:00:00")
        self.assertEqual(item["completed_at"], "2026-07-30T10:00:01")
        self.assertEqual(
            [step["status"] for step in item["timeline"]],
            ["pending", "processing", "success"],
        )
        self.assertFalse(item["retryable"])
        self.assertIsNone(item["fallback_action"])
        self.assertEqual(result["summary"], "[OK] 执行rest")

    def test_activity_dispatch_preserves_existing_parameter_set(self):
        runtime, _, service = _runtime()
        plan = {
            "city": "成都",
            "executable_actions": [
                _action(
                    "movie",
                    "book_activity",
                    venue_name="测试影城",
                    ticket_count=2,
                    time="20:00",
                    ticket_type="vip",
                )
            ],
        }

        runtime.execute_actions(plan)

        self.assertEqual(
            service.calls,
            [
                (
                    "book_activity_tickets",
                    {
                        "venue_name": "测试影城",
                        "city": "成都",
                        "ticket_count": 2,
                        "time": "20:00",
                    },
                )
            ],
        )

    def test_delivery_dispatch_preserves_existing_parameter_set(self):
        runtime, _, service = _runtime()
        plan = {
            "executable_actions": [
                _action(
                    "cake",
                    "order_delivery",
                    item_type="cake",
                    item_name="生日蛋糕",
                    delivery_address="测试路1号",
                    delivery_time="17:30",
                    special_notes="不要蜡烛",
                )
            ],
        }

        runtime.execute_actions(plan)

        self.assertEqual(
            service.calls,
            [
                (
                    "order_delivery",
                    {
                        "item_type": "cake",
                        "item_name": "生日蛋糕",
                        "delivery_address": "测试路1号",
                        "delivery_time": "17:30",
                    },
                )
            ],
        )

    def test_queue_dispatch_and_unknown_action_failure(self):
        moments = [datetime(2026, 7, 30, 10, 0, index) for index in range(4)]
        runtime, _, service = _runtime(moments=moments)
        plan = {
            "city": "广州",
            "executable_actions": [
                _action("queue", "check_queue", restaurant_name="排队餐厅"),
                _action("unknown", "unsupported"),
            ],
        }

        result = runtime.execute_actions(plan)

        self.assertEqual(
            service.calls,
            [
                (
                    "check_queue_status",
                    {
                        "restaurant_name": "排队餐厅",
                        "city": "广州",
                    },
                )
            ],
        )
        unknown = result["results"][1]
        self.assertFalse(result["all_success"])
        self.assertFalse(unknown["success"])
        self.assertEqual(unknown["status_text"], "执行失败")
        self.assertIn("未知动作类型", unknown["message"])
        self.assertEqual(
            unknown["fallback_action"]["action_id"],
            "unknown_retry",
        )

    def test_business_failure_builds_restaurant_fallback(self):
        service = FakeMockService(
            responses={
                "book_restaurant": {
                    "success": False,
                    "message": "当前无位",
                }
            }
        )
        runtime, _, _ = _runtime(service=service)
        plan = {
            "city": "深圳",
            "scenario": "带孩子",
            "executable_actions": [
                _action(
                    "rest",
                    "book_restaurant",
                    restaurant_name="原餐厅",
                    party_size=3,
                    time="18:00",
                )
            ],
        }

        result = runtime.execute_actions(plan)

        item = result["results"][0]
        self.assertFalse(result["all_success"])
        self.assertEqual(item["status"], "failed")
        self.assertTrue(item["retryable"])
        self.assertEqual(
            item["fallback_action"]["action_id"],
            "rest_fallback",
        )
        self.assertEqual(
            item["fallback_action"]["params"]["restaurant_name"],
            "附近亲子友好餐厅",
        )
        self.assertIn("当前无位", item["fallback_reason"])
        self.assertEqual(result["summary"], "[ERR] 执行rest")

    def test_service_exception_becomes_retryable_failure(self):
        service = FakeMockService(
            errors={"order_delivery": RuntimeError("配送服务异常")}
        )
        runtime, _, _ = _runtime(service=service)
        plan = {
            "plan_id": "plan-error",
            "executable_actions": [
                _action(
                    "delivery",
                    "order_delivery",
                    item_name="鲜花",
                )
            ],
        }

        result = runtime.execute_actions(plan)

        item = result["results"][0]
        self.assertFalse(result["all_success"])
        self.assertEqual(item["status_text"], "执行异常")
        self.assertEqual(item["message"], "执行异常: 配送服务异常")
        self.assertTrue(item["retryable"])
        self.assertEqual(
            item["fallback_action"]["action_id"],
            "delivery_retry",
        )
        self.assertEqual(
            [step["text"] for step in item["timeline"]],
            ["待确认", "执行中", "执行异常"],
        )

    def test_fallback_contracts_preserve_shapes_and_retry_description(self):
        restaurant = build_fallback_action(
            _action(
                "rest",
                "book_restaurant",
                restaurant_name="原餐厅",
            ),
            {"group": "一个人安静吃饭"},
            {"message": ""},
        )
        activity = build_fallback_action(
            _action(
                "movie",
                "book_activity",
                venue_name="原影城",
                ticket_count=2,
            ),
            {"timeline": []},
            {"message": "无票"},
        )
        delivery = build_fallback_action(
            {
                **_action("delivery", "order_delivery"),
                "description": "重试重试配送蛋糕",
            },
            {},
            {"message": "失败"},
        )
        generic = build_fallback_action(
            _action("queue", "check_queue"),
            {},
            {"message": "失败"},
        )

        self.assertEqual(
            restaurant["action"]["params"]["restaurant_name"],
            "安静一人食餐厅",
        )
        self.assertEqual(activity["action"]["estimated_cost"], 0)
        self.assertEqual(
            activity["action"]["params"]["ticket_mode"],
            "free_or_no_reservation",
        )
        self.assertEqual(
            delivery["action"]["description"],
            "重试配送蛋糕",
        )
        self.assertEqual(
            generic["action"]["description"],
            "重试执行queue",
        )

    def test_picker_rules_and_main_compatibility_wrappers(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        family_plan = {"scenario": "亲子"}
        rainy_plan = {"weather": "下雨", "timeline": []}
        movie_plan = {"timeline": [{"title": "电影约会"}]}

        self.assertEqual(
            pick_fallback_restaurant_name(family_plan, "原餐厅"),
            "附近亲子友好餐厅",
        )
        self.assertEqual(
            pick_activity_fallback_name(movie_plan, "原影城"),
            "附近另一家影城",
        )
        self.assertEqual(
            pick_free_activity_name(rainy_plan, "原活动"),
            "附近室内商场/书店咖啡馆",
        )
        self.assertEqual(
            planner._pick_fallback_restaurant_name(
                family_plan,
                "原餐厅",
            ),
            pick_fallback_restaurant_name(family_plan, "原餐厅"),
        )
        runtime = Mock()
        runtime.execute_actions.return_value = {"plan_id": "delegated"}
        with patch.object(
            planner,
            "_planner_execution_runtime",
            return_value=runtime,
        ):
            result = planner.execute_actions({"plan_id": "delegated"}, [])
        self.assertEqual(result, {"plan_id": "delegated"})
        runtime.execute_actions.assert_called_once_with(
            {"plan_id": "delegated"},
            [],
        )


if __name__ == "__main__":
    unittest.main()
