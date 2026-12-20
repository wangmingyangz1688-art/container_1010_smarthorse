import json
import unittest

from app.domain.route_evidence import SelectionRouteAssessment
from app.domain.route_quality import (
    ROUTE_QUALITY_POLICY_VERSION,
    compare_route_quality,
    project_route_quality,
)


def _assessment(
    *,
    source: str,
    status: str = "complete",
    expected_leg_count: int = 2,
    distance_m: int | None = 3000,
    duration_seconds: int | None = 1800,
) -> SelectionRouteAssessment:
    successful_leg_count = expected_leg_count if status == "complete" else 1
    return SelectionRouteAssessment(
        source=source,
        draft_status=status,
        status=status,
        expected_leg_count=expected_leg_count,
        ready_leg_count=successful_leg_count,
        successful_leg_count=successful_leg_count,
        failed_leg_count=0,
        budget_skipped_leg_count=0,
        total_distance_m=distance_m,
        total_duration_seconds=duration_seconds,
    )


class RouteQualityComparisonTests(unittest.TestCase):
    def test_shadow_dominates_when_both_metrics_materially_improve(self):
        result = compare_route_quality(
            _assessment(source="production"),
            _assessment(
                source="shadow",
                distance_m=2500,
                duration_seconds=1500,
            ),
            category_sequence_matches=True,
        )

        self.assertEqual(result.status, "comparable")
        self.assertEqual(result.distance_relation, "SHADOW_BETTER")
        self.assertEqual(result.duration_relation, "SHADOW_BETTER")
        self.assertEqual(result.outcome, "SHADOW_DOMINATES")
        self.assertEqual(result.distance_difference_m, -500)

    def test_production_dominates_when_shadow_is_materially_worse(self):
        result = compare_route_quality(
            _assessment(source="production"),
            _assessment(
                source="shadow",
                distance_m=3500,
                duration_seconds=2100,
            ),
            category_sequence_matches=True,
        )

        self.assertEqual(result.outcome, "PRODUCTION_DOMINATES")

    def test_small_absolute_differences_are_near_equivalent(self):
        result = compare_route_quality(
            _assessment(source="production"),
            _assessment(
                source="shadow",
                distance_m=2910,
                duration_seconds=1745,
            ),
            category_sequence_matches=True,
        )

        self.assertEqual(result.distance_relation, "WITHIN_TOLERANCE")
        self.assertEqual(result.duration_relation, "WITHIN_TOLERANCE")
        self.assertEqual(result.outcome, "NEAR_EQUIVALENT")

    def test_absolute_and_relative_thresholds_must_both_be_met(self):
        result = compare_route_quality(
            _assessment(
                source="production",
                distance_m=10000,
                duration_seconds=4000,
            ),
            _assessment(
                source="shadow",
                distance_m=9600,
                duration_seconds=3840,
            ),
            category_sequence_matches=True,
        )

        self.assertEqual(result.distance_relation, "WITHIN_TOLERANCE")
        self.assertEqual(result.duration_relation, "WITHIN_TOLERANCE")

    def test_opposing_material_differences_are_a_tradeoff(self):
        result = compare_route_quality(
            _assessment(source="production"),
            _assessment(
                source="shadow",
                distance_m=2500,
                duration_seconds=2100,
            ),
            category_sequence_matches=True,
        )

        self.assertEqual(result.outcome, "TRADEOFF")

    def test_exact_absolute_and_relative_thresholds_are_material(self):
        for shadow_distance, shadow_duration, expected_relation in (
            (1900, 1140, "SHADOW_BETTER"),
            (2100, 1260, "PRODUCTION_BETTER"),
        ):
            with self.subTest(relation=expected_relation):
                result = compare_route_quality(
                    _assessment(
                        source="production",
                        distance_m=2000,
                        duration_seconds=1200,
                    ),
                    _assessment(
                        source="shadow",
                        distance_m=shadow_distance,
                        duration_seconds=shadow_duration,
                    ),
                    category_sequence_matches=True,
                )

                self.assertEqual(result.distance_relation, expected_relation)
                self.assertEqual(result.duration_relation, expected_relation)

    def test_not_comparable_reasons_are_stable(self):
        cases = (
            (
                None,
                _assessment(source="shadow"),
                True,
                "PRODUCTION_ROUTE_INCOMPLETE",
            ),
            (
                _assessment(source="production"),
                None,
                True,
                "SHADOW_ROUTE_INCOMPLETE",
            ),
            (
                _assessment(source="production", expected_leg_count=0),
                _assessment(source="shadow", expected_leg_count=0),
                True,
                "NO_ROUTE_LEGS",
            ),
            (
                _assessment(source="production", expected_leg_count=2),
                _assessment(source="shadow", expected_leg_count=1),
                True,
                "EXPECTED_LEG_COUNT_MISMATCH",
            ),
            (
                _assessment(source="production"),
                _assessment(source="shadow"),
                None,
                "CATEGORY_SEQUENCE_UNAVAILABLE",
            ),
            (
                _assessment(source="production"),
                _assessment(source="shadow"),
                False,
                "CATEGORY_SEQUENCE_MISMATCH",
            ),
            (
                _assessment(source="production", distance_m=None),
                _assessment(source="shadow"),
                True,
                "ROUTE_TOTALS_UNAVAILABLE",
            ),
        )

        for production, shadow, sequence_matches, expected_reason in cases:
            with self.subTest(reason=expected_reason):
                result = compare_route_quality(
                    production,
                    shadow,
                    category_sequence_matches=sequence_matches,
                )
                self.assertEqual(result.status, "not_comparable")
                self.assertEqual(result.reason_code, expected_reason)

    def test_projection_excludes_exact_route_values(self):
        result = compare_route_quality(
            _assessment(source="production"),
            _assessment(
                source="shadow",
                distance_m=2500,
                duration_seconds=1500,
            ),
            category_sequence_matches=True,
        )

        projected = project_route_quality(result)
        serialized = json.dumps(projected, sort_keys=True)

        self.assertEqual(
            projected,
            {
                "status": "comparable",
                "policy_version": ROUTE_QUALITY_POLICY_VERSION,
                "reason_code": None,
                "distance_relation": "SHADOW_BETTER",
                "duration_relation": "SHADOW_BETTER",
                "outcome": "SHADOW_DOMINATES",
            },
        )
        for forbidden in ("2500", "3000", "1500", "1800", "difference"):
            self.assertNotIn(forbidden, serialized)


if __name__ == "__main__":
    unittest.main()
