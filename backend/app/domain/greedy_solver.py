"""Deterministic and explainable greedy baseline for planning problems."""

from __future__ import annotations

from typing import Iterable, Optional

from app.domain.planning_problem import (
    CandidateScore,
    ConstraintViolation,
    GreedySelection,
    GreedySolveResult,
    PlanningCandidate,
    PlanningProblem,
    PlanningRequirement,
    ScoreComponent,
)


MISSING_REQUIRED_CANDIDATE = "MISSING_REQUIRED_CANDIDATE"
UNGROUNDED_CANDIDATE = "UNGROUNDED_CANDIDATE"
COST_UNKNOWN = "COST_UNKNOWN"
DURATION_UNKNOWN = "DURATION_UNKNOWN"
DISTANCE_UNKNOWN = "DISTANCE_UNKNOWN"
BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
TIME_WINDOW_EXCEEDED = "TIME_WINDOW_EXCEEDED"
DISTANCE_LIMIT_EXCEEDED = "DISTANCE_LIMIT_EXCEEDED"

PREFERENCE_MATCH = "PREFERENCE_MATCH"
SCENARIO_MATCH = "SCENARIO_MATCH"
DISTANCE_PROXIMITY = "DISTANCE_PROXIMITY"
DISTANCE_UNKNOWN_SOFT = "DISTANCE_UNKNOWN_SOFT"


def solve_greedy(problem: PlanningProblem) -> GreedySolveResult:
    """Select one candidate per requirement without violating hard limits.

    This is deliberately a baseline rather than a global optimizer. It never
    calls an LLM or tool, and stable candidate IDs break equal-score ties.
    """

    selections: list[GreedySelection] = []
    selected_ids: set[str] = set()
    total_cost = 0
    selected_cost_unknown = False
    total_duration = 0
    total_distance = 0
    selected_distance_unknown = False

    ordered_requirements = sorted(
        problem.requirements,
        key=lambda item: (item.order, item.requirement_id.casefold()),
    )
    for requirement in ordered_requirements:
        matching_candidates = [
            candidate
            for candidate in problem.candidates
            if candidate.candidate_id not in selected_ids
            and candidate_matches_requirement(requirement, candidate)
        ]
        if not matching_candidates:
            return _infeasible_result(
                selections=selections,
                violations=(
                    ConstraintViolation(
                        code=MISSING_REQUIRED_CANDIDATE,
                        requirement_id=requirement.requirement_id,
                        detail="no unused candidate matches the requirement",
                    ),
                ),
                total_cost=total_cost,
                selected_cost_unknown=selected_cost_unknown,
                total_duration=total_duration,
                total_distance=total_distance,
                selected_distance_unknown=selected_distance_unknown,
            )

        ranked_candidates = sorted(
            (
                (_score_candidate(problem, candidate), candidate)
                for candidate in matching_candidates
            ),
            key=lambda item: _candidate_sort_key(item[0], item[1]),
        )
        rejected: list[ConstraintViolation] = []
        chosen: Optional[tuple[CandidateScore, PlanningCandidate]] = None
        for score, candidate in ranked_candidates:
            violations = _hard_violations(
                problem=problem,
                requirement=requirement,
                candidate=candidate,
                current_cost=total_cost,
                current_duration=total_duration,
            )
            if violations:
                rejected.extend(violations)
                continue
            chosen = score, candidate
            break

        if chosen is None:
            return _infeasible_result(
                selections=selections,
                violations=_stable_unique_violations(rejected),
                total_cost=total_cost,
                selected_cost_unknown=selected_cost_unknown,
                total_duration=total_duration,
                total_distance=total_distance,
                selected_distance_unknown=selected_distance_unknown,
            )

        score, candidate = chosen
        selections.append(
            GreedySelection(
                requirement_id=requirement.requirement_id,
                candidate_id=candidate.candidate_id,
                score=score,
            )
        )
        selected_ids.add(candidate.candidate_id)
        if candidate.cost_yuan.value is None:
            selected_cost_unknown = True
        else:
            total_cost += candidate.cost_yuan.value
        total_duration += candidate.duration_minutes.value or 0
        if candidate.distance_m.value is None:
            selected_distance_unknown = True
        else:
            total_distance += candidate.distance_m.value

    return GreedySolveResult(
        status="feasible",
        selections=tuple(selections),
        violations=(),
        total_cost_yuan=None if selected_cost_unknown else total_cost,
        total_duration_minutes=total_duration,
        total_distance_m=None if selected_distance_unknown else total_distance,
    )


def candidate_matches_requirement(
    requirement: PlanningRequirement,
    candidate: PlanningCandidate,
) -> bool:
    """Return whether a candidate belongs to one hard requirement slot."""
    candidate_category = _normalize(candidate.category)
    candidate_tags = {_normalize(value) for value in candidate.tags}
    if requirement.category and _normalize(requirement.category) != candidate_category:
        return False
    if (
        requirement.required_keyword
        and _normalize(requirement.required_keyword) not in candidate_tags
    ):
        return False
    return True


