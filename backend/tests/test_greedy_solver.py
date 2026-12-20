import unittest

from app.domain.greedy_solver import (
    BUDGET_EXCEEDED,
    COST_UNKNOWN,
    DISTANCE_LIMIT_EXCEEDED,
    DISTANCE_UNKNOWN,
    DISTANCE_UNKNOWN_SOFT,
    DURATION_UNKNOWN,
    MISSING_REQUIRED_CANDIDATE,
    PREFERENCE_MATCH,
    TIME_WINDOW_EXCEEDED,
    UNGROUNDED_CANDIDATE,
    solve_greedy,
)
from app.domain.planning_problem import (
    MeasuredInt,
    MeasurementSource,
    PlanningCandidate,
    PlanningProblem,
    PlanningRequirement,
    PlanningWindow,
)


def _known(value, source=MeasurementSource.DETERMINISTIC_ESTIMATE):
    return MeasuredInt(value=value, source=source)


def _candidate(candidate_id, **overrides):
    values = {
        "candidate_id": candidate_id,
        "category": "activity",
        "tags": ("电影",),
        "grounded": True,
        "cost_yuan": _known(80),
        "duration_minutes": _known(90),
        "distance_m": _known(1500, MeasurementSource.PROVIDER_FACT),
    }
    values.update(overrides)
    return PlanningCandidate(**values)


def _requirement(
    requirement_id="play",
    order=0,
    category="activity",
    keyword="电影",
):
    return PlanningRequirement(
        requirement_id=requirement_id,
        order=order,
        category=category,
        required_keyword=keyword,
    )


def _problem(candidates, **overrides):
    values = {
        "window": PlanningWindow(start_minute=600, end_minute=900),
        "requirements": (_requirement(),),
        "candidates": tuple(candidates),
        "budget_limit_yuan": 200,
        "max_distance_m": 5000,
    }
    values.update(overrides)
    return PlanningProblem(**values)


def _violation_codes(result):
    return [item.code for item in result.violations]


