import unittest
from copy import deepcopy
from unittest.mock import patch

from fastapi import HTTPException
from app.domain.action_consistency import booking_consistency_issues, capture_booking_links, synchronize_grounded_bookings


def meal_plan():
    return {"plan_id": "meal-plan", "timeline": [
        {"item_id": "meal", "activity_type": "eat", "venue_name": "西餐厅",
         "start_time": "16:00", "end_time": "17:00"}],
        "executable_actions": [{"action_id": "reserve", "item_id": "meal",
            "action_type": "book_restaurant", "description": "预约西餐厅",
            "params": {"restaurant_name": "西餐厅", "time": "16:00"}}]}


class BookingConsistencyTests(unittest.TestCase):
    def test_valid_legacy_and_linked_booking_are_read_only(self):
        for linked in (True, False):
            plan = meal_plan()
            if not linked:
                plan["executable_actions"][0].pop("item_id")
            before = deepcopy(plan)
            self.assertEqual(booking_consistency_issues(plan), [])
            self.assertEqual(plan, before)

    def test_deleted_stop_leaves_blocking_orphan_not_silent_booking(self):
        plan = meal_plan()
        plan["timeline"] = []
        self.assertIn("未对应唯一", booking_consistency_issues(plan)[0]["message"])

    def test_wrong_id_never_falls_back_to_name(self):
        plan = meal_plan()
        plan["executable_actions"][0]["item_id"] = "deleted"
        self.assertTrue(booking_consistency_issues(plan))

    def test_restaurant_ticket_wrong_name_and_wrong_time_are_rejected(self):
        for action_patch in (
            {"action_type": "book_activity", "params": {"venue_name": "西餐厅", "time": "16:00"}},
            {"params": {"restaurant_name": "寿司店", "time": "16:00"}},
            {"params": {"restaurant_name": "西餐厅", "time": "17:00"}},
            {"params": {"restaurant_name": "西餐厅"}},
        ):
            with self.subTest(patch=action_patch):
                plan = meal_plan()
                plan["executable_actions"][0].update(action_patch)
                self.assertTrue(booking_consistency_issues(plan))

    def test_grounding_syncs_only_verified_links_without_retiming(self):
        plan = meal_plan()
        links = capture_booking_links(plan)
        plan["timeline"][0]["venue_name"] = "真实西餐厅"
        synchronize_grounded_bookings(plan, links)
        self.assertEqual(plan["executable_actions"][0]["params"]["restaurant_name"], "真实西餐厅")
        self.assertEqual(booking_consistency_issues(plan), [])
        plan["timeline"][0]["start_time"] = "16:30"
        synchronize_grounded_bookings(plan, links)
        self.assertEqual(plan["executable_actions"][0]["params"]["time"], "16:00")
        self.assertTrue(booking_consistency_issues(plan))

    def test_invalid_booking_is_not_automatically_linked_or_fixed(self):
        plan = meal_plan()
        plan["executable_actions"][0]["params"]["restaurant_name"] = "无关餐厅"
        before = deepcopy(plan["executable_actions"])
        links = capture_booking_links(plan)
        synchronize_grounded_bookings(plan, links)
        self.assertEqual(links, [])
        self.assertEqual(plan["executable_actions"], before)

    def test_only_selected_bookings_are_checked(self):
        plan = meal_plan()
        plan["timeline"] = []
        self.assertEqual(booking_consistency_issues(plan, []), [])


class BookingExecutionGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_orphan_is_blocked_before_execution_provider(self):
        from app.api.routes import activity
        from app.models.schemas import ExecutionRequest
        plan = meal_plan()
        plan["timeline"] = []
        with patch.object(activity, "get_activity_planner") as get_planner:
            with self.assertRaises(HTTPException) as caught:
                await activity.execute_actions(ExecutionRequest(plan_id="meal-plan", plan=plan))
            self.assertEqual(caught.exception.status_code, 409)
            get_planner.assert_not_called()
