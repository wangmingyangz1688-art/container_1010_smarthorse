import unittest

from pydantic import ValidationError

from app.evaluation.models import (
    EvalCase,
    EvalReport,
    EvalRunResult,
    EvalSuite,
    FixtureBundle,
)


def _case(case_id="case_one", modes=None):
    return {
        "case_id": case_id,
        "fixture_id": "fixture-one",
        "modes": modes or ["fast", "agent"],
        "request": {"message": "安排一次附近活动"},
    }


class EvalModelTests(unittest.TestCase):
    def test_legacy_report_defaults_case_stability_to_empty(self):
        report = EvalReport(
            suite_id="suite",
            generated_at="2026-08-12T00:00:00+00:00",
            results=[],
            aggregates={},
        )

        self.assertEqual(report.case_stability, {})

    def test_legacy_run_result_defaults_constraint_shadow_to_empty(self):
        result = EvalRunResult(
            run_id="run-legacy",
            case_id="case_one",
            mode="fast",
            repetition=1,
            status="success",
            duration_ms=1,
            metrics={},
            replay={},
            trace=[],
        )

        self.assertEqual(result.constraint_shadow, {})

    def test_case_parses_activity_request_defaults(self):
        case = EvalCase.model_validate(_case())
        self.assertEqual(case.request.execution_mode, "agent")
        self.assertEqual(case.modes, ["fast", "agent"])


    def test_case_rejects_unknown_request_fields(self):
        data = _case()
        data["request"]["budget"] = 300

        with self.assertRaises(ValidationError):
            EvalCase.model_validate(data)
    def test_duplicate_modes_are_rejected(self):
        with self.assertRaises(ValidationError):
            EvalCase.model_validate(_case(modes=["fast", "fast"]))

    def test_unknown_required_activity_type_is_rejected(self):
        data = _case()
        data["expected"] = {"required_activity_types": ["shopping"]}

        with self.assertRaises(ValidationError):
            EvalCase.model_validate(data)

    def test_duplicate_required_activity_types_are_rejected(self):
        data = _case()
        data["expected"] = {"required_activity_types": ["eat", "eat"]}

        with self.assertRaises(ValidationError):
            EvalCase.model_validate(data)

    def test_duplicate_case_and_fixture_ids_are_rejected(self):
        with self.assertRaises(ValidationError):
            EvalSuite.model_validate(
                {"suite_id": "suite", "cases": [_case(), _case()]}
            )

        fixture = {
            "fixture_id": "fixture-one",
            "contexts": {
                "fast": {},
                "agent": {},
            },
        }
        with self.assertRaises(ValidationError):
            FixtureBundle.model_validate({"fixtures": [fixture, fixture]})


if __name__ == "__main__":
    unittest.main()
