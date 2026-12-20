import unittest
from unittest.mock import patch

import run_route_experiments as cli


class RunRouteExperimentsCliTests(unittest.TestCase):
    def test_parse_args_has_bounded_repetitions(self):
        args = cli.parse_args(["--profile", "full", "--repetitions", "5"])
        self.assertEqual(args.profile, "full")
        self.assertEqual(args.repetitions, 5)

        with self.assertRaises(SystemExit):
            cli.parse_args(["--repetitions", "0"])
        with self.assertRaises(SystemExit):
            cli.parse_args(["--repetitions", "6"])

    def test_main_writes_requested_reports(self):
        report = {
            "schema_version": "1.0",
            "suite_id": "suite",
            "generated_at": "now",
            "aggregates": {
                "run_count": 0,
                "success_rate": None,
                "production_complete_rate": None,
                "shadow_complete_rate": None,
                "comparable_rate": None,
                "provider_call_count": 0,
                "budget_skipped_leg_count": 0,
                "quality_outcome_counts": {},
                "quality_reason_counts": {},
            },
            "case_stability": {
                "case_count": 0,
                "assessable_case_count": 0,
                "stable_case_count": 0,
                "variable_case_count": 0,
                "insufficient_repetition_case_count": 0,
                "stable_case_rate": None,
                "cases": [],
            },
            "tag_slices": [],
            "limitations": [],
        }
        runner = unittest.mock.Mock()
        runner.run.return_value = report
        with (
            patch.object(cli, "load_route_experiment_suite", return_value=object()),
            patch.object(cli, "RouteExperimentRunner", return_value=runner),
            patch.object(cli, "write_route_experiment_json") as write_json,
            patch.object(cli, "write_route_experiment_markdown") as write_markdown,
            patch("builtins.print"),
        ):
            result = cli.main([
                "--json-output", "out.json",
                "--markdown-output", "out.md",
                "--no-progress",
            ])

        self.assertEqual(result, 0)
        write_json.assert_called_once()
        write_markdown.assert_called_once()


if __name__ == "__main__":
    unittest.main()
