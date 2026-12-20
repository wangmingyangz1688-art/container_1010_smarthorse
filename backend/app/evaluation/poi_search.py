"""Deterministic fixture-backed POI search for evaluations."""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from .models import EvalFixture, ExecutionMode


def replay_candidate_id(
    fixture_id: str,
    group: str,
    index: int,
) -> str:
    """Return the stable identity for one candidate recorded in a fixture."""

    return f"replay:{fixture_id}:{group}:{index}"


def materialize_replay_context(
    fixture: EvalFixture,
    mode: ExecutionMode,
) -> dict | None:
    """Copy one fixture context and materialize structured replay evidence."""

    context = fixture.contexts.get(mode)
    if context is None:
        return None

    payload = context.model_dump(mode="python")
    if mode == "agent" and not payload.get("poi_candidates"):
        fast_context = fixture.contexts.get("fast")
        if fast_context is not None:
            fast_payload = fast_context.model_dump(mode="python")
            payload["poi_candidates"] = deepcopy(
                fast_payload.get("poi_candidates", {})
            )
    _materialize_replay_candidate_ids(fixture.fixture_id, payload)
    if mode == "agent":
        candidates = payload.get("poi_candidates")
        has_catalog = isinstance(candidates, dict)
        payload["poi_candidate_evidence"] = {
            "status": "AVAILABLE" if has_catalog else "UNAVAILABLE",
            "source": "fixed_replay_catalog",
        }
    return payload


def _materialize_replay_candidate_ids(
    fixture_id: str,
    context: dict,
) -> None:
    poi_candidates = context.get("poi_candidates")
    if not isinstance(poi_candidates, dict):
        return

    for group in ("venues", "restaurants"):
        candidates = poi_candidates.get(group, [])
        if not isinstance(candidates, list):
            continue
        for index, candidate in enumerate(candidates):
            if not isinstance(candidate, dict):
                continue
            if not str(candidate.get("id") or "").strip():
                candidate["id"] = replay_candidate_id(
                    fixture_id,
                    group,
                    index,
                )


def build_poi_catalog(fixture: EvalFixture) -> list[dict]:
    context = fixture.contexts.get("fast")
    if context is None:
        context = next(iter(fixture.contexts.values()), None)
    if context is None:
        return []

    context_payload = context.model_dump(mode="python")
    _materialize_replay_candidate_ids(fixture.fixture_id, context_payload)

    catalog: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for group in ("venues", "restaurants"):
        for index, candidate in enumerate(
            context_payload.get("poi_candidates", {}).get(group, [])
        ):
            key = (str(candidate.get("name", "")), str(candidate.get("address", "")))
            if key in seen:
                continue
            seen.add(key)
            record = deepcopy(candidate)
            record.setdefault(
                "id",
                replay_candidate_id(fixture.fixture_id, group, index),
            )
            catalog.append(record)
    return catalog


def normalize_query(fixture: EvalFixture, keywords: str, city: str) -> str:
    query = str(keywords or "").strip().lower()
    scope_tokens = {
        str(city or "").strip(),
        fixture.search_scope.city.strip(),
        fixture.search_scope.district.strip(),
    }
    for token in sorted((item for item in scope_tokens if item), key=len, reverse=True):
        query = query.replace(token.lower(), "")
        if not token.endswith("市"):
            query = query.replace(f"{token}市".lower(), "")
    return re.sub(r"[\s,，。;；:：()（）\-]+", "", query)


def _normalized_text(value: Any) -> str:
    return re.sub(r"[\s,，。;；:：()（）\-]+", "", str(value or "").lower())


def _candidate_score(candidate: dict, query: str) -> int:
    if not query:
        return 0

    name = _normalized_text(candidate.get("name"))
    if query == name:
        return 100
    if query in name or name in query:
        return 90

    aliases = [
        candidate.get("keyword"),
        candidate.get("type"),
        candidate.get("category"),
        *(candidate.get("aliases") or []),
    ]
    score = 0
    for raw_alias in aliases:
        alias = _normalized_text(raw_alias)
        if not alias:
            continue
        if query == alias:
            score = max(score, 80)
        elif alias in query or query in alias:
            score = max(score, 70)

    address = _normalized_text(candidate.get("address"))
    if query and query in address:
        score = max(score, 50)
    return score


def search_poi_catalog(
    fixture: EvalFixture,
    catalog: list[dict],
    *,
    keywords: str,
    city: str,
    citylimit: bool,
    offset: int,
    location: Any,
    radius: int,
) -> tuple[str, list[dict]]:
    scope_city = fixture.search_scope.city.strip()
    if citylimit and scope_city and city.strip() and city.strip() != scope_city:
        return normalize_query(fixture, keywords, city), []

    query = normalize_query(fixture, keywords, city)
    matches: list[tuple[int, float, str, dict]] = []
    for candidate in catalog:
        if location is not None:
            distance = candidate.get("distance")
            if isinstance(distance, (int, float)) and distance > radius:
                continue
        score = _candidate_score(candidate, query)
        if score <= 0:
            continue
        distance_value = candidate.get("distance")
        distance = float(distance_value) if isinstance(distance_value, (int, float)) else float("inf")
        matches.append((score, distance, str(candidate.get("name", "")), candidate))

    matches.sort(key=lambda item: (-item[0], item[1], item[2]))
    limit = max(0, int(offset))
    return query, [deepcopy(item[3]) for item in matches[:limit]]
