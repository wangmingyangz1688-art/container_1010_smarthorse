import unittest

from app.agents.planning_problem_adapter import (
    DEFAULT_AGENT_REQUIREMENTS_APPLIED,
    DEFAULT_FAST_REQUIREMENTS_APPLIED,
    DERIVED_CANDIDATE_ID,
    DISTANCE_UNAVAILABLE,
    EVALUATION_REPLAY_ID_USED,
    FIXED_COST_ESTIMATES_APPLIED,
    NO_NUMERIC_DISTANCE_LIMIT,
    STRAIGHT_LINE_DISTANCE_ESTIMATES_APPLIED,
    UNORDERED_HARD_REQUIREMENTS_APPENDED,
    adapt_agent_context_to_problem,
    adapt_fast_context_to_problem,
    production_candidate_ids,
    production_candidate_selections,
)
from app.agents.run_state import (
    IntentArtifacts,
    PlanningContextArtifacts,
    PreparedPlanningInput,
)
from app.domain.greedy_solver import MISSING_REQUIRED_CANDIDATE, solve_greedy
from app.domain.planning_problem import CoordinateSource, MeasurementSource


def _prepared(*, home_location=None):
    return PreparedPlanningInput(
        safe_message="用户请求",
        city="北京",
        district="朝阳区",
        date="2026-08-08",
        start_time="14:30",
        duration_hours=4,
        group_type_hint="friends",
        group_info_hint={},
        planning_mode="nearby_quick",
        execution_mode="fast",
        home_location=home_location,
        user_id="test-user",
        location_resolved={"source": "manual_city"},
        time_intent={"source": "request"},
    )


def _context(*, venues=None, restaurants=None):
    return PlanningContextArtifacts(
        venue_results="venues",
        restaurant_results="restaurants",
        weather_response="sunny",
        availability_info={},
        poi_candidates={
            "venues": venues or [],
            "restaurants": restaurants or [],
        },
        fast_candidate_quality={},
    )


def _candidate(
    candidate_id,
    name,
    poi_type,
    *,
    longitude=116.40,
    latitude=39.90,
    keyword="搜索词不得作证",
):
    return {
        "id": candidate_id,
        "name": name,
        "type": poi_type,
        "address": "北京市朝阳区测试路1号",
        "location": {"longitude": longitude, "latitude": latitude},
        "keyword": keyword,
    }


