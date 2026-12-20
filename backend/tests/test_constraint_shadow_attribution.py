import unittest

from app.agents.constraint_shadow_attribution import attribute_selection_context
from app.domain.planning_problem import (
    CandidateScore,
    GreedySelection,
    PlanningCandidate,
)


def _selection(requirement_id: str, candidate_id: str) -> GreedySelection:
    return GreedySelection(
        requirement_id=requirement_id,
        candidate_id=candidate_id,
        score=CandidateScore(
            candidate_id=candidate_id,
            total=0,
            components=(),
        ),
    )


class ConstraintShadowAttributionTests(unittest.TestCase):
    def setUp(self):
        self.catalog = (
            PlanningCandidate(candidate_id="amap:venue-one", category="venue"),
            PlanningCandidate(
                candidate_id="amap:restaurant-one",
                category="restaurant",
            ),
            PlanningCandidate(candidate_id="amap:venue-two", category="venue"),
        )
        self.shadow = (
            _selection("requirement-venue", "amap:venue-one"),
            _selection("requirement-food", "amap:restaurant-one"),
        )

    def test_all_production_selections_are_in_context_catalog(self):
        result = attribute_selection_context(
            catalog_candidates=self.catalog,
            shadow_selections=self.shadow,
            production_ids=("amap:venue-two", "amap:restaurant-one"),
            production_categories=("venue", "restaurant"),
        )

        self.assertEqual(
            result.catalog_attribution_code,
            "PRODUCTION_ALL_IN_CONTEXT_CATALOG",
        )
        self.assertEqual(result.production_catalog_member_count, 2)
        self.assertEqual(result.production_outside_catalog_count, 0)
        self.assertTrue(result.category_sequence_matches)
        self.assertEqual(result.category_comparison_code, "EXACT_MATCH")

    def test_partially_shared_catalog_is_separately_classified(self):
        result = attribute_selection_context(
            catalog_candidates=self.catalog,
            shadow_selections=self.shadow,
            production_ids=("amap:venue-two", "amap:outside-restaurant"),
            production_categories=("venue", "restaurant"),
        )

        self.assertEqual(
            result.catalog_attribution_code,
            "PRODUCTION_PARTIALLY_IN_CONTEXT_CATALOG",
        )
        self.assertEqual(result.production_catalog_member_count, 1)
        self.assertEqual(result.production_outside_catalog_count, 1)
        self.assertTrue(result.category_sequence_matches)

    def test_outside_catalog_can_still_have_matching_category_shape(self):
        result = attribute_selection_context(
            catalog_candidates=self.catalog,
            shadow_selections=self.shadow,
            production_ids=("amap:outside-venue", "amap:outside-restaurant"),
            production_categories=("venue", "restaurant"),
        )

        self.assertEqual(
            result.catalog_attribution_code,
            "PRODUCTION_OUTSIDE_CONTEXT_CATALOG",
        )
        self.assertEqual(result.production_catalog_member_count, 0)
        self.assertEqual(result.production_outside_catalog_count, 2)
        self.assertEqual(
            dict(result.shadow_category_counts),
            {"restaurant": 1, "venue": 1},
        )
        self.assertEqual(
            dict(result.production_category_counts),
            {"restaurant": 1, "venue": 1},
        )
        self.assertTrue(result.category_sequence_matches)

    def test_category_order_difference_is_reported_without_identities(self):
        result = attribute_selection_context(
            catalog_candidates=self.catalog,
            shadow_selections=self.shadow,
            production_ids=("amap:restaurant-one", "amap:venue-one"),
            production_categories=("restaurant", "venue"),
        )

        self.assertFalse(result.category_sequence_matches)
        self.assertEqual(
            result.category_comparison_code,
            "SAME_SELECTION_DIFFERENT_ORDER",
        )

    def test_shadow_category_sequence_can_be_production_subsequence(self):
        result = attribute_selection_context(
            catalog_candidates=self.catalog,
            shadow_selections=self.shadow,
            production_ids=(
                "amap:venue-one",
                "amap:venue-two",
                "amap:restaurant-one",
            ),
            production_categories=("venue", "venue", "restaurant"),
        )

        self.assertFalse(result.category_sequence_matches)
        self.assertEqual(
            result.category_comparison_code,
            "SHADOW_SUBSEQUENCE_OF_PRODUCTION",
        )

    def test_empty_or_unknown_production_is_not_category_comparable(self):
        empty = attribute_selection_context(
            catalog_candidates=self.catalog,
            shadow_selections=self.shadow,
            production_ids=(),
            production_categories=(),
        )
        unknown = attribute_selection_context(
            catalog_candidates=self.catalog,
            shadow_selections=self.shadow,
            production_ids=("amap:unknown",),
            production_categories=("unknown",),
        )

        self.assertEqual(
            empty.catalog_attribution_code,
            "PRODUCTION_SELECTIONS_EMPTY",
        )
        self.assertIsNone(empty.category_sequence_matches)
        self.assertIsNone(unknown.category_sequence_matches)
        self.assertIsNone(empty.category_comparison_code)
        self.assertIsNone(unknown.category_comparison_code)
        self.assertEqual(dict(unknown.production_category_counts), {"unknown": 1})


if __name__ == "__main__":
    unittest.main()
