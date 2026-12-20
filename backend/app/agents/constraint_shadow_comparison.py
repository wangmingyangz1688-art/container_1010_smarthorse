"""Deterministic, identity-free diagnostics for shadow selection differences."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Literal, Optional, Sequence


SHADOW_POLICY_VERSION = "fast-shadow-v2"

SelectionComparisonCode = Literal[
    "EXACT_MATCH",
    "SAME_SELECTION_DIFFERENT_ORDER",
    "SHADOW_SUBSEQUENCE_OF_PRODUCTION",
    "PRODUCTION_SUBSEQUENCE_OF_SHADOW",
    "PARTIAL_OVERLAP",
    "DISJOINT_SELECTIONS",
    "NOT_COMPARABLE",
]


@dataclass(frozen=True, slots=True)
class SelectionComparison:
    """Safe comparison result; candidate identities never leave the caller."""

    code: SelectionComparisonCode
    shadow_selection_count: int
    production_selection_count: int
    overlap_count: int
    exact_match: Optional[bool]


def compare_selection_ids(
    shadow_ids: Sequence[str],
    production_ids: Sequence[str],
) -> SelectionComparison:
    """Classify two ordered selections without retaining either identity list."""

    return compare_ordered_values(shadow_ids, production_ids)


def compare_ordered_values(
    shadow_values: Sequence[str],
    production_values: Sequence[str],
) -> SelectionComparison:
    """Classify safe ordered values using the selection relationship model."""

    shadow = tuple(shadow_values)
    production = tuple(production_values)
    overlap_count = sum((Counter(shadow) & Counter(production)).values())

    if not shadow or not production:
        return _result(
            "NOT_COMPARABLE",
            shadow,
            production,
            overlap_count,
            exact_match=None,
        )
    if shadow == production:
        return _result(
            "EXACT_MATCH",
            shadow,
            production,
            overlap_count,
            exact_match=True,
        )
    if Counter(shadow) == Counter(production):
        code: SelectionComparisonCode = "SAME_SELECTION_DIFFERENT_ORDER"
    elif _is_subsequence(shadow, production):
        code = "SHADOW_SUBSEQUENCE_OF_PRODUCTION"
    elif _is_subsequence(production, shadow):
        code = "PRODUCTION_SUBSEQUENCE_OF_SHADOW"
    elif overlap_count:
        code = "PARTIAL_OVERLAP"
    else:
        code = "DISJOINT_SELECTIONS"
    return _result(
        code,
        shadow,
        production,
        overlap_count,
        exact_match=False,
    )


def _result(
    code: SelectionComparisonCode,
    shadow: tuple[str, ...],
    production: tuple[str, ...],
    overlap_count: int,
    *,
    exact_match: Optional[bool],
) -> SelectionComparison:
    return SelectionComparison(
        code=code,
        shadow_selection_count=len(shadow),
        production_selection_count=len(production),
        overlap_count=overlap_count,
        exact_match=exact_match,
    )


def _is_subsequence(
    candidate: tuple[str, ...],
    sequence: tuple[str, ...],
) -> bool:
    iterator = iter(sequence)
    return all(any(value == current for current in iterator) for value in candidate)
