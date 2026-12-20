import json
import unittest

from app.agents.constraint_shadow_attribution import SelectionAttribution
from app.agents.constraint_shadow_comparison import SelectionComparison
from app.agents.run_state import (
    CandidateAdmissionSummary,
    ConstraintShadowArtifacts,
    RequirementAdmissionSummary,
)
from app.domain.planning_problem import (
    CandidateScore,
    CoordinateSource,
    ConstraintViolation,
    GreedySelection,
    GreedySolveResult,
    PlanningCandidate,
    PlanningLocation,
    PlanningProblem,
    PlanningRequirement,
    PlanningWindow,
)
from app.domain.route_draft import build_selection_route_draft
from app.domain.route_quality import compare_route_quality
from app.evaluation.constraint_shadow import (
    aggregate_constraint_shadows,
    project_constraint_shadow,
)


class ConstraintShadowEvaluationTests(unittest.TestCase):
    def test_infeasible_projection_preserves_production_selection_count(self):
        artifacts = ConstraintShadowArtifacts(
            status="evaluated",
            policy_version="agent-shadow-v1",
            solve_result=GreedySolveResult(status="infeasible"),
            production_candidate_ids=("amap:private-one", "amap:private-two"),
        )

        summary = project_constraint_shadow(artifacts)

        self.assertEqual(summary["production_selection_count"], 2)
        self.assertIsNone(summary["selection_comparison_code"])
        self.assertNotIn("private-one", json.dumps(summary))

    def test_projection_is_stable_and_does_not_expose_candidate_identity(self):
        problem = PlanningProblem(
            window=PlanningWindow(start_minute=840, end_minute=1080),
            requirements=(
                PlanningRequirement(
                    requirement_id="required-play",
                    order=0,
                    category="venue",
                ),
            ),
            candidates=(
                PlanningCandidate(
                    candidate_id="amap:sensitive-poi-id",
                    category="venue",
                ),
            ),
        )
        solve_result = GreedySolveResult(
            status="infeasible",
            violations=(
                ConstraintViolation(
                    code="COST_UNKNOWN",
                    requirement_id="required-play",
                    candidate_id="amap:sensitive-poi-id",
                ),
                ConstraintViolation(
                    code="COST_UNKNOWN",
                    requirement_id="required-play",
                    candidate_id="amap:another-sensitive-id",
                ),
            ),
        )
        artifacts = ConstraintShadowArtifacts(
            status="evaluated",
            policy_version="fast-shadow-v2",
            problem=problem,
            solve_result=solve_result,
            production_candidate_ids=("amap:sensitive-poi-id",),
            selection_matches=False,
            selection_comparison=SelectionComparison(
                code="PARTIAL_OVERLAP",
                shadow_selection_count=1,
                production_selection_count=2,
                overlap_count=1,
                exact_match=False,
            ),
            selection_attribution=SelectionAttribution(
                catalog_attribution_code=(
                    "PRODUCTION_PARTIALLY_IN_CONTEXT_CATALOG"
                ),
                production_catalog_member_count=1,
                production_outside_catalog_count=1,
                shadow_category_counts=(("venue", 1),),
                production_category_counts=(
                    ("restaurant", 1),
                    ("venue", 1),
                ),
                category_sequence_matches=False,
                category_comparison_code="PARTIAL_OVERLAP",
            ),
            mapping_issue_codes=("DISTANCE_UNAVAILABLE", "DISTANCE_UNAVAILABLE"),
            candidate_admission=(
                CandidateAdmissionSummary(
                    category="venue",
                    candidate_count=1,
                    grounded_count=0,
                    missing_provider_id_count=1,
                    generic_name_count=0,
                    invalid_coordinates_count=0,
                ),
            ),
            requirement_admission=(
                RequirementAdmissionSummary(
                    order=0,
                    category="venue",
                    matching_candidate_count=1,
                    grounded_matching_candidate_count=0,
                ),
            ),
        )
        route_problem = problem.model_copy(
            update={
                "origin_location": PlanningLocation(
                    longitude=116.39,
                    latitude=39.89,
                    source=CoordinateSource.REQUEST_FACT,
                ),
                "candidates": (
                    problem.candidates[0].model_copy(
                        update={
                            "location": PlanningLocation(
                                longitude=116.4,
                                latitude=39.9,
                                source=CoordinateSource.PROVIDER_FACT,
                            )
                        }
                    ),
                ),
            }
        )
        artifacts.production_route_draft = build_selection_route_draft(
            route_problem,
            ("amap:sensitive-poi-id",),
            source="production",
        )
        artifacts.route_quality = compare_route_quality(
            None,
            None,
            category_sequence_matches=False,
        )

        summary = project_constraint_shadow(artifacts)

        self.assertEqual(summary["requirement_count"], 1)
        self.assertEqual(summary["candidate_count"], 1)
        self.assertEqual(summary["selection_comparison_code"], "PARTIAL_OVERLAP")
        self.assertEqual(summary["shadow_selection_count"], 1)
        self.assertEqual(summary["production_selection_count"], 2)
        self.assertEqual(summary["selection_overlap_count"], 1)
        self.assertEqual(
            summary["catalog_attribution_code"],
            "PRODUCTION_PARTIALLY_IN_CONTEXT_CATALOG",
        )
        self.assertEqual(summary["production_catalog_member_count"], 1)
        self.assertEqual(summary["production_outside_catalog_count"], 1)
        self.assertEqual(summary["shadow_category_counts"], {"venue": 1})
        self.assertEqual(
            summary["production_category_counts"],
            {"restaurant": 1, "venue": 1},
        )
        self.assertFalse(summary["category_sequence_matches"])
        self.assertEqual(
            summary["category_comparison_code"],
            "PARTIAL_OVERLAP",
        )
        self.assertEqual(summary["violation_codes"], ["COST_UNKNOWN"])
        self.assertEqual(
            summary["mapping_issue_codes"],
            ["DISTANCE_UNAVAILABLE"],
        )
        self.assertEqual(
            summary["candidate_admission"],
            [
                {
                    "category": "venue",
                    "candidate_count": 1,
                    "grounded_count": 0,
                    "missing_provider_id_count": 1,
                    "generic_name_count": 0,
                    "invalid_coordinates_count": 0,
                }
            ],
        )
        self.assertEqual(
            summary["requirement_admission"],
            [
                {
                    "order": 0,
                    "category": "venue",
                    "matching_candidate_count": 1,
                    "grounded_matching_candidate_count": 0,
                }
            ],
        )
        self.assertEqual(
            summary["route_readiness"]["production"]["ready_leg_count"],
            1,
        )
        self.assertEqual(summary["route_readiness"]["shadow"], {})
        self.assertEqual(
            summary["route_quality"],
            {
                "status": "not_comparable",
                "policy_version": "walking-route-quality-v1",
                "reason_code": "PRODUCTION_ROUTE_INCOMPLETE",
                "distance_relation": None,
                "duration_relation": None,
                "outcome": None,
            },
        )
        serialized = json.dumps(summary, ensure_ascii=False)
        self.assertNotIn("sensitive-poi-id", serialized)
        self.assertNotIn("production_candidate_ids", serialized)

    def test_aggregate_uses_run_level_codes_and_explicit_denominators(self):
        summaries = [
            {
                "status": "evaluated",
                "policy_version": "fast-shadow-v1",
                "solve_status": "feasible",
                "selection_matches": True,
                "selection_comparison_code": "EXACT_MATCH",
                "catalog_attribution_code": (
                    "PRODUCTION_ALL_IN_CONTEXT_CATALOG"
                ),
                "category_comparison_code": "EXACT_MATCH",
                "violation_codes": [],
                "mapping_issue_codes": ["DISTANCE_UNAVAILABLE", "DISTANCE_UNAVAILABLE"],
            },
            {
                "status": "evaluated",
                "policy_version": "fast-shadow-v2",
                "solve_status": "infeasible",
                "selection_matches": None,
                "violation_codes": ["COST_UNKNOWN", "COST_UNKNOWN"],
                "mapping_issue_codes": ["DISTANCE_UNAVAILABLE"],
                "catalog_attribution_code": (
                    "PRODUCTION_OUTSIDE_CONTEXT_CATALOG"
                ),
            },
            {
                "status": "skipped",
                "policy_version": "fast-shadow-v1",
                "reason_code": "STRUCTURED_CANDIDATES_UNAVAILABLE",
            },
            {
                "status": "failed",
                "policy_version": "fast-shadow-v1",
                "reason_code": "CONSTRAINT_SHADOW_FAILED",
            },
            {},
        ]

        aggregate = aggregate_constraint_shadows(summaries)

        self.assertEqual(aggregate["run_count"], 5)
        self.assertEqual(aggregate["reported_count"], 4)
        self.assertEqual(aggregate["evaluated_count"], 2)
        self.assertEqual(aggregate["skipped_count"], 1)
        self.assertEqual(aggregate["failed_count"], 1)
        self.assertEqual(aggregate["evaluation_rate"], 0.4)
        self.assertEqual(aggregate["feasible_rate"], 0.5)
        self.assertEqual(aggregate["comparable_count"], 1)
        self.assertEqual(aggregate["selection_match_rate"], 1.0)
        self.assertEqual(
            aggregate["policy_version_counts"],
            {"fast-shadow-v1": 3, "fast-shadow-v2": 1},
        )
        self.assertEqual(
            aggregate["reason_code_counts"],
            {
                "CONSTRAINT_SHADOW_FAILED": 1,
                "STRUCTURED_CANDIDATES_UNAVAILABLE": 1,
            },
        )
        self.assertEqual(
            aggregate["violation_code_counts"],
            {"COST_UNKNOWN": 1},
        )
        self.assertEqual(
            aggregate["mapping_issue_code_counts"],
            {"DISTANCE_UNAVAILABLE": 2},
        )
        self.assertEqual(
            aggregate["selection_comparison_code_counts"],
            {"EXACT_MATCH": 1},
        )
        self.assertEqual(
            aggregate["catalog_attribution_code_counts"],
            {
                "PRODUCTION_ALL_IN_CONTEXT_CATALOG": 1,
                "PRODUCTION_OUTSIDE_CONTEXT_CATALOG": 1,
            },
        )
        self.assertEqual(
            aggregate["category_comparison_code_counts"],
            {"EXACT_MATCH": 1},
        )

    def test_all_skipped_has_no_feasible_or_match_rate(self):
        aggregate = aggregate_constraint_shadows(
            [
                {
                    "status": "skipped",
                    "policy_version": "fast-shadow-v1",
                    "reason_code": "STRUCTURED_CANDIDATES_UNAVAILABLE",
                }
            ]
        )

        self.assertEqual(aggregate["evaluation_rate"], 0.0)
        self.assertIsNone(aggregate["feasible_rate"])
        self.assertIsNone(aggregate["selection_match_rate"])

    def test_projection_returns_empty_summary_when_shadow_was_not_reached(self):
        self.assertEqual(project_constraint_shadow(None), {})


if __name__ == "__main__":
    unittest.main()
