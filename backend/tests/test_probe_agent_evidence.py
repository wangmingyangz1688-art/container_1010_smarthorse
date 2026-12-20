import json
import os
import sys
import unittest
from unittest.mock import Mock, patch

import probe_agent_evidence as probe
from app.agents.constraint_shadow_attribution import SelectionAttribution
from app.agents.run_state import (
    AgentRunState,
    ConstraintShadowArtifacts,
    IntentArtifacts,
    PlanningContextArtifacts,
    PreparedPlanningInput,
    RepairArtifacts,
)
from app.services.run_trace import RunTrace
from app.domain.planning_problem import (
    CoordinateSource,
    PlanningCandidate,
    PlanningLocation,
    PlanningProblem,
    PlanningRequirement,
    PlanningWindow,
)
from app.domain.route_draft import build_selection_route_draft
from app.services.route_evidence import RouteEvidenceExecutor
from app.services.tool_gateway import ToolResult


class ProbeAgentEvidenceTests(unittest.TestCase):
    def test_probe_origin_requires_a_valid_coordinate_pair(self):
        self.assertIsNone(probe._probe_home_location(None, None))
        self.assertEqual(
            probe._probe_home_location(113.94, 22.51),
            {"longitude": 113.94, "latitude": 22.51},
        )
        invalid_origins = (
            (113.94, None),
            (None, 22.51),
            (0.0, 0.0),
            (181.0, 22.51),
            (113.94, 91.0),
            (float("nan"), 22.51),
            (113.94, float("inf")),
        )
        for longitude, latitude in invalid_origins:
            with self.subTest(longitude=longitude, latitude=latitude):
                with self.assertRaises(ValueError):
                    probe._probe_home_location(longitude, latitude)

    def test_request_carries_probe_origin_only_when_explicitly_supplied(self):
        without_origin = probe._request(
            city="深圳",
            district="南山区",
            run_number=1,
        )
        with_origin = probe._request(
            city="深圳",
            district="南山区",
            run_number=1,
            home_location={"longitude": 113.94, "latitude": 22.51},
        )

        self.assertNotIn("home_location", without_origin)
        self.assertEqual(
            with_origin["home_location"],
            {"longitude": 113.94, "latitude": 22.51},
        )

    def test_request_accepts_explicit_experiment_inputs(self):
        request = probe._request(
            city="成都",
            district="锦江区",
            run_number=2,
            message="安排看电影和晚餐",
            date="2026-08-20",
            start_time="15:30",
            duration_hours=5,
            group_type="date",
            budget_limit=300,
            user_id_prefix="route_experiment_public_case",
        )

        self.assertEqual(request["user_id"], "route_experiment_public_case_2")
        self.assertEqual(request["message"], "安排看电影和晚餐")
        self.assertEqual(request["date"], "2026-08-20")
        self.assertEqual(request["start_time"], "15:30")
        self.assertEqual(request["duration_hours"], 5)
        self.assertEqual(request["group_type"], "date")
        self.assertEqual(request["budget_limit"], 300)

        with self.assertRaises(ValueError):
            probe._request(
                city="成都",
                district="锦江区",
                run_number=1,
                user_id_prefix="  ",
            )

    def test_projection_is_identity_free(self):
        state = AgentRunState.create(
            run_id="run-probe",
            request={"execution_mode": "agent", "message": "private message"},
        )
        state.status = "success"
        state.planning_context = PlanningContextArtifacts(
            venue_results="private prose",
            restaurant_results="private dining prose",
            weather_response="sunny",
            availability_info={},
            poi_candidates={
                "venues": [{"id": "secret-id", "name": "Secret Place"}],
                "restaurants": [],
            },
            fast_candidate_quality={},
            poi_candidate_evidence={
                "status": "AVAILABLE",
                "source_counts": {"amap_mcp_same_call": 1},
                "categories": {
                    "venue": {
                        "status": "AVAILABLE",
                        "attempt_count": 1,
                        "parsed_count": 1,
                        "candidate_count": 1,
                    }
                },
            },
        )
        shadow_problem = PlanningProblem(
            window=PlanningWindow(start_minute=840, end_minute=1080),
            requirements=(
                PlanningRequirement(
                    requirement_id="private-requirement",
                    order=0,
                    category="venue",
                ),
            ),
            candidates=(
                PlanningCandidate(
                    candidate_id="amap:private-candidate",
                    category="restaurant",
                    location=PlanningLocation(
                        longitude=116.4,
                        latitude=39.9,
                        source=CoordinateSource.PROVIDER_FACT,
                    ),
                ),
                PlanningCandidate(
                    candidate_id="amap:private-other",
                    category="other-private-category",
                ),
            ),
            origin_location=PlanningLocation(
                longitude=116.39,
                latitude=39.89,
                source=CoordinateSource.REQUEST_FACT,
            ),
        )
        state.constraint_shadow = ConstraintShadowArtifacts(
            status="evaluated",
            policy_version="agent-shadow-v1",
            problem=shadow_problem,
            selection_attribution=SelectionAttribution(
                catalog_attribution_code=(
                    "PRODUCTION_OUTSIDE_CONTEXT_CATALOG"
                ),
                production_catalog_member_count=0,
                production_outside_catalog_count=2,
                shadow_category_counts=(("venue", 1),),
                production_category_counts=(
                    ("restaurant", 1),
                    ("venue", 1),
                ),
                category_sequence_matches=False,
                category_comparison_code="SHADOW_SUBSEQUENCE_OF_PRODUCTION",
            ),
            production_route_draft=build_selection_route_draft(
                shadow_problem,
                ("amap:private-candidate",),
                source="production",
            ),
        )
        state.repair = RepairArtifacts(
            status="accepted",
            policy_version="agent-hard-requirement-patch-v2",
            reason_code="REPAIR_ACCEPTED",
            attempt_count=1,
            repairable_issue_count=1,
            before_error_count=1,
            after_error_count=0,
            remaining_repairable_issue_count=0,
        )
        state.constraint_shadow.route_evidence = RouteEvidenceExecutor(
            lambda *_args: ToolResult(
                data={"distance_m": 1200, "duration_seconds": 600},
                error_code=None,
                retryable=False,
                attempts=1,
                duration_ms=1.0,
            )
        ).execute(
            production_draft=(
                state.constraint_shadow.production_route_draft
            ),
            shadow_draft=None,
        )
        trace = RunTrace(run_id="run-probe", log_events=False)
        trace.emit(
            "planning_context_evidence_collected",
            "planner.context_evidence",
        )
        trace.emit(
            "span_completed",
            "planner.context_collection",
            status="error",
            error_code="TOOL_UNAVAILABLE",
            metadata={"kind": "node", "message": "private failure"},
        )

        result = probe.project_probe_run(
            run_number=1,
            state=state,
            trace=trace,
        )
        serialized = json.dumps(result, ensure_ascii=False)

        self.assertEqual(result["evidence"]["status"], "AVAILABLE")
        self.assertEqual(result["repair"]["status"], "accepted")
        self.assertEqual(result["repair"]["attempt_count"], 1)
        self.assertEqual(result["shadow"]["policy_version"], "agent-shadow-v1")
        self.assertEqual(
            result["shadow"]["requirement_category_counts"],
            {"venue": 1},
        )
        self.assertEqual(
            result["shadow"]["candidate_category_counts"],
            {"restaurant": 1},
        )
        self.assertEqual(
            result["shadow"]["category_comparison_code"],
            "SHADOW_SUBSEQUENCE_OF_PRODUCTION",
        )
        self.assertEqual(
            result["shadow"]["catalog_attribution_code"],
            "PRODUCTION_OUTSIDE_CONTEXT_CATALOG",
        )
        self.assertEqual(
            result["shadow"]["production_outside_catalog_count"],
            2,
        )
        self.assertEqual(
            result["shadow"]["route_readiness"]["production"],
            {
                "status": "complete",
                "selection_count": 1,
                "located_selection_count": 1,
                "expected_leg_count": 1,
                "ready_leg_count": 1,
                "missing_endpoint_leg_count": 0,
                "origin_available": True,
                "supplemental_location_count": 0,
            },
        )
        self.assertEqual(
            result["shadow"]["route_evidence"]["production"],
            {
                "draft_status": "complete",
                "status": "complete",
                "expected_leg_count": 1,
                "ready_leg_count": 1,
                "successful_leg_count": 1,
                "failed_leg_count": 0,
                "budget_skipped_leg_count": 0,
                "source_counts": {"provider_call": 1},
                "error_code_counts": {},
            },
        )
        self.assertEqual(result["context_trace_event_count"], 1)
        self.assertEqual(
            result["error_events"],
            [
                {
                    "event": "span_completed",
                    "component": "planner.context_collection",
                    "error_code": "TOOL_UNAVAILABLE",
                    "kind": "node",
                }
            ],
        )
        for secret in (
            "private message",
            "private prose",
            "secret-id",
            "Secret Place",
            "private failure",
            "private-requirement",
            "private-candidate",
        ):
            self.assertNotIn(secret, serialized)

    def test_timeout_projection_adapts_completed_context_and_reports_timing(self):
        state = AgentRunState.create(
            run_id="run-timeout",
            request={
                "execution_mode": "agent",
                "message": "private request",
            },
        )
        state.status = "degraded"
        state.error_code = "RUN_DEADLINE_EXCEEDED"
        state.prepared_input = PreparedPlanningInput(
            safe_message="private request",
            city="深圳",
            district="南山区",
            date="",
            start_time="14:00",
            duration_hours=4,
            group_type_hint="friends",
            group_info_hint={},
            planning_mode="detailed",
            execution_mode="agent",
            home_location=None,
            user_id="private-user",
            location_resolved={"source": "manual_city"},
            time_intent={"source": "request"},
        )
        state.intent_artifacts = IntentArtifacts(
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
        state.planning_context = PlanningContextArtifacts(
            venue_results="private venue prose",
            restaurant_results="private restaurant prose",
            weather_response="sunny",
            availability_info={},
            poi_candidates={
                "venues": [
                    {
                        "id": "private-park-id",
                        "name": "深圳人才公园",
                        "type": "公园",
                        "address": "private address",
                        "location": {
                            "longitude": 113.94,
                            "latitude": 22.51,
                        },
                    }
                ],
                "restaurants": [
                    {
                        "id": "",
                        "name": "餐厅",
                        "type": "中餐厅",
                        "address": "private address",
                        "location": {
                            "longitude": 113.95,
                            "latitude": 22.52,
                        },
                    }
                ],
            },
            fast_candidate_quality={},
            poi_candidate_evidence={"status": "AVAILABLE"},
        )
        trace = RunTrace(run_id="run-timeout", log_events=False)
        trace.emit(
            "span_completed",
            "planner.context_collection",
            duration_ms=1250.25,
            metadata={"kind": "node"},
        )
        trace.emit(
            "span_completed",
            "planner.tool.venue",
            status="error",
            error_code="TOOL_TIMEOUT",
            duration_ms=900.0,
            metadata={"kind": "tool", "message": "private failure"},
        )

        result = probe.project_probe_run(
            run_number=1,
            state=state,
            trace=trace,
        )
        serialized = json.dumps(result, ensure_ascii=False)

        self.assertEqual(
            result["shadow"]["requirement_category_counts"],
            {"restaurant": 1, "venue": 1},
        )
        self.assertEqual(
            result["shadow"]["candidate_admission"],
            [
                {
                    "category": "venue",
                    "candidate_count": 1,
                    "grounded_count": 1,
                    "missing_provider_id_count": 0,
                    "generic_name_count": 0,
                    "invalid_coordinates_count": 0,
                },
                {
                    "category": "restaurant",
                    "candidate_count": 1,
                    "grounded_count": 0,
                    "missing_provider_id_count": 1,
                    "generic_name_count": 1,
                    "invalid_coordinates_count": 0,
                },
            ],
        )
        self.assertEqual(
            result["shadow"]["requirement_admission"],
            [
                {
                    "order": 0,
                    "category": "venue",
                    "matching_candidate_count": 1,
                    "grounded_matching_candidate_count": 1,
                },
                {
                    "order": 1,
                    "category": "restaurant",
                    "matching_candidate_count": 1,
                    "grounded_matching_candidate_count": 0,
                },
            ],
        )
        self.assertEqual(
            result["timing"]["components"]["planner.context_collection"],
            {"call_count": 1, "error_count": 0, "duration_ms": 1250.25},
        )
        self.assertEqual(
            result["timing"]["components"]["planner.tool.venue"],
            {"call_count": 1, "error_count": 1, "duration_ms": 900.0},
        )
        for secret in (
            "private request",
            "private-user",
            "private-park-id",
            "深圳人才公园",
            "private address",
            "private failure",
        ):
            self.assertNotIn(secret, serialized)

    def test_run_probe_suppresses_internal_logs_and_closes_resources(self):
        planner = Mock()
        captured_requests = []

        def run_side_effect(state, request):
            captured_requests.append(request)
            os.fstat(sys.stdout.fileno())
            os.fstat(sys.stderr.fileno())
            print("SECRET INTERNAL PLANNER LOG")
            state.mark_running()
            state.planning_context = PlanningContextArtifacts(
                venue_results="private",
                restaurant_results="private",
                weather_response="sunny",
                availability_info={},
                poi_candidates={"venues": [], "restaurants": []},
                fast_candidate_quality={},
                poi_candidate_evidence={
                    "status": "AVAILABLE",
                    "source_counts": {"amap_mcp_same_call": 1},
                    "categories": {},
                },
            )
            state.constraint_shadow = ConstraintShadowArtifacts(
                status="evaluated",
                policy_version="agent-shadow-v1",
            )
            state.mark_success({"plan_id": "private-plan"})

        planner.run = Mock(side_effect=run_side_effect)
        amap_service = Mock()
        with (
            patch.object(probe, "get_activity_planner", return_value=object()),
            patch.object(probe, "PlannerHarness", return_value=planner),
            patch.object(
                probe,
                "get_amap_service",
                return_value=amap_service,
            ),
            patch.object(probe, "shutdown_amap_service") as close_amap,
            patch.object(probe, "shutdown_place_authenticity_skill") as close_skill,
        ):
            result = probe.run_probe(
                city="深圳",
                district="南山区",
                runs=2,
                origin_longitude=113.94,
                origin_latitude=22.51,
            )

        serialized = json.dumps(result, ensure_ascii=False)
        self.assertEqual(result["run_count"], 2)
        self.assertGreater(result["captured_internal_log_characters"], 0)
        self.assertNotIn("SECRET INTERNAL PLANNER LOG", serialized)
        self.assertNotIn("private-plan", serialized)
        self.assertNotIn("113.94", serialized)
        self.assertNotIn("22.51", serialized)
        self.assertEqual(
            [request["home_location"] for request in captured_requests],
            [
                {"longitude": 113.94, "latitude": 22.51},
                {"longitude": 113.94, "latitude": 22.51},
            ],
        )
        close_skill.assert_called_once_with()
        close_amap.assert_called_once_with()

    def test_run_probe_only_adds_controlled_canary_when_explicit(self):
        planner = Mock()

        def run_side_effect(state, _request):
            state.mark_running()
            state.mark_success({"plan_id": "private-plan"})

        planner.run = Mock(side_effect=run_side_effect)
        controlled_result = {
            "scenario": "controlled_missing_hard_requirement",
            "status": "skipped",
            "reason_code": "NATURAL_ARTIFACTS_UNAVAILABLE",
        }
        with (
            patch.object(probe, "get_activity_planner", return_value=object()),
            patch.object(probe, "PlannerHarness", return_value=planner),
            patch.object(probe, "get_amap_service", return_value=Mock()),
            patch.object(probe, "shutdown_amap_service"),
            patch.object(probe, "shutdown_place_authenticity_skill"),
            patch.object(
                probe,
                "run_controlled_repair_canary",
                return_value=controlled_result,
            ) as controlled,
        ):
            default_result = probe.run_probe(
                city="成都",
                district="锦江区",
                runs=1,
            )
            explicit_result = probe.run_probe(
                city="成都",
                district="锦江区",
                runs=1,
                controlled_repair_canary=True,
            )

        self.assertNotIn(
            "controlled_repair_canary",
            default_result["runs"][0],
        )
        self.assertEqual(
            explicit_result["runs"][0]["controlled_repair_canary"],
            controlled_result,
        )
        controlled.assert_called_once()
