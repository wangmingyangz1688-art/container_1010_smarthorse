import unittest

from app.agents.constraint_shadow_comparison import (
    compare_ordered_values,
    compare_selection_ids,
)


class ConstraintShadowComparisonTests(unittest.TestCase):
    def test_classifies_ordered_selection_relationships(self):
        cases = [
            (("a", "b"), ("a", "b"), "EXACT_MATCH", 2, True),
            (
                ("b", "a"),
                ("a", "b"),
                "SAME_SELECTION_DIFFERENT_ORDER",
                2,
                False,
            ),
            (
                ("a", "c"),
                ("a", "b", "c"),
                "SHADOW_SUBSEQUENCE_OF_PRODUCTION",
                2,
                False,
            ),
            (
                ("a", "b", "c"),
                ("a", "c"),
                "PRODUCTION_SUBSEQUENCE_OF_SHADOW",
                2,
                False,
            ),
            (("a", "b"), ("b", "c"), "PARTIAL_OVERLAP", 1, False),
            (("a",), ("b",), "DISJOINT_SELECTIONS", 0, False),
        ]

        for shadow, production, code, overlap, exact_match in cases:
            with self.subTest(code=code):
                result = compare_selection_ids(shadow, production)
                self.assertEqual(result.code, code)
                self.assertEqual(result.overlap_count, overlap)
                self.assertIs(result.exact_match, exact_match)
                self.assertEqual(result.shadow_selection_count, len(shadow))
                self.assertEqual(result.production_selection_count, len(production))

    def test_empty_side_is_not_comparable(self):
        for shadow, production in (((), ("a",)), (("a",), ()), ((), ())):
            with self.subTest(shadow=shadow, production=production):
                result = compare_selection_ids(shadow, production)
                self.assertEqual(result.code, "NOT_COMPARABLE")
                self.assertIsNone(result.exact_match)

    def test_prefix_is_subsequence_not_exact_match(self):
        result = compare_selection_ids(("a",), ("a", "b"))

        self.assertEqual(result.code, "SHADOW_SUBSEQUENCE_OF_PRODUCTION")
        self.assertFalse(result.exact_match)

    def test_duplicate_overlap_uses_multiset_count(self):
        result = compare_selection_ids(("a", "a"), ("a", "b"))

        self.assertEqual(result.code, "PARTIAL_OVERLAP")
        self.assertEqual(result.overlap_count, 1)

    def test_safe_category_values_use_the_same_order_relationships(self):
        result = compare_ordered_values(
            ("venue", "restaurant"),
            ("venue", "venue", "restaurant"),
        )

        self.assertEqual(result.code, "SHADOW_SUBSEQUENCE_OF_PRODUCTION")
        self.assertEqual(result.overlap_count, 2)


if __name__ == "__main__":
    unittest.main()
