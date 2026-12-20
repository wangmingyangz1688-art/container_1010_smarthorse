import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch

from run_evals import _format_seconds, _print_progress, parse_args


class RunEvalsCliTests(unittest.TestCase):
    def test_defaults_use_baseline_v2_smoke_profile(self):
        with patch("sys.argv", ["run_evals.py"]):
            args = parse_args()

        self.assertEqual(args.profile, "smoke")
        self.assertEqual(args.cases.name, "baseline_v2.json")
        self.assertEqual(args.fixtures.name, "baseline_v2.json")
    def test_format_seconds_uses_stable_hour_clock(self):
        self.assertEqual(_format_seconds(0), "00:00:00")
        self.assertEqual(_format_seconds(3661.2), "01:01:01")

    def test_progress_is_visible_for_start_and_completion(self):
        output = StringIO()
        with redirect_stderr(output):
            _print_progress(
                {
                    "event": "started",
                    "completed": 0,
                    "total": 20,
                    "case_id": "case_one",
                    "mode": "fast",
                    "repetition": 1,
                }
            )
            _print_progress(
                {
                    "event": "planner_progress",
                    "case_id": "case_one",
                    "mode": "fast",
                    "repetition": 1,
                    "step": 2,
                    "total": 4,
                    "percent": 50,
                    "event_type": "progress",
                }
            )
            _print_progress(
                {
                    "event": "completed",
                    "completed": 1,
                    "total": 20,
                    "percent": 5.0,
                    "case_id": "case_one",
                    "mode": "fast",
                    "repetition": 1,
                    "status": "success",
                    "acceptance_passed": False,
                    "duration_ms": 12500,
                    "elapsed_seconds": 13,
                    "eta_seconds": 247,
                }
            )

        value = output.getvalue()
        self.assertIn("[START 1/20] case=case_one mode=fast", value)
        self.assertIn("[STEP] case=case_one mode=fast planner=2/4 percent=50", value)
        self.assertIn("[DONE 1/20] 5.0%", value)
        self.assertIn("acceptance=failed", value)
        self.assertIn("eta=00:04:07", value)


if __name__ == "__main__":
    unittest.main()
