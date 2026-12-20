import inspect
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.evaluation.models import EvalFixture
from app.evaluation.replay import (
    FixedReplayProvider,
    ReplayMemoryService,
    ReplayMissError,
    ReplayPlaceAuthenticitySkill,
    bind_fixed_replay,
)
from app.agents import activity_planner_agent
from app.domain.place_evidence import PlaceCandidate, PlaceEvidenceRequest
from app.evaluation.runner import load_fixture_bundle
from app.services.amap_service import AmapService
from app.services.run_trace import RunTrace


def _fixture():
    return EvalFixture.model_validate(
        {
            "fixture_id": "fixture-one",
            "search_scope": {"city": "深圳", "district": "南山区"},
            "contexts": {
                "fast": {
                    "weather_response": "[]",
                    "poi_candidates": {
                        "venues": [
                            {
                                "name": "保利国际影城南山店",
                                "address": "深圳市南山区文心五路",
                                "type": "电影院",
                                "keyword": "电影",
                                "category": "venue",
                                "distance": 1800,
                                "location": {"longitude": 113.9419, "latitude": 22.5178},
                            }
                        ],
                        "restaurants": [],
                    },
                },
                "agent": {"venue_results": "fixed venue"},
            },
            "tool_responses": [
                {
                    "tool_name": "reverse_geocode",
                    "arguments": {"longitude": 113.95, "latitude": 22.49},
                    "result": {"city": "深圳"},
                }
            ],
            "memory_context": {"used_labels": ["安静"]},
        }
    )