def _hard_violations(
    *,
    problem: PlanningProblem,
    requirement: PlanningRequirement,
    candidate: PlanningCandidate,
    current_cost: int,
    current_duration: int,
) -> tuple[ConstraintViolation, ...]:
    violations: list[ConstraintViolation] = []

    def add(code: str, detail: str) -> None:
        violations.append(
            ConstraintViolation(
                code=code,
                requirement_id=requirement.requirement_id,
                candidate_id=candidate.candidate_id,
                detail=detail,
            )
        )

    if not candidate.grounded:
        add(UNGROUNDED_CANDIDATE, "candidate lacks accepted provider evidence")

    duration = candidate.duration_minutes.value
    if duration is None:
        add(DURATION_UNKNOWN, "duration is required by the planning window")
    elif current_duration + duration > problem.window.duration_minutes:
        add(TIME_WINDOW_EXCEEDED, "candidate exceeds the remaining time window")

    if problem.budget_limit_yuan is not None:
        cost = candidate.cost_yuan.value
        if cost is None:
            add(COST_UNKNOWN, "budget cannot be proven with unknown cost")
        elif current_cost + cost > problem.budget_limit_yuan:
            add(BUDGET_EXCEEDED, "candidate exceeds the remaining budget")

    if problem.max_distance_m is not None:
        distance = candidate.distance_m.value
        if distance is None:
            add(DISTANCE_UNKNOWN, "distance limit cannot be proven")
        elif distance > problem.max_distance_m:
            add(DISTANCE_LIMIT_EXCEEDED, "candidate is outside the distance limit")

    return tuple(violations)


def _score_candidate(
    problem: PlanningProblem,
    candidate: PlanningCandidate,
) -> CandidateScore:
    tags = {_normalize(value) for value in candidate.tags}
    preference_matches = sorted(
        value for value in problem.preferred_tags if _normalize(value) in tags
    )
    scenario_matches = sorted(
        value for value in problem.scenario_tags if _normalize(value) in tags
    )
    components: list[ScoreComponent] = []

    if preference_matches:
        value = min(len(preference_matches), 3) * 10
        components.append(
            ScoreComponent(
                code=PREFERENCE_MATCH,
                value=value,
                detail=", ".join(preference_matches),
            )
        )
    if scenario_matches:
        value = min(len(scenario_matches), 3) * 5
        components.append(
            ScoreComponent(
                code=SCENARIO_MATCH,
                value=value,
                detail=", ".join(scenario_matches),
            )
        )

    unscored_codes: tuple[str, ...] = ()
    distance = candidate.distance_m.value
    if distance is None:
        unscored_codes = (DISTANCE_UNKNOWN_SOFT,)
    else:
        proximity_score = 6 if distance <= 1000 else 3 if distance <= 3000 else 0
        components.append(
            ScoreComponent(
                code=DISTANCE_PROXIMITY,
                value=proximity_score,
                detail=f"distance_m={distance}",
            )
        )

    return CandidateScore(
        candidate_id=candidate.candidate_id,
        total=sum(component.value for component in components),
        components=tuple(components),
        unscored_codes=unscored_codes,
    )


def _candidate_sort_key(
    score: CandidateScore,
    candidate: PlanningCandidate,
) -> tuple[int, int, int, int, str]:
    unknown_last = 10**12
    return (
        -score.total,
        candidate.cost_yuan.value
        if candidate.cost_yuan.value is not None
        else unknown_last,
        candidate.duration_minutes.value
        if candidate.duration_minutes.value is not None
        else unknown_last,
        candidate.distance_m.value
        if candidate.distance_m.value is not None
        else unknown_last,
        candidate.candidate_id.casefold(),
    )


def _stable_unique_violations(
    violations: Iterable[ConstraintViolation],
) -> tuple[ConstraintViolation, ...]:
    unique: dict[tuple[str, str, str], ConstraintViolation] = {}
    for violation in violations:
        key = (
            violation.code,
            violation.requirement_id,
            violation.candidate_id or "",
        )
        unique.setdefault(key, violation)
    return tuple(
        unique[key]
        for key in sorted(unique, key=lambda item: (item[1], item[2], item[0]))
    )


def _infeasible_result(
    *,
    selections: list[GreedySelection],
    violations: tuple[ConstraintViolation, ...],
    total_cost: int,
    selected_cost_unknown: bool,
    total_duration: int,
    total_distance: int,
    selected_distance_unknown: bool,
) -> GreedySolveResult:
    return GreedySolveResult(
        status="infeasible",
        selections=tuple(selections),
        violations=violations,
        total_cost_yuan=None if selected_cost_unknown else total_cost,
        total_duration_minutes=total_duration,
        total_distance_m=None if selected_distance_unknown else total_distance,
    )


def _normalize(value: str) -> str:
    return "".join(str(value or "").casefold().split())
