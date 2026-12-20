"""Identity-free attribution for production and shadow selection differences."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Literal, Optional, Sequence

from app.domain.planning_problem import GreedySelection, PlanningCandidate

from .constraint_shadow_comparison import (
    SelectionComparisonCode,
    compare_ordered_values,
)


CatalogAttributionCode = Literal[
    "PRODUCTION_SELECTIONS_EMPTY",
    "PRODUCTION_ALL_IN_CONTEXT_CATALOG",
    "PRODUCTION_PARTIALLY_IN_CONTEXT_CATALOG",
    "PRODUCTION_OUTSIDE_CONTEXT_CATALOG",
]


@dataclass(frozen=True, slots=True)
class SelectionAttribution:
    """Safe counts and category diagnostics without retaining POI identities."""

    catalog_attribution_code: CatalogAttributionCode
    production_catalog_member_count: int
    production_outside_catalog_count: int
    shadow_category_counts: tuple[tuple[str, int], ...]
    production_category_counts: tuple[tuple[str, int], ...]
    category_sequence_matches: Optional[bool]
    category_comparison_code: Optional[SelectionComparisonCode] = None


def attribute_selection_context(
    *,
    catalog_candidates: Sequence[PlanningCandidate],
    shadow_selections: Sequence[GreedySelection],
    production_ids: Sequence[str],
    production_categories: Sequence[str],
) -> SelectionAttribution:
    """Classify catalog membership and category shape without leaking IDs."""

    catalog_by_id = {
        candidate.candidate_id: candidate.category
        for candidate in catalog_candidates
    }
    member_count = sum(
        candidate_id in catalog_by_id for candidate_id in production_ids
    )
    outside_count = len(production_ids) - member_count

    if not production_ids:
        code: CatalogAttributionCode = "PRODUCTION_SELECTIONS_EMPTY"
    elif member_count == len(production_ids):
        code = "PRODUCTION_ALL_IN_CONTEXT_CATALOG"
    elif member_count:
        code = "PRODUCTION_PARTIALLY_IN_CONTEXT_CATALOG"
    else:
        code = "PRODUCTION_OUTSIDE_CONTEXT_CATALOG"

    shadow_categories = tuple(
        catalog_by_id.get(selection.candidate_id, "unknown")
        for selection in shadow_selections
    )
    production_category_tuple = tuple(production_categories)
    comparable_categories = (
        bool(shadow_categories)
        and bool(production_category_tuple)
        and "unknown" not in shadow_categories
        and "unknown" not in production_category_tuple
    )
    category_comparison = (
        compare_ordered_values(shadow_categories, production_category_tuple)
        if comparable_categories
        else None
    )

    return SelectionAttribution(
        catalog_attribution_code=code,
        production_catalog_member_count=member_count,
        production_outside_catalog_count=outside_count,
        shadow_category_counts=_category_counts(shadow_categories),
        production_category_counts=_category_counts(production_category_tuple),
        category_sequence_matches=(
            category_comparison.exact_match if category_comparison else None
        ),
        category_comparison_code=(
            category_comparison.code if category_comparison else None
        ),
    )


def _category_counts(values: Sequence[str]) -> tuple[tuple[str, int], ...]:
    safe_values = (
        value if value in {"venue", "restaurant"} else "unknown"
        for value in values
    )
    return tuple(sorted(Counter(safe_values).items()))
