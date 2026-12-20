import tempfile
import unittest
from pathlib import Path

from app.services.planning_session_store import (
    PlanVersionConflict,
    PlanningSessionStore,
)


class PlanningSessionStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = PlanningSessionStore(Path(self.temp_dir.name) / "sessions.sqlite3")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_session_plan_versions_and_change_survive_new_store_instance(self):
        session = self.store.create_session(
            user_id="user-one",
            original_request={"message": "想散步"},
            confirmed_constraints={"city": "南京"},
        )
        first = self.store.append_plan_version(
            session_id=session.session_id,
            plan={
                "plan_id": "plan-one",
                "timeline": [{"order": 1, "activity_type": "play"}],
            },
        )
        item_id = first.plan["timeline"][0]["item_id"]
        change = self.store.create_change_request(
            session_id=session.session_id,
            operation="replace_item",
            target_item_id=item_id,
            feedback_text="这里人太多",
        )

        reopened = PlanningSessionStore(self.store.path)
        loaded = reopened.get_session(session.session_id)
        loaded_change = reopened.get_change_request(change.change_id)

        self.assertEqual(loaded.current_plan_version_id, first.version_id)
        self.assertEqual(loaded_change.target_item_id, item_id)
        self.assertEqual(loaded_change.status, "pending_confirmation")

    def test_optimistic_version_check_rejects_stale_change_and_write(self):
        session = self.store.create_session(user_id="u", original_request={})
        first = self.store.append_plan_version(
            session_id=session.session_id,
            plan={"plan_id": "one", "timeline": []},
        )
        second = self.store.append_plan_version(
            session_id=session.session_id,
            plan={"plan_id": "two", "timeline": []},
            expected_current_version_id=first.version_id,
        )

        with self.assertRaises(PlanVersionConflict):
            self.store.create_change_request(
                session_id=session.session_id,
                operation="full_replan",
                base_plan_version_id=first.version_id,
            )
        with self.assertRaises(PlanVersionConflict):
            self.store.append_plan_version(
                session_id=session.session_id,
                plan={"plan_id": "three", "timeline": []},
                expected_current_version_id=first.version_id,
            )
        self.assertEqual(
            self.store.get_session(session.session_id).current_plan_version_id,
            second.version_id,
        )

    def test_replace_item_rejects_unknown_timeline_identity(self):
        session = self.store.create_session(user_id="u", original_request={})
        version = self.store.append_plan_version(
            session_id=session.session_id,
            plan={
                "plan_id": "one",
                "timeline": [{"order": 1, "activity_type": "play"}],
            },
        )

        with self.assertRaisesRegex(ValueError, "target_item_id"):
            self.store.create_change_request(
                session_id=session.session_id,
                operation="replace_item",
                base_plan_version_id=version.version_id,
                target_item_id="item-missing",
            )

    def test_change_status_requires_valid_human_in_the_loop_transition(self):
        session = self.store.create_session(user_id="u", original_request={})
        change = self.store.create_change_request(
            session_id=session.session_id,
            operation="adjust_time",
            requires_confirmation=True,
        )

        confirmed = self.store.transition_change(change.change_id, "confirmed")
        executing = self.store.transition_change(confirmed.change_id, "executing")
        applied = self.store.transition_change(executing.change_id, "applied")

        self.assertEqual(applied.status, "applied")
        self.assertIsNone(self.store.get_session(session.session_id).pending_change_id)
        with self.assertRaises(ValueError):
            self.store.transition_change(change.change_id, "confirmed")


if __name__ == "__main__":
    unittest.main()

