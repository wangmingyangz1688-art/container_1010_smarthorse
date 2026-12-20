import json
import unittest
from collections import Counter
from pathlib import Path

from app.evaluation.replay import FixedReplayProvider
from app.evaluation.runner import EvaluationRunner, load_eval_suite, load_fixture_bundle
from app.services.run_trace import RunTrace


class _DatasetPlanner:
    def _collect_planning_context_fast(self, *args, **kwargs):
        raise AssertionError("real fast context must be replaced")

    def _collect_planning_context_parallel(self, *args, **kwargs):
        raise AssertionError("real agent context must be replaced")

    def plan_activity(self, request, progress_callback=None, *, run_state=None):
        if request["execution_mode"] == "fast":
            self._collect_planning_context_fast()
        else:
            self._collect_planning_context_parallel()
        return {
            "plan_id": "dataset-contract-plan",
            "timeline": [
                {
                    "name": "固定契约场所",
                    "activity_type": "play",
                    "start_time": "14:00",
                    "end_time": "15:00",
                    "estimated_cost": 0,
                    "location": {"longitude": 113.9, "latitude": 22.5},
                }
            ],
            "budget": {"total": 0},
            "quality_report": {"passed": True, "score": 100},
        }

BACKEND_ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = BACKEND_ROOT / "evals" / "cases" / "baseline_v2.json"
FIXTURES_PATH = BACKEND_ROOT / "evals" / "fixtures" / "baseline_v2.json"


class EvalDatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.suite = load_eval_suite(CASES_PATH)
        cls.fixture_bundle = load_fixture_bundle(FIXTURES_PATH)

    def test_baseline_v2_has_expected_size_and_profiles(self):
        self.assertEqual(self.suite.suite_id, "smart_horse_p1_1b_baseline_v2")
        self.assertEqual(len(self.suite.cases), 64)
        self.assertEqual(
            sum("smoke" in case.tags for case in self.suite.cases),
            12,
        )
        self.assertTrue(
            all(case.modes == ["fast", "agent"] for case in self.suite.cases)
        )

    def test_coverage_matrix_is_explicit_and_balanced(self):
        bucket_counts = Counter(
            tag
            for case in self.suite.cases
            for tag in case.tags
            if tag.startswith("bucket:")
        )
        self.assertEqual(
            bucket_counts,
            {
                "bucket:scenario": 16,
                "bucket:constraint": 16,
                "bucket:spatial": 8,
                "bucket:context": 6,
                "bucket:resilience": 18,
            },
        )

        region_counts = Counter(
            tag
            for case in self.suite.cases
            for tag in case.tags
            if tag.startswith("region:")
        )
        self.assertEqual(len(region_counts), 5)
        self.assertTrue(all(count >= 7 for count in region_counts.values()))

        for case in self.suite.cases:
            self.assertEqual(
                sum(tag.startswith("bucket:") for tag in case.tags),
                1,
                case.case_id,
            )
            self.assertEqual(
                sum(tag.startswith("region:") for tag in case.tags),
                1,
                case.case_id,
            )
            self.assertEqual(
                sum(tag.startswith("outcome:") for tag in case.tags),
                1,
                case.case_id,
            )
            self.assertEqual(len(case.tags), len(set(case.tags)), case.case_id)

    def test_expected_outcomes_are_declared_before_runtime(self):
        outcome_counts = Counter(
            case.expected.expected_status for case in self.suite.cases
        )
        self.assertEqual(outcome_counts, {"success": 46, "degraded": 18})

        for case in self.suite.cases:
            expected_tag = f"outcome:{case.expected.expected_status}"
            self.assertIn(expected_tag, case.tags, case.case_id)
            if case.expected.expected_status == "success":
                self.assertTrue(
                    case.expected.require_timeline_feasible,
                    case.case_id,
                )
            else:
                self.assertEqual(
                    case.expected.min_grounded_poi_ratio,
                    0.0,
                    case.case_id,
                )

    def test_fixture_references_are_complete_without_orphans(self):
        fixtures = {
            fixture.fixture_id: fixture for fixture in self.fixture_bundle.fixtures
        }
        referenced_ids = {case.fixture_id for case in self.suite.cases}
        self.assertEqual(len(fixtures), 9)
        self.assertEqual(referenced_ids, set(fixtures))

        for case in self.suite.cases:
            fixture = fixtures[case.fixture_id]
            self.assertEqual(case.request.city, fixture.search_scope.city, case.case_id)
            self.assertEqual(
                case.request.district,
                fixture.search_scope.district,
                case.case_id,
            )
            fixture_text = json.dumps(
                fixture.model_dump(mode="json"),
                ensure_ascii=False,
            )
            for keyword in case.expected.required_keywords:
                self.assertIn(keyword, fixture_text, case.case_id)

    def test_smoke_profile_spans_every_bucket_and_region(self):
        smoke_cases = [
            case for case in self.suite.cases if "smoke" in case.tags
        ]
        smoke_buckets = {
            tag
            for case in smoke_cases
            for tag in case.tags
            if tag.startswith("bucket:")
        }
        smoke_regions = {
            tag
            for case in smoke_cases
            for tag in case.tags
            if tag.startswith("region:")
        }
        self.assertEqual(
            smoke_buckets,
            {
                "bucket:scenario",
                "bucket:constraint",
                "bucket:spatial",
                "bucket:context",
                "bucket:resilience",
            },
        )
        self.assertEqual(len(smoke_regions), 5)

    def test_profiles_schedule_expected_number_of_serial_runs(self):
        runner = EvaluationRunner(
            _DatasetPlanner(),
            self.suite,
            self.fixture_bundle,
        )
        progress = []
        smoke_report = runner.run(
            profile="smoke",
            progress_callback=progress.append,
        )
        full_report = runner.run(profile="full")

        self.assertEqual(len(smoke_report.results), 24)
        self.assertEqual(len(progress), 48)
        self.assertEqual(progress[-1]["completed"], 24)
        self.assertEqual(len(full_report.results), 128)
    def test_intentional_empty_catalog_is_not_a_replay_miss(self):
        fixture = next(
            fixture
            for fixture in self.fixture_bundle.fixtures
            if fixture.fixture_id == "shanghai_pudong_empty_v2"
        )
        provider = FixedReplayProvider(fixture, RunTrace(log_events=False))

        self.assertEqual(
            provider.search_poi_rest("电影院", "上海", offset=5),
            [],
        )
        stats = provider.stats()
        self.assertEqual(stats["misses"], [])
        self.assertEqual(stats["search_calls"], 1)
        self.assertEqual(len(stats["zero_results"]), 1)

    def test_fast_context_candidates_receive_unique_fixture_identity(self):
        for fixture in self.fixture_bundle.fixtures:
            provider = FixedReplayProvider(fixture, RunTrace(log_events=False))
            original = fixture.contexts["fast"].model_dump(mode="python")
            context = provider.context_for("fast")
            candidates = [
                candidate
                for group in ("venues", "restaurants")
                for candidate in context["poi_candidates"].get(group, [])
            ]
            candidate_ids = [candidate["id"] for candidate in candidates]

            self.assertEqual(len(candidate_ids), len(set(candidate_ids)))
            self.assertTrue(
                all(
                    candidate_id.startswith(f"replay:{fixture.fixture_id}:")
                    for candidate_id in candidate_ids
                )
            )
            self.assertEqual(
                fixture.contexts["fast"].model_dump(mode="python"),
                original,
            )


if __name__ == "__main__":
    unittest.main()
