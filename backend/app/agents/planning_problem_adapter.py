"""Pure adapters from Planner evidence to the shared planning domain contract."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Iterable, Optional

from app.domain.place_evidence import (
    is_specific_place_name,
    place_coordinates_valid,
    place_distance_m,
    place_fields_match_keyword,
)
from app.domain.greedy_solver import candidate_matches_requirement
from app.domain.planning_problem import (
    CoordinateSource,
    MeasuredInt,
    MeasurementSource,
    PlanningCandidate,
    PlanningLocation,
    PlanningProblem,
    PlanningRequirement,
    PlanningWindow,
)

from .run_state import (
    CandidateAdmissionSummary,
    IntentArtifacts,
    PlanningContextArtifacts,
    PreparedPlanningInput,
    RequirementAdmissionSummary,
)
from .planner_poi_rules import (
    hard_requirement_keyword_aliases,
    hard_trip_item_covers_keyword,
)


DEFAULT_FAST_REQUIREMENTS_APPLIED = "DEFAULT_FAST_REQUIREMENTS_APPLIED"
DEFAULT_AGENT_REQUIREMENTS_APPLIED = "DEFAULT_AGENT_REQUIREMENTS_APPLIED"
UNORDERED_HARD_REQUIREMENTS_APPENDED = "UNORDERED_HARD_REQUIREMENTS_APPENDED"
FIXED_COST_ESTIMATES_APPLIED = "FIXED_COST_ESTIMATES_APPLIED"
FIXED_DURATION_ESTIMATES_APPLIED = "FIXED_DURATION_ESTIMATES_APPLIED"
STRAIGHT_LINE_DISTANCE_ESTIMATES_APPLIED = (
    "STRAIGHT_LINE_DISTANCE_ESTIMATES_APPLIED"
)
DISTANCE_UNAVAILABLE = "DISTANCE_UNAVAILABLE"
NO_NUMERIC_DISTANCE_LIMIT = "NO_NUMERIC_DISTANCE_LIMIT"
DERIVED_CANDIDATE_ID = "DERIVED_CANDIDATE_ID"
DUPLICATE_CANDIDATE_ID_SKIPPED = "DUPLICATE_CANDIDATE_ID_SKIPPED"
EVALUATION_REPLAY_ID_USED = "EVALUATION_REPLAY_ID_USED"


@dataclass(frozen=True, slots=True)
class PlanningProblemAdaptation:
    """Adapted problem plus stable disclosures about lossy field mapping."""

    problem: PlanningProblem
    mapping_issue_codes: tuple[str, ...]
    candidate_admission: tuple[CandidateAdmissionSummary, ...] = ()
    requirement_admission: tuple[RequirementAdmissionSummary, ...] = ()


def adapt_fast_context_to_problem(
    *,
    prepared: PreparedPlanningInput,
    intent_artifacts: IntentArtifacts,
    context_artifacts: PlanningContextArtifacts,
    request: dict[str, Any],
) -> PlanningProblemAdaptation:
    """Map one fast request without mutating Planner-owned dictionaries."""

    return _adapt_context_to_problem(
        prepared=prepared,
        intent_artifacts=intent_artifacts,
        context_artifacts=context_artifacts,
        request=request,
        default_requirements_issue_code=DEFAULT_FAST_REQUIREMENTS_APPLIED,
    )


def adapt_agent_context_to_problem(
    *,
    prepared: PreparedPlanningInput,
    intent_artifacts: IntentArtifacts,
    context_artifacts: PlanningContextArtifacts,
    request: dict[str, Any],
) -> PlanningProblemAdaptation:
    """Map same-call Agent tool evidence without reading Agent prose or final POIs."""

    return _adapt_context_to_problem(
        prepared=prepared,
        intent_artifacts=intent_artifacts,
        context_artifacts=context_artifacts,
        request=request,
        default_requirements_issue_code=DEFAULT_AGENT_REQUIREMENTS_APPLIED,
    )


def _adapt_context_to_problem(
    *,
    prepared: PreparedPlanningInput,
    intent_artifacts: IntentArtifacts,
    context_artifacts: PlanningContextArtifacts,
    request: dict[str, Any],
    default_requirements_issue_code: str,
) -> PlanningProblemAdaptation:
    parsed_intent = intent_artifacts.parsed_intent
    requirements, requirement_issues = _requirements(
        parsed_intent,
        default_requirements_issue_code=default_requirements_issue_code,
    )
    preferred_tags = _unique_texts(
        parsed_intent.get("preferred_activities", []),
        parsed_intent.get("dining_preferences", []),
        intent_artifacts.memory_context.get("stable_preferences", []),
    )
    scenario_tags = _unique_texts(
        intent_artifacts.scenario.get("prefer", []),
        intent_artifacts.memory_context.get("scenario_preferences", []),
    )
    evidence_keywords = _unique_texts(
        (item.required_keyword for item in requirements),
        preferred_tags,
        scenario_tags,
    )

    candidates, candidate_issues, candidate_admission = _candidates(
        context_artifacts.poi_candidates,
        parsed_intent=parsed_intent,
        home_location=prepared.home_location,
        evidence_keywords=evidence_keywords,
    )
    start_minute = _start_minute(prepared.start_time)
    budget_limit = request.get("budget_limit")
    if budget_limit is not None:
        budget_limit = max(int(budget_limit), 0)

    issues = _unique_texts(
        requirement_issues,
        candidate_issues,
        (
            FIXED_COST_ESTIMATES_APPLIED,
            FIXED_DURATION_ESTIMATES_APPLIED,
            NO_NUMERIC_DISTANCE_LIMIT,
        ),
    )
    problem = PlanningProblem(
            window=PlanningWindow(
                start_minute=start_minute,
                end_minute=start_minute + prepared.duration_hours * 60,
            ),
            requirements=requirements,
            candidates=candidates,
            origin_location=_planning_location(
                prepared.home_location,
                source=CoordinateSource.REQUEST_FACT,
            ),
            budget_limit_yuan=budget_limit,
            max_distance_m=None,
            preferred_tags=preferred_tags,
            scenario_tags=scenario_tags,
        )
    return PlanningProblemAdaptation(
        problem=problem,
        mapping_issue_codes=issues,
        candidate_admission=candidate_admission,
        requirement_admission=_requirement_admission(problem),
    )


def production_candidate_ids(plan: dict[str, Any]) -> tuple[str, ...]:
    """Read only provider IDs already present in the production timeline."""

    return tuple(
        candidate_id
        for candidate_id, _category in production_candidate_selections(plan)
    )


def production_candidate_selections(
    plan: dict[str, Any],
) -> tuple[tuple[str, str], ...]:
    """Read normalized production IDs and identity-free timeline categories."""

    result: list[tuple[str, str]] = []
    for item in plan.get("timeline", []) or []:
        if not isinstance(item, dict):
            continue
        provider_id = str(item.get("poi_id") or "").strip()
        if provider_id:
            activity_type = str(item.get("activity_type") or "").strip()
            if activity_type == "eat":
                category = "restaurant"
            elif activity_type and activity_type != "transport":
                category = "venue"
            else:
                category = "unknown"
            result.append((_provider_candidate_id(provider_id), category))
    return tuple(result)


def _requirements(
    parsed_intent: dict[str, Any],
    *,
    default_requirements_issue_code: str = DEFAULT_FAST_REQUIREMENTS_APPLIED,
) -> tuple[tuple[PlanningRequirement, ...], tuple[str, ...]]:
    raw_requirements: list[tuple[str, str]] = []
    for item in parsed_intent.get("hard_trip_items", []) or []:
        if not isinstance(item, dict):
            continue
        category = str(item.get("kind") or "").strip()
        keyword = str(item.get("keyword") or "").strip()
        if category in ("venue", "restaurant"):
            raw_requirements.append((category, keyword))

    appended = False
    for category, field_name in (
        ("venue", "hard_activity_keywords"),
        ("restaurant", "hard_food_keywords"),
    ):
        for raw_keyword in parsed_intent.get(field_name, []) or []:
            keyword = str(raw_keyword or "").strip()
            if not keyword or any(
                existing_category == category
                and hard_trip_item_covers_keyword(
                    category=category,
                    trip_keyword=existing_keyword,
                    keyword=keyword,
                )
                for existing_category, existing_keyword in raw_requirements
            ):
                continue

            generic_index = next(
                (
                    index
                    for index, (existing_category, existing_keyword)
                    in enumerate(raw_requirements)
                    if existing_category == category and not existing_keyword
                ),
                None,
            )
            if generic_index is not None:
                raw_requirements[generic_index] = (category, keyword)
            else:
                raw_requirements.append((category, keyword))
                appended = True

    issues: list[str] = []
    if not raw_requirements:
        raw_requirements = [("venue", ""), ("restaurant", "")]
        issues.append(default_requirements_issue_code)
    elif appended:
        issues.append(UNORDERED_HARD_REQUIREMENTS_APPENDED)

    requirements = tuple(
        PlanningRequirement(
            requirement_id=f"requirement:{index:03d}:{category}",
            order=index,
            category=category,
            required_keyword=keyword,
        )
        for index, (category, keyword) in enumerate(raw_requirements)
    )
    return requirements, tuple(issues)


def _candidates(
    poi_candidates: dict[str, list[dict[str, Any]]],
    *,
    parsed_intent: dict[str, Any],
    home_location: Optional[dict[str, Any]],
    evidence_keywords: tuple[str, ...],
) -> tuple[
    tuple[PlanningCandidate, ...],
    tuple[str, ...],
    tuple[CandidateAdmissionSummary, ...],
]:
    group_size = max(int(parsed_intent.get("group_size", 2) or 2), 1)
    candidates: list[PlanningCandidate] = []
    issues: list[str] = []
    seen_ids: set[str] = set()
    origin = _coordinates(home_location)
    admission_counts = {
        category: {
            "candidate_count": 0,
            "grounded_count": 0,
            "missing_provider_id_count": 0,
            "generic_name_count": 0,
            "invalid_coordinates_count": 0,
        }
        for category in ("venue", "restaurant")
    }

    for category, collection_name in (
        ("venue", "venues"),
        ("restaurant", "restaurants"),
    ):
        for raw_candidate in poi_candidates.get(collection_name, []) or []:
            if not isinstance(raw_candidate, dict):
                continue
            provider_id = str(raw_candidate.get("id") or "").strip()
            if provider_id:
                candidate_id = _provider_candidate_id(provider_id)
                if candidate_id.startswith("replay:"):
                    issues.append(EVALUATION_REPLAY_ID_USED)
            else:
                candidate_id = _derived_candidate_id(category, raw_candidate)
                issues.append(DERIVED_CANDIDATE_ID)
            if candidate_id in seen_ids:
                issues.append(DUPLICATE_CANDIDATE_ID_SKIPPED)
                continue
            seen_ids.add(candidate_id)

            name = str(raw_candidate.get("name") or "").strip()
            poi_type = str(raw_candidate.get("type") or "").strip()
            address = str(raw_candidate.get("address") or "").strip()
            coordinates = _coordinates(raw_candidate.get("location"))
            grounded = bool(
                provider_id
                and is_specific_place_name(name)
                and coordinates is not None
            )
            counts = admission_counts[category]
            counts["candidate_count"] += 1
            counts["grounded_count"] += int(grounded)
            counts["missing_provider_id_count"] += int(not provider_id)
            counts["generic_name_count"] += int(
                not is_specific_place_name(name)
            )
            counts["invalid_coordinates_count"] += int(
                coordinates is None
            )
            tags = [category]
            for keyword in evidence_keywords:
                if _fields_match_adapter_keyword(
                    name=name,
                    poi_type=poi_type,
                    address=address,
                    keyword=keyword,
                ):
                    tags.append(keyword)

            if category == "restaurant":
                cost = 90 * group_size
                duration = 75
            else:
                cost = 60 * group_size
                duration = 90
            if origin is not None and coordinates is not None:
                distance = MeasuredInt(
                    value=place_distance_m(*origin, *coordinates),
                    source=MeasurementSource.DETERMINISTIC_ESTIMATE,
                )
                issues.append(STRAIGHT_LINE_DISTANCE_ESTIMATES_APPLIED)
            else:
                distance = MeasuredInt()
                issues.append(DISTANCE_UNAVAILABLE)

            candidates.append(
                PlanningCandidate(
                    candidate_id=candidate_id,
                    category=category,
                    tags=_unique_texts(tags),
                    grounded=grounded,
                    location=(
                        PlanningLocation(
                            longitude=coordinates[0],
                            latitude=coordinates[1],
                            source=(
                                CoordinateSource.EVALUATION_REPLAY
                                if candidate_id.startswith("replay:")
                                else CoordinateSource.PROVIDER_FACT
                            ),
                        )
                        if coordinates is not None
                        else None
                    ),
                    cost_yuan=MeasuredInt(
                        value=cost,
                        source=MeasurementSource.DETERMINISTIC_ESTIMATE,
                    ),
                    duration_minutes=MeasuredInt(
                        value=duration,
                        source=MeasurementSource.DETERMINISTIC_ESTIMATE,
                    ),
                    distance_m=distance,
                )
            )
    summaries = tuple(
        CandidateAdmissionSummary(category=category, **admission_counts[category])
        for category in ("venue", "restaurant")
    )
    return tuple(candidates), _unique_texts(issues), summaries


def _requirement_admission(
    problem: PlanningProblem,
) -> tuple[RequirementAdmissionSummary, ...]:
    summaries: list[RequirementAdmissionSummary] = []
    for requirement in sorted(
        problem.requirements,
        key=lambda item: (item.order, item.requirement_id.casefold()),
    ):
        matching = tuple(
            candidate
            for candidate in problem.candidates
            if candidate_matches_requirement(requirement, candidate)
        )
        summaries.append(
            RequirementAdmissionSummary(
                order=requirement.order,
                category=requirement.category,
                matching_candidate_count=len(matching),
                grounded_matching_candidate_count=sum(
                    candidate.grounded for candidate in matching
                ),
            )
        )
    return tuple(summaries)


def _provider_candidate_id(provider_id: str) -> str:
    """Normalize live and fixed-replay IDs without conflating provenance."""

    if provider_id.startswith(("amap:", "replay:")):
        return provider_id
    return f"amap:{provider_id}"


def _start_minute(start_time: str) -> int:
    hours, minutes = [int(value) for value in start_time.split(":", 1)]
    if not 0 <= hours <= 23 or not 0 <= minutes <= 59:
        raise ValueError("start_time must be HH:MM")
    return hours * 60 + minutes


def _coordinates(value: Any) -> Optional[tuple[float, float]]:
    if not isinstance(value, dict):
        return None
    try:
        longitude = float(value.get("longitude", value.get("lng", 0)) or 0)
        latitude = float(value.get("latitude", value.get("lat", 0)) or 0)
    except (TypeError, ValueError):
        return None
    if not place_coordinates_valid(longitude, latitude):
        return None
    return longitude, latitude


def _planning_location(
    value: Any,
    *,
    source: CoordinateSource,
) -> Optional[PlanningLocation]:
    coordinates = _coordinates(value)
    if coordinates is None:
        return None
    return PlanningLocation(
        longitude=coordinates[0],
        latitude=coordinates[1],
        source=source,
    )


def _derived_candidate_id(category: str, candidate: dict[str, Any]) -> str:
    location = candidate.get("location") if isinstance(
        candidate.get("location"), dict
    ) else {}
    identity = "\x1f".join(
        [
            category,
            str(candidate.get("name") or "").strip(),
            str(candidate.get("address") or "").strip(),
            str(location.get("longitude", location.get("lng", ""))),
            str(location.get("latitude", location.get("lat", ""))),
        ]
    )
    digest = sha256(identity.encode("utf-8")).hexdigest()[:20]
    return f"derived:{digest}"


def _fields_match_adapter_keyword(
    *,
    name: str,
    poi_type: str,
    address: str,
    keyword: str,
) -> bool:
    return any(
        place_fields_match_keyword(
            name=name,
            poi_type=poi_type,
            address=address,
            required_keyword=alias,
        )
        for alias in _adapter_aliases(keyword)
    )


def _adapter_aliases(keyword: str) -> set[str]:
    return hard_requirement_keyword_aliases(keyword)


def _unique_texts(*collections: Iterable[Any]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for collection in collections:
        for raw_value in collection or ():
            value = str(raw_value or "").strip()
            normalized = "".join(value.casefold().split())
            if value and normalized not in seen:
                seen.add(normalized)
                result.append(value)
    return tuple(result)