class GreedySolverTests(unittest.TestCase):
    def test_selects_soft_preference_and_explains_score(self):
        preferred = _candidate("preferred", tags=("电影", "安静", "约会"))
        ordinary = _candidate("ordinary")
        result = solve_greedy(
            _problem(
                [ordinary, preferred],
                preferred_tags=("安静",),
                scenario_tags=("约会",),
            )
        )

        self.assertEqual(result.status, "feasible")
        self.assertEqual(result.selections[0].candidate_id, "preferred")
        self.assertEqual(result.total_cost_yuan, 80)
        self.assertEqual(result.total_duration_minutes, 90)
        self.assertIn(
            PREFERENCE_MATCH,
            [item.code for item in result.selections[0].score.components],
        )

    def test_budget_is_a_hard_filter_before_soft_preference(self):
        expensive = _candidate(
            "expensive",
            tags=("电影", "安静"),
            cost_yuan=_known(220),
        )
        affordable = _candidate("affordable", cost_yuan=_known(100))
        result = solve_greedy(
            _problem(
                [expensive, affordable],
                preferred_tags=("安静",),
                budget_limit_yuan=150,
            )
        )

        self.assertEqual(result.status, "feasible")
        self.assertEqual(result.selections[0].candidate_id, "affordable")

    def test_unknown_cost_is_not_treated_as_zero_under_budget(self):
        result = solve_greedy(
            _problem(
                [_candidate("unknown", cost_yuan=MeasuredInt())],
                budget_limit_yuan=100,
            )
        )

        self.assertEqual(result.status, "infeasible")
        self.assertEqual(_violation_codes(result), [COST_UNKNOWN])

    def test_unknown_duration_and_time_overflow_are_explained(self):
        unknown = solve_greedy(
            _problem(
                [_candidate("unknown", duration_minutes=MeasuredInt())],
            )
        )
        overflow = solve_greedy(
            _problem(
                [_candidate("long", duration_minutes=_known(301))],
            )
        )

        self.assertEqual(_violation_codes(unknown), [DURATION_UNKNOWN])
        self.assertEqual(_violation_codes(overflow), [TIME_WINDOW_EXCEEDED])

    def test_distance_limit_rejects_unknown_and_outside_candidates(self):
        result = solve_greedy(
            _problem(
                [
                    _candidate("unknown", distance_m=MeasuredInt()),
                    _candidate("outside", distance_m=_known(6000)),
                ],
                max_distance_m=5000,
            )
        )

        self.assertEqual(result.status, "infeasible")
        self.assertEqual(
            set(_violation_codes(result)),
            {DISTANCE_UNKNOWN, DISTANCE_LIMIT_EXCEEDED},
        )

    def test_ungrounded_candidate_cannot_win_with_a_high_soft_score(self):
        ungrounded = _candidate(
            "ungrounded",
            tags=("电影", "安静"),
            grounded=False,
        )
        grounded = _candidate("grounded")
        result = solve_greedy(
            _problem(
                [ungrounded, grounded],
                preferred_tags=("安静",),
            )
        )

        self.assertEqual(result.selections[0].candidate_id, "grounded")

        failed = solve_greedy(_problem([ungrounded]))
        self.assertEqual(_violation_codes(failed), [UNGROUNDED_CANDIDATE])

    def test_missing_required_candidate_has_stable_reason(self):
        result = solve_greedy(
            _problem([_candidate("movie")], requirements=(_requirement(keyword="火锅"),))
        )

        self.assertEqual(result.status, "infeasible")
        self.assertEqual(_violation_codes(result), [MISSING_REQUIRED_CANDIDATE])
        self.assertIsNone(result.violations[0].candidate_id)

    def test_requirements_are_solved_by_explicit_order(self):
        eat_requirement = _requirement(
            requirement_id="eat",
            order=1,
            category="restaurant",
            keyword="火锅",
        )
        play_requirement = _requirement(order=0)
        restaurant = _candidate(
            "restaurant",
            category="restaurant",
            tags=("火锅",),
            cost_yuan=_known(120),
            duration_minutes=_known(60),
        )
        result = solve_greedy(
            _problem(
                [restaurant, _candidate("cinema")],
                requirements=(eat_requirement, play_requirement),
                budget_limit_yuan=250,
            )
        )

        self.assertEqual(
            [item.requirement_id for item in result.selections],
            ["play", "eat"],
        )
        self.assertEqual(result.total_cost_yuan, 200)
        self.assertEqual(result.total_duration_minutes, 150)

    def test_equal_scores_use_stable_candidate_id_not_input_order(self):
        alpha = _candidate("alpha")
        beta = _candidate("beta")

        first = solve_greedy(_problem([beta, alpha]))
        second = solve_greedy(_problem([alpha, beta]))

        self.assertEqual(first, second)
        self.assertEqual(first.selections[0].candidate_id, "alpha")

    def test_multiple_hard_failures_are_stable_and_candidate_specific(self):
        result = solve_greedy(
            _problem(
                [
                    _candidate(
                        "broken",
                        grounded=False,
                        cost_yuan=MeasuredInt(),
                        duration_minutes=MeasuredInt(),
                        distance_m=MeasuredInt(),
                    )
                ]
            )
        )

        self.assertEqual(
            set(_violation_codes(result)),
            {
                UNGROUNDED_CANDIDATE,
                COST_UNKNOWN,
                DURATION_UNKNOWN,
                DISTANCE_UNKNOWN,
            },
        )
        self.assertTrue(
            all(item.candidate_id == "broken" for item in result.violations)
        )

    def test_unknown_soft_distance_is_disclosed_when_no_limit_exists(self):
        result = solve_greedy(
            _problem(
                [_candidate("unknown-distance", distance_m=MeasuredInt())],
                max_distance_m=None,
            )
        )

        self.assertEqual(result.status, "feasible")
        self.assertIsNone(result.total_distance_m)
        self.assertEqual(
            result.selections[0].score.unscored_codes,
            (DISTANCE_UNKNOWN_SOFT,),
        )

    def test_solver_is_repeatable_and_does_not_mutate_problem(self):
        problem = _problem([_candidate("stable")])
        before = problem.model_dump(mode="json")

        first = solve_greedy(problem)
        second = solve_greedy(problem)

        self.assertEqual(first, second)
        self.assertEqual(problem.model_dump(mode="json"), before)

    def test_partial_result_never_claims_unselected_cost_or_time(self):
        eat_requirement = _requirement(
            requirement_id="eat",
            order=1,
            category="restaurant",
            keyword="火锅",
        )
        result = solve_greedy(
            _problem(
                [_candidate("cinema")],
                requirements=(_requirement(order=0), eat_requirement),
            )
        )

        self.assertEqual(result.status, "infeasible")
        self.assertEqual(len(result.selections), 1)
        self.assertEqual(result.total_cost_yuan, 80)
        self.assertEqual(result.total_duration_minutes, 90)
        self.assertEqual(_violation_codes(result), [MISSING_REQUIRED_CANDIDATE])

    def test_budget_exhaustion_after_first_selection_is_explicit(self):
        eat_requirement = _requirement(
            requirement_id="eat",
            order=1,
            category="restaurant",
            keyword="火锅",
        )
        restaurant = _candidate(
            "restaurant",
            category="restaurant",
            tags=("火锅",),
            cost_yuan=_known(150),
        )
        result = solve_greedy(
            _problem(
                [_candidate("cinema", cost_yuan=_known(80)), restaurant],
                requirements=(_requirement(order=0), eat_requirement),
                budget_limit_yuan=200,
            )
        )

        self.assertEqual(result.status, "infeasible")
        self.assertEqual(_violation_codes(result), [BUDGET_EXCEEDED])


if __name__ == "__main__":
    unittest.main()
