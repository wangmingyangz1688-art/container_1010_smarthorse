import unittest

from app.agents.run_control import (
    RUN_CANCELLED_ERROR_CODE,
    RUN_DEADLINE_EXCEEDED_ERROR_CODE,
    RunCancelledError,
    RunControl,
    RunControlPolicy,
    RunDeadlineExceededError,
)


class _FakeMonotonicClock:
    def __init__(self, initial=100.0):
        self.value = initial

    def __call__(self):
        return self.value


class RunControlTests(unittest.TestCase):
    def test_default_policy_preserves_unbounded_current_behavior(self):
        clock = _FakeMonotonicClock()
        control = RunControl(monotonic_clock=clock)

        clock.value = 100000.0
        control.checkpoint("intent_resolution")

        snapshot = control.snapshot()
        self.assertIsNone(snapshot.deadline_monotonic)
        self.assertFalse(snapshot.stop_requested)

    def test_policy_rejects_non_positive_deadline(self):
        for invalid in (0, -1.0):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    RunControlPolicy(total_deadline_seconds=invalid)

    def test_deadline_uses_injected_monotonic_clock(self):
        clock = _FakeMonotonicClock()
        control = RunControl(
            RunControlPolicy(total_deadline_seconds=5.0),
            monotonic_clock=clock,
        )

        clock.value = 104.999
        control.checkpoint("context_collection")
        clock.value = 105.0

        with self.assertRaises(RunDeadlineExceededError) as raised:
            control.checkpoint("context_collection")

        self.assertEqual(
            raised.exception.error_code,
            RUN_DEADLINE_EXCEEDED_ERROR_CODE,
        )
        self.assertEqual(raised.exception.node, "context_collection")
        self.assertEqual(
            control.snapshot().reason,
            "total_deadline_exceeded",
        )

    def test_remaining_seconds_is_read_only_and_clamped(self):
        clock = _FakeMonotonicClock()
        unbounded = RunControl(monotonic_clock=clock)
        bounded = RunControl(
            RunControlPolicy(total_deadline_seconds=5.0),
            monotonic_clock=clock,
        )

        self.assertIsNone(unbounded.remaining_seconds())
        self.assertEqual(bounded.remaining_seconds(), 5.0)
        clock.value = 106.0
        self.assertEqual(bounded.remaining_seconds(), 0.0)
        self.assertFalse(bounded.snapshot().stop_requested)

    def test_first_stop_reason_wins(self):
        control = RunControl()

        self.assertTrue(control.request_cancel("sse_stream_closed"))
        self.assertFalse(control.request_cancel("later_reason"))

        snapshot = control.snapshot()
        self.assertEqual(snapshot.error_code, RUN_CANCELLED_ERROR_CODE)
        self.assertEqual(snapshot.reason, "sse_stream_closed")

    def test_cancelled_checkpoint_exposes_stable_reason_and_node(self):
        control = RunControl()
        control.request_cancel("client_disconnected")

        with self.assertRaises(RunCancelledError) as raised:
            control.checkpoint("plan_generation")

        self.assertEqual(raised.exception.error_code, RUN_CANCELLED_ERROR_CODE)
        self.assertEqual(raised.exception.reason, "client_disconnected")
        self.assertEqual(raised.exception.node, "plan_generation")

    def test_empty_cancellation_reason_is_rejected(self):
        with self.assertRaises(ValueError):
            RunControl().request_cancel("")


if __name__ == "__main__":
    unittest.main()