class PlanningProblemAdapterTests(unittest.TestCase):
    def test_agent_adapter_uses_shared_contract_and_mode_disclosure(self):
        prepared = _prepared()
        prepared.execution_mode = "agent"
        adaptation = adapt_agent_context_to_problem(
            prepared=prepared,
            intent_artifacts=IntentArtifacts({}, {}, {}),
            context_artifacts=_context(),
            request={},
        )

        self.assertEqual(len(adaptation.problem.requirements), 2)
        self.assertIn(
            DEFAULT_AGENT_REQUIREMENTS_APPLIED,
            adaptation.mapping_issue_codes,
        )

    def test_explicit_trip_order_is_preserved_and_remaining_hard_rules_append(self):
        intent = IntentArtifacts(
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "restaurant", "keyword": "火锅"},
                    {"kind": "venue", "keyword": "棋牌室"},
                ],
                "hard_activity_keywords": ["棋牌室", "电影院"],
                "hard_food_keywords": ["火锅"],
            },
            scenario={},
            memory_context={},
        )

        adaptation = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(),
            request={},
        )

        self.assertEqual(
            [item.required_keyword for item in adaptation.problem.requirements],
            ["火锅", "棋牌室", "电影院"],
        )
        self.assertEqual(
            [item.order for item in adaptation.problem.requirements],
            [0, 1, 2],
        )
        self.assertIn(
            UNORDERED_HARD_REQUIREMENTS_APPENDED,
            adaptation.mapping_issue_codes,
        )

    def test_no_explicit_items_use_generic_categories_not_fixed_businesses(self):
        adaptation = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=IntentArtifacts({}, {}, {}),
            context_artifacts=_context(),
            request={},
        )

        requirements = adaptation.problem.requirements
        self.assertEqual(
            [(item.category, item.required_keyword) for item in requirements],
            [("venue", ""), ("restaurant", "")],
        )
        self.assertIn(
            DEFAULT_FAST_REQUIREMENTS_APPLIED,
            adaptation.mapping_issue_codes,
        )

    def test_intent_alternative_keywords_form_one_requirement(self):
        intent = IntentArtifacts(
            parsed_intent={
                "hard_activity_keywords": ["展览馆", "美术馆"],
            },
            scenario={},
            memory_context={},
        )
        museum = _candidate("museum-1", "今日美术馆", "美术馆")

        adaptation = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(venues=[museum]),
            request={},
        )

        self.assertEqual(len(adaptation.problem.requirements), 1)
        self.assertEqual(
            adaptation.problem.requirements[0].required_keyword,
            "展览馆",
        )
        self.assertIn("展览馆", adaptation.problem.candidates[0].tags)
        self.assertEqual(solve_greedy(adaptation.problem).status, "feasible")

    def test_search_keyword_cannot_fake_provider_field_evidence(self):
        intent = IntentArtifacts(
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "restaurant", "keyword": "火锅"}
                ]
            },
            scenario={},
            memory_context={},
        )
        bank = _candidate(
            "bank-1",
            "朝阳金融中心",
            "银行",
            keyword="朝阳区火锅",
        )

        adaptation = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(restaurants=[bank]),
            request={},
        )
        candidate = adaptation.problem.candidates[0]
        result = solve_greedy(adaptation.problem)

        self.assertNotIn("火锅", candidate.tags)
        self.assertEqual(result.status, "infeasible")
        self.assertEqual(result.violations[0].code, MISSING_REQUIRED_CANDIDATE)

    def test_category_only_meal_requirement_survives_adapter(self):
        intent = IntentArtifacts(
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "公园"},
                    {"kind": "restaurant", "keyword": ""},
                ],
                "hard_activity_keywords": ["公园"],
            },
            scenario={},
            memory_context={},
        )
        park = _candidate("park-1", "朝阳公园", "公园")
        restaurant = _candidate("food-1", "邻里餐厅", "中餐厅")

        adaptation = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(
                venues=[park],
                restaurants=[restaurant],
            ),
            request={},
        )

        self.assertEqual(
            [
                (requirement.category, requirement.required_keyword)
                for requirement in adaptation.problem.requirements
            ],
            [("venue", "公园"), ("restaurant", "")],
        )
        self.assertEqual(solve_greedy(adaptation.problem).status, "feasible")

    def test_ordered_park_requirement_absorbs_model_park_variant(self):
        intent = IntentArtifacts(
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "公园"},
                    {"kind": "restaurant", "keyword": ""},
                ],
                "hard_activity_keywords": ["户外散步", "公园"],
            },
            scenario={},
            memory_context={},
        )

        adaptation = adapt_agent_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(),
            request={},
        )

        self.assertEqual(
            [
                (item.category, item.required_keyword)
                for item in adaptation.problem.requirements
            ],
            [("venue", "公园"), ("restaurant", "")],
        )
        self.assertNotIn(
            UNORDERED_HARD_REQUIREMENTS_APPENDED,
            adaptation.mapping_issue_codes,
        )

    def test_generic_meal_requirement_absorbs_model_structural_meal_word(self):
        intent = IntentArtifacts(
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "公园"},
                    {"kind": "restaurant", "keyword": ""},
                ],
                "hard_activity_keywords": ["公园"],
                "hard_food_keywords": ["晚餐", "餐厅"],
            },
            scenario={},
            memory_context={},
        )

        adaptation = adapt_agent_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(),
            request={},
        )

        self.assertEqual(
            [
                (item.category, item.required_keyword)
                for item in adaptation.problem.requirements
            ],
            [("venue", "公园"), ("restaurant", "")],
        )
        self.assertNotIn(
            UNORDERED_HARD_REQUIREMENTS_APPENDED,
            adaptation.mapping_issue_codes,
        )

    def test_admission_summaries_explain_grounding_and_requirement_coverage(self):
        intent = IntentArtifacts(
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "公园"},
                    {"kind": "restaurant", "keyword": ""},
                ]
            },
            scenario={},
            memory_context={},
        )
        grounded_park = _candidate("park-1", "朝阳公园南园", "公园")
        missing_id_park = _candidate("", "社区公园东园", "公园")
        generic_restaurant = _candidate("food-1", "餐厅", "中餐厅")

        adaptation = adapt_agent_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(
                venues=[grounded_park, missing_id_park],
                restaurants=[generic_restaurant],
            ),
            request={},
        )

        admission = {
            item.category: item for item in adaptation.candidate_admission
        }
        self.assertEqual(admission["venue"].candidate_count, 2)
        self.assertEqual(admission["venue"].grounded_count, 1)
        self.assertEqual(admission["venue"].missing_provider_id_count, 1)
        self.assertEqual(admission["restaurant"].generic_name_count, 1)
        self.assertEqual(
            [
                (
                    item.category,
                    item.matching_candidate_count,
                    item.grounded_matching_candidate_count,
                )
                for item in adaptation.requirement_admission
            ],
            [("venue", 2, 1), ("restaurant", 1, 0)],
        )

    def test_specific_food_keyword_refines_generic_meal_requirement(self):
        intent = IntentArtifacts(
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "restaurant", "keyword": ""}
                ],
                "hard_food_keywords": ["烧烤"],
            },
            scenario={},
            memory_context={},
        )
        barbecue = _candidate("food-1", "炭火烧烤", "烧烤店")

        adaptation = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(restaurants=[barbecue]),
            request={},
        )

        self.assertEqual(len(adaptation.problem.requirements), 1)
        self.assertEqual(
            adaptation.problem.requirements[0].required_keyword,
            "烧烤",
        )

    def test_provider_fields_add_only_actually_matched_requirement_tag(self):
        intent = IntentArtifacts(
            parsed_intent={
                "group_size": 3,
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "电影院"}
                ],
                "preferred_activities": ["电影院", "公园"],
            },
            scenario={},
            memory_context={},
        )
        cinema = _candidate("cinema-1", "朝阳星光影城", "影城")

        adaptation = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(venues=[cinema]),
            request={"budget_limit": 300},
        )
        candidate = adaptation.problem.candidates[0]

        self.assertTrue(candidate.grounded)
        self.assertIn("电影院", candidate.tags)
        self.assertNotIn("公园", candidate.tags)
        self.assertEqual(candidate.cost_yuan.value, 180)
        self.assertEqual(
            candidate.cost_yuan.source,
            MeasurementSource.DETERMINISTIC_ESTIMATE,
        )
        self.assertEqual(adaptation.problem.budget_limit_yuan, 300)
        self.assertIsNone(adaptation.problem.max_distance_m)
        self.assertIn(
            FIXED_COST_ESTIMATES_APPLIED,
            adaptation.mapping_issue_codes,
        )
        self.assertIn(
            NO_NUMERIC_DISTANCE_LIMIT,
            adaptation.mapping_issue_codes,
        )

    def test_distance_is_estimated_only_when_both_coordinates_are_valid(self):
        venue = _candidate("venue-1", "朝阳公园", "公园")
        intent = IntentArtifacts({}, {}, {})

        with_origin = adapt_fast_context_to_problem(
            prepared=_prepared(
                home_location={"longitude": 116.39, "latitude": 39.90}
            ),
            intent_artifacts=intent,
            context_artifacts=_context(venues=[venue]),
            request={},
        )
        without_origin = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(venues=[venue]),
            request={},
        )

        measured = with_origin.problem.candidates[0].distance_m
        unknown = without_origin.problem.candidates[0].distance_m
        self.assertEqual(
            with_origin.problem.origin_location.source,
            CoordinateSource.REQUEST_FACT,
        )
        self.assertEqual(
            with_origin.problem.candidates[0].location.source,
            CoordinateSource.PROVIDER_FACT,
        )
        self.assertIsNone(without_origin.problem.origin_location)
        self.assertGreater(measured.value, 0)
        self.assertEqual(
            measured.source,
            MeasurementSource.DETERMINISTIC_ESTIMATE,
        )
        self.assertIsNone(unknown.value)
        self.assertEqual(unknown.source, MeasurementSource.UNKNOWN)
        self.assertIn(
            STRAIGHT_LINE_DISTANCE_ESTIMATES_APPLIED,
            with_origin.mapping_issue_codes,
        )
        self.assertIn(DISTANCE_UNAVAILABLE, without_origin.mapping_issue_codes)

    def test_replay_candidate_coordinate_provenance_is_explicit(self):
        venue = _candidate(
            "replay:case-one:venues:0",
            "朝阳公园",
            "公园",
        )

        adaptation = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=IntentArtifacts({}, {}, {}),
            context_artifacts=_context(venues=[venue]),
            request={},
        )

        self.assertEqual(
            adaptation.problem.candidates[0].location.source,
            CoordinateSource.EVALUATION_REPLAY,
        )
        self.assertIn(
            EVALUATION_REPLAY_ID_USED,
            adaptation.mapping_issue_codes,
        )

    def test_missing_provider_id_is_stable_but_not_grounded(self):
        venue = _candidate("", "朝阳公园", "公园")
        intent = IntentArtifacts({}, {}, {})

        first = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(venues=[venue]),
            request={},
        )
        second = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=intent,
            context_artifacts=_context(venues=[dict(venue)]),
            request={},
        )

        first_candidate = first.problem.candidates[0]
        second_candidate = second.problem.candidates[0]
        self.assertTrue(first_candidate.candidate_id.startswith("derived:"))
        self.assertEqual(first_candidate.candidate_id, second_candidate.candidate_id)
        self.assertFalse(first_candidate.grounded)
        self.assertIn(DERIVED_CANDIDATE_ID, first.mapping_issue_codes)

    def test_replay_candidate_id_is_preserved_and_disclosed(self):
        venue = _candidate(
            "replay:fixture-one:venues:0",
            "朝阳星光影城",
            "电影院",
        )

        adaptation = adapt_fast_context_to_problem(
            prepared=_prepared(),
            intent_artifacts=IntentArtifacts({}, {}, {}),
            context_artifacts=_context(venues=[venue]),
            request={},
        )

        candidate = adaptation.problem.candidates[0]
        self.assertEqual(candidate.candidate_id, "replay:fixture-one:venues:0")
        self.assertTrue(candidate.grounded)
        self.assertIn(
            EVALUATION_REPLAY_ID_USED,
            adaptation.mapping_issue_codes,
        )
        self.assertNotIn(DERIVED_CANDIDATE_ID, adaptation.mapping_issue_codes)

    def test_production_ids_are_read_without_names_or_empty_values(self):
        plan = {
            "timeline": [
                {"activity_type": "play", "poi_id": "venue-1"},
                {"activity_type": "transport"},
                {
                    "activity_type": "eat",
                    "poi_id": "replay:fixture-one:restaurants:0",
                },
                {"activity_type": "play", "poi_id": "amap:venue-2"},
            ]
        }

        self.assertEqual(
            production_candidate_ids(plan),
            (
                "amap:venue-1",
                "replay:fixture-one:restaurants:0",
                "amap:venue-2",
            ),
        )
        self.assertEqual(
            production_candidate_selections(plan),
            (
                ("amap:venue-1", "venue"),
                ("replay:fixture-one:restaurants:0", "restaurant"),
                ("amap:venue-2", "venue"),
            ),
        )


if __name__ == "__main__":
    unittest.main()
