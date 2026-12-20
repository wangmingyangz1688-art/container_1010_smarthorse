import unittest

from app.services.execution_policy import (
    ActionSelectionError,
    select_executable_action_ids,
)


PLAN = {
    "executable_actions": [
        {"action_id": "required", "is_optional": False},
        {"action_id": "optional", "is_optional": True},
    ]
}


class SelectExecutableActionIdsTests(unittest.TestCase):
    def test_omitted_ids_select_required_only(self):
        self.assertEqual(select_executable_action_ids(PLAN, None), ["required"])

    def test_empty_ids_execute_nothing(self):
        self.assertEqual(select_executable_action_ids(PLAN, []), [])

    def test_explicit_optional_id_is_allowed(self):
        self.assertEqual(
            select_executable_action_ids(PLAN, ["optional"]),
            ["optional"],
        )

    def test_unknown_id_is_rejected(self):
        with self.assertRaisesRegex(ActionSelectionError, "未知 action_id"):
            select_executable_action_ids(PLAN, ["missing"])

    def test_duplicate_id_is_rejected(self):
        with self.assertRaisesRegex(ActionSelectionError, "不能重复"):
            select_executable_action_ids(PLAN, ["required", "required"])


if __name__ == "__main__":
    unittest.main()
