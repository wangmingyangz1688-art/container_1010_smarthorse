import unittest

from app.agents.context_builder import PlanningContextBuilder
from app.domain.planning_session import ChangeRequest, PlanVersion, PlanningSession


class PlanningContextBuilderTests(unittest.TestCase):
    def setUp(self):
        self.session = PlanningSession(
            session_id="session-one",
            user_id="user-one",
            status="reviewing",
            original_request={"message": "去看展再吃饭"},
            confirmed_constraints={"city": "南京"},
            locked_item_ids=["item-eat"],
            conversation_summary="用户想安静一些",
            recent_messages=[{"role": "user", "content": "换掉展馆"}],
        )
        self.version = PlanVersion(
            version_id="version-one",
            session_id="session-one",
            version_number=1,
            plan_id="plan-one",
            plan={
                "plan_id": "plan-one",
                "timeline": [
                    {"item_id": "item-play", "order": 1, "activity_type": "play", "venue_name": "甲展馆"},
                    {"item_id": "item-eat", "order": 2, "activity_type": "eat", "venue_name": "乙餐厅"},
                ],
            },
        )
        self.change = ChangeRequest(
            change_id="change-one",
            session_id="session-one",
            operation="replace_item",
            status="confirmed",
            base_plan_version_id="version-one",
            target_item_id="item-play",
            feedback_text="展馆太吵",
            memory_policy="session",
        )
        self.builder = PlanningContextBuilder()

    def test_replacement_context_contains_target_neighbors_and_locks(self):
        context = self.builder.for_item_replacement(
            self.session,
            self.version,
            self.change,
            tool_evidence={"candidates": ["新展馆"]},
        )

        self.assertEqual(context.role, "item_replacement")
        self.assertEqual(context.payload["target_item"]["item_id"], "item-play")
        self.assertEqual(context.payload["adjacent_items"][0]["item_id"], "item-eat")
        self.assertEqual(context.payload["locked_item_ids"], ["item-eat"])

    def test_memory_context_excludes_full_plan_and_tool_evidence(self):
        context = self.builder.for_memory(self.session, self.change)

        self.assertEqual(context.payload["feedback_text"], "展馆太吵")
        self.assertNotIn("plan", context.payload)
        self.assertNotIn("tool_evidence", context.payload)

    def test_assistant_context_uses_summary_not_full_plan_payload(self):
        context = self.builder.for_assistant(
            self.session,
            current_version=self.version,
            pending_change=self.change,
        )

        self.assertEqual(context.payload["conversation"]["summary"], "用户想安静一些")
        self.assertEqual(
            context.payload["current_plan"]["timeline"][0]["item_id"],
            "item-play",
        )
        self.assertNotIn("description", context.payload["current_plan"]["timeline"][0])


if __name__ == "__main__":
    unittest.main()

