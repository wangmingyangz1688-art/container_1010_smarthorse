import tempfile
import unittest
from pathlib import Path

from app.services.planning_session_store import PlanningSessionStore


class PlanningSessionContextUpdateTests(unittest.TestCase):
    def test_explicit_context_is_persisted_and_message_window_is_bounded(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = PlanningSessionStore(Path(temp_dir) / "sessions.sqlite3")
            session = store.create_session(user_id="u", original_request={})
            messages = [
                {"role": "user", "content": str(index)}
                for index in range(60)
            ]

            updated = store.update_session_context(
                session.session_id,
                status="planning",
                confirmed_constraints={"city": "南京"},
                locked_item_ids=["item-1", "item-1", "item-2"],
                avoid_poi_ids=["poi-old"],
                conversation_summary="用户偏好安静场所",
                recent_messages=messages,
            )

            self.assertEqual(updated.status, "planning")
            self.assertEqual(updated.confirmed_constraints, {"city": "南京"})
            self.assertEqual(updated.locked_item_ids, ["item-1", "item-2"])
            self.assertEqual(updated.conversation_summary, "用户偏好安静场所")
            self.assertEqual(len(updated.recent_messages), 50)
            self.assertEqual(updated.recent_messages[0]["content"], "10")


if __name__ == "__main__":
    unittest.main()
