import json
import tempfile
import unittest
from pathlib import Path

import summarize_route_experiment as cli
from app.evaluation.route_experiment import build_route_experiment_report
from tests.test_route_experiment import _case_run


class SummarizeRouteExperimentCliTests(unittest.TestCase):
    def test_cli_rebuilds_report_without_changing_results(self):
        report = build_route_experiment_report(
            suite_id="route_suite_test",
            profile="full",
            results=[
                _case_run("offline_case", 1, "success"),
                _case_run("offline_case", 2, "success"),
            ],
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.json"
            target = root / "rebuilt.json"
            markdown = root / "rebuilt.md"
            source.write_text(json.dumps(report), encoding="utf-8")

            result = cli.main([
                "--input", str(source),
                "--json-output", str(target),
                "--markdown-output", str(markdown),
            ])

            rebuilt = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(result, 0)
            self.assertEqual(rebuilt["results"], report["results"])
            self.assertEqual(
                rebuilt["layered_stability"]["analysis_policy_version"],
                "route-layered-stability-v1",
            )
            self.assertIn("## Comparability Funnel", markdown.read_text("utf-8"))

    def test_cli_rejects_in_place_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.json"
            source.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must be distinct"):
                cli.main([
                    "--input", str(source),
                    "--json-output", str(source),
                ])


if __name__ == "__main__":
    unittest.main()