class EvalReplayTests(unittest.TestCase):
    def test_search_signature_matches_amap_service(self):
        replay_parameters = inspect.signature(FixedReplayProvider.search_poi_rest).parameters
        amap_parameters = inspect.signature(AmapService.search_poi_rest).parameters
        self.assertEqual(list(replay_parameters), list(amap_parameters))

    def test_baseline_fixture_replays_district_prefixed_search(self):
        fixture_path = Path(__file__).resolve().parents[1] / "evals" / "fixtures" / "baseline_v2.json"
        fixture = load_fixture_bundle(fixture_path).fixtures[0]
        provider = FixedReplayProvider(fixture, RunTrace(log_events=False))
        pois = provider.search_poi_rest("南山区公园", "深圳", offset=5, location=None, radius=5000)
        self.assertEqual(pois[0].name, "深圳湾公园")
        self.assertEqual(
            pois[0].id,
            "replay:shenzhen_nanshan_v2:venues:0",
        )
        self.assertEqual(provider.stats()["misses"], [])

        scenic_pois = provider.search_poi_rest("南山区景点", "深圳", offset=5)
        self.assertEqual(scenic_pois[0].name, "深圳湾公园")

    def test_query_variants_search_same_fixture_catalog(self):
        provider = FixedReplayProvider(_fixture(), RunTrace(log_events=False))
        self.assertEqual(provider.context_for("agent")["venue_results"], "fixed venue")
        for keywords in ("南山区电影", "南山区电影院", "南山区看电影"):
            with self.subTest(keywords=keywords):
                pois = provider.search_poi_rest(keywords, "深圳", offset=5)
                self.assertEqual(pois[0].name, "保利国际影城南山店")
        stats = provider.stats()
        self.assertEqual(stats["search_calls"], 3)
        self.assertEqual(stats["search_hits"], 3)
        self.assertEqual(stats["used_responses"], 0)
        self.assertEqual(stats["misses"], [])

    def test_fast_context_and_catalog_share_replay_id_without_mutating_fixture(self):
        fixture = _fixture()
        provider = FixedReplayProvider(fixture, RunTrace(log_events=False))
        expected_id = "replay:fixture-one:venues:0"

        context = provider.context_for("fast")
        pois = provider.search_poi_rest("南山区电影", "深圳", offset=5)

        self.assertEqual(
            context["poi_candidates"]["venues"][0]["id"],
            expected_id,
        )
        self.assertEqual(pois[0].id, expected_id)
        self.assertEqual(
            provider.context_for("fast")["poi_candidates"]["venues"][0]["id"],
            expected_id,
        )
        self.assertNotIn(
            "id",
            fixture.contexts["fast"].poi_candidates["venues"][0],
        )

    def test_agent_context_uses_same_structured_fixture_catalog(self):
        fixture = _fixture()
        provider = FixedReplayProvider(fixture, RunTrace(log_events=False))

        context = provider.context_for("agent")

        self.assertEqual(
            context["poi_candidates"]["venues"][0]["id"],
            "replay:fixture-one:venues:0",
        )
        self.assertEqual(
            context["poi_candidate_evidence"],
            {
                "status": "AVAILABLE",
                "source": "fixed_replay_catalog",
            },
        )

    def test_explicit_fixture_candidate_id_is_preserved(self):
        fixture = _fixture().model_copy(deep=True)
        fixture.contexts["fast"].poi_candidates["venues"][0]["id"] = "recorded-id"
        provider = FixedReplayProvider(fixture, RunTrace(log_events=False))

        context = provider.context_for("fast")
        pois = provider.search_poi_rest("南山区电影", "深圳", offset=5)

        self.assertEqual(
            context["poi_candidates"]["venues"][0]["id"],
            "recorded-id",
        )
        self.assertEqual(pois[0].id, "recorded-id")

    def test_unknown_query_returns_empty_and_records_zero_result(self):
        provider = FixedReplayProvider(_fixture(), RunTrace(log_events=False))
        self.assertEqual(provider.search_poi_rest("南山区天文台", "深圳"), [])
        stats = provider.stats()
        self.assertEqual(stats["misses"], [])
        self.assertEqual(stats["zero_results"], [{"keywords": "南山区天文台", "city": "深圳"}])

    def test_search_scope_is_fixture_driven_not_region_specific(self):
        fixture = _fixture().model_copy(deep=True)
        fixture.search_scope.city = "星海市"
        fixture.search_scope.district = "南票区"
        fixture.contexts["fast"].poi_candidates["venues"][0].update(
            {"name": "星光影城", "address": "星海市南票区中心路"}
        )
        provider = FixedReplayProvider(fixture, RunTrace(log_events=False))
        pois = provider.search_poi_rest("南票区看电影", "星海市")
        self.assertEqual(pois[0].name, "星光影城")
        self.assertEqual(provider.stats()["misses"], [])

    def test_missing_catalog_fails_closed(self):
        fixture = _fixture().model_copy(deep=True)
        fixture.contexts["fast"].poi_candidates = {}
        provider = FixedReplayProvider(fixture, RunTrace(log_events=False))
        with self.assertRaises(ReplayMissError):
            provider.search_poi_rest("电影院", "深圳")
        self.assertEqual(len(provider.stats()["misses"]), 1)

    def test_unconfigured_tool_response_still_fails_closed(self):
        provider = FixedReplayProvider(_fixture(), RunTrace(log_events=False))
        with self.assertRaises(ReplayMissError):
            provider.reverse_geocode(114.0, 22.5)
        self.assertEqual(len(provider.stats()["misses"]), 1)

    def test_memory_writes_are_discarded(self):
        memory = ReplayMemoryService(_fixture())
        context = memory.get_memory_context("eval-user", {"primary": "solo"})
        memory.record_message_event(user_id="eval-user", message="test")
        self.assertEqual(context["used_labels"], ["安静"])
        self.assertEqual(memory.recorded_events, 1)

    def test_replay_place_skill_uses_domain_without_stdio(self):
        request = PlaceEvidenceRequest(
            required_keyword="电影院",
            city="深圳",
            candidates=[
                PlaceCandidate(
                    provider="amap",
                    provider_poi_id="movie-1",
                    name="保利国际影城南山店",
                    poi_type="电影院",
                    address="深圳市南山区文心五路",
                    longitude=113.9419,
                    latitude=22.5178,
                )
            ],
        )

        result = ReplayPlaceAuthenticitySkill().assess(request)

        self.assertTrue(result.success)
        self.assertEqual(result.data.accepted_count, 1)
        self.assertEqual(result.duration_ms, 0.0)

    def test_fixed_replay_binds_in_process_skill_factory(self):
        fixture = _fixture()
        provider = FixedReplayProvider(
            fixture,
            RunTrace(log_events=False),
        )
        planner = Mock()

        with bind_fixed_replay(
            planner,
            provider,
            ReplayMemoryService(fixture),
        ):
            skill = activity_planner_agent.get_place_authenticity_skill()

        self.assertIsInstance(skill, ReplayPlaceAuthenticitySkill)


if __name__ == "__main__":
    unittest.main()
