import unittest
from copy import deepcopy

from app.agents.planner_quality import trim_extra_nodes_after_hard_trip, validate_plan_rules
from app.models.planning_requirements import apply_requirements_to_intent
from app.agents.context_builder import PlanningContextBuilder
from app.domain.planning_session import PlanningSession


class ConfirmedPlanContractTests(unittest.TestCase):
    def setUp(self):
        self.intent = {"hard_trip_items": [
            {"kind": "venue", "keyword": "展览馆"},
            {"kind": "venue", "keyword": "博物馆"}],
            "hard_food_keywords": ["西餐"]}
        self.plan = {"timeline": [
            {"activity_type": "play", "venue_name": "展览馆", "poi_type": "展览馆"},
            {"activity_type": "play", "venue_name": "博物馆", "poi_type": "博物馆"},
            {"activity_type": "transport", "start_time": "15:30", "end_time": "16:00"},
            {"activity_type": "eat", "venue_name": "西餐厅", "poi_type": "西餐厅",
             "start_time": "16:00", "end_time": "17:00"}],
            "end_time": "17:00", "budget": {"total": 400},
            "executable_actions": [{"action_type": "book_restaurant", "description": "预约西餐厅",
                "params": {"restaurant_name": "西餐厅", "time": "16:00"}}]}

    def test_ordered_activities_do_not_delete_later_meal_or_route_or_booking(self):
        original = deepcopy(self.plan)
        trim_extra_nodes_after_hard_trip(self.plan, self.intent)
        self.assertEqual(self.plan, original)

    def test_ordered_list_does_not_hide_independent_food_requirement(self):
        self.plan["timeline"] = self.plan["timeline"][:2]
        report = validate_plan_rules(self.plan, {}, self.intent)
        self.assertTrue(any(i["category"] == "hard_requirement" and "西餐" in i["message"]
                            for i in report["issues"]))
        self.assertTrue(any(i["category"] == "execution_consistency" for i in report["issues"]))

    def test_preference_reaches_planner_without_becoming_hard_constraint(self):
        request = {"requirements": {"cuisine": {"kind": "food", "values": ["西餐"],
            "strength": "preferred", "source_text": "饮食想吃西式的"}}}
        result = apply_requirements_to_intent({}, request)
        self.assertEqual(result["dining_preferences"], ["西餐"])
        self.assertEqual(result["hard_food_keywords"], [])
        self.assertEqual(result["effective_requirements"]["cuisine"]["strength"], "preferred")

    def test_examples_remain_in_assistant_history_not_initial_planner_facts(self):
        session = PlanningSession(session_id="session-test", user_id="test", status="draft",
            original_request={"message": "二人约会"},
            confirmed_constraints={"requirements": {"food": {"kind": "food", "values": ["西餐"]}}},
            conversation_summary="讨论了看电影的例子",
            recent_messages=[{"role": "user", "content": "活动偏好（如看展、手作、看电影等）"}])
        builder = PlanningContextBuilder()
        self.assertTrue(builder.for_assistant(session).payload["conversation"]["recent_messages"])
        payload = builder.for_initial_planner(session).payload
        self.assertEqual(payload["conversation"], {"summary": "", "recent_messages": []})
        self.assertEqual(payload["requirement_snapshot"]["request"]["requirements"]["food"]["values"], ["西餐"])
