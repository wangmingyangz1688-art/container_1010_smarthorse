import ast
import inspect
import textwrap
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError
from unittest.mock import Mock, patch

from app.agents import planner_nodes as planner_nodes_module
from app.agents.activity_planner_agent import MultiAgentActivityPlanner
from app.agents.planner_nodes import PlannerNodeRuntime, PlannerNodeServices
from app.agents.run_control import RunCancelledError, RunControlPolicy
from app.agents.run_state import (
    AgentRunState,
    ConstraintShadowArtifacts,
    GroundingArtifacts,
    IntentArtifacts,
    PlanGenerationArtifacts,
    PlanningContextArtifacts,
    PreparedPlanningInput,
    RepairArtifacts,
    ValidationArtifacts,
)
from app.domain.planning_problem import (
    CoordinateSource,
    PlanningCandidate,
    PlanningLocation,
    PlanningProblem,
    PlanningRequirement,
    PlanningWindow,
)
from app.domain.grounding_evidence import GroundingPlaceReceipt
from app.domain.route_draft import build_selection_route_draft
from app.services.run_trace import RunTrace


def _prepared(*, execution_mode="fast"):
    return PreparedPlanningInput(
        safe_message="下午看电影再吃烧烤",
        city="北京",
        district="朝阳区",
        date="2026-07-28",
        start_time="14:00",
        duration_hours=4,
        group_type_hint="friends",
        group_info_hint={},
        planning_mode="nearby_quick" if execution_mode == "fast" else "detailed",
        execution_mode=execution_mode,
        home_location=None,
        user_id="test-user",
        location_resolved={"source": "manual_city"},
        time_intent={"source": "request"},
    )


def _running_state(*, execution_mode="fast"):
    state = AgentRunState.create(
        run_id=f"run-{execution_mode}",
        request={"execution_mode": execution_mode},
    )
    state.mark_running()
    return state


def _services(**overrides):
    values = {
        "run_observed_operation": Mock(),
        "run_agent_observed": Mock(),
        "sanitize_user_input": Mock(),
        "parse_time_intent": Mock(),
        "safe_parse_json": Mock(),
        "get_scenario_detector": Mock(),
        "get_memory_service": Mock(),
        "default_date": Mock(return_value="2026-07-29"),
        "repair_min_remaining_seconds": 45.0,
    }
    values.update(overrides)
    return PlannerNodeServices(**values)


class _MemoryService:
    def __init__(self):
        self.calls = []

    def get_memory_context(self, user_id, scenario, **kwargs):
        self.calls.append(("get", user_id, scenario))
        return {"used_labels": ["朋友聚会"]}

    def record_message_event(self, **kwargs):
        self.calls.append(("record", kwargs["user_id"], kwargs["scenario"]))


class PlannerNodeTests(unittest.TestCase):
    def setUp(self):
        self.planner = object.__new__(MultiAgentActivityPlanner)

    def test_extracted_module_does_not_import_main_planner(self):
        tree = ast.parse(inspect.getsource(planner_nodes_module))
        imported_modules = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        imported_modules.update(
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        )

        self.assertNotIn(
            "app.agents.activity_planner_agent",
            imported_modules,
        )
        self.assertNotIn("activity_planner_agent", imported_modules)

    def test_runtime_keeps_dependencies_but_no_request_scoped_state(self):
        services = _services()
        runtime = PlannerNodeRuntime(
            self.planner,
            services=services,
        )

        self.assertIs(runtime._host, self.planner)
        self.assertIs(runtime._services, services)
        for request_attribute in (
            "run_state",
            "request",
            "plan",
            "progress_callback",
        ):
            self.assertFalse(hasattr(runtime, request_attribute))
        self.assertIsNot(
            self.planner._planner_node_runtime(),
            self.planner._planner_node_runtime(),
        )

    def test_services_are_frozen_and_slotted(self):
        services = _services()

        with self.assertRaises(FrozenInstanceError):
            services.default_date = Mock()
        self.assertFalse(hasattr(services, "__dict__"))

    def test_each_node_has_entry_and_exit_control_checkpoints(self):
        expected = {
            "run_intent": "intent_resolution",
            "run_context": "context_collection",
            "run_plan_generation": "plan_generation",
            "run_grounding": "poi_grounding",
            "run_validation": "validation",
        }

        for method_name, node_name in expected.items():
            with self.subTest(method=method_name):
                tree = ast.parse(
                    textwrap.dedent(
                        inspect.getsource(
                            getattr(PlannerNodeRuntime, method_name)
                        )
                    )
                )
                checkpoints = [
                    call
                    for call in ast.walk(tree)
                    if isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "checkpoint"
                ]
                self.assertEqual(len(checkpoints), 2)
                self.assertEqual(
                    [call.args[0].value for call in checkpoints],
                    [node_name, node_name],
                )

    def test_repair_node_accepts_one_revalidated_hard_requirement_fix(self):
        prepared = _prepared(execution_mode="agent")
        intent = IntentArtifacts(
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "电影"},
                    {"kind": "restaurant", "keyword": "晚餐"},
                ]
            },
            scenario={},
            memory_context={},
        )
        context = PlanningContextArtifacts(
            venue_results="",
            restaurant_results="",
            weather_response="",
            availability_info={},
            poi_candidates={},
            fast_candidate_quality={},
            poi_candidate_evidence={"status": "UNAVAILABLE"},
        )
        before_report = {
            "passed": False,
            "score": 70,
            "issues": [
                {"severity": "error", "category": "hard_requirement"}
            ],
        }
        after_report = {"passed": True, "score": 100, "issues": []}
        validation = ValidationArtifacts(
            quality_report=before_report,
            llm_quality_report={"enabled": False},
        )
        plan = {
            "plan_id": "plan-one",
            "timeline": [{"activity_type": "play", "place_name": "影城"}],
            "quality_report": before_report,
        }
        original_timeline = deepcopy(plan["timeline"])
        repaired = {
            "target_kind": "restaurant",
            "target_keyword": "晚餐",
            "node": {
                "activity_type": "eat",
                "title": "晚餐",
                "start_time": "17:30",
                "end_time": "19:00",
            },
        }
        state = _running_state(execution_mode="agent")
        state.completed_nodes.extend(
            [
                "intent_resolution",
                "context_collection",
                "plan_generation",
                "poi_grounding",
                "validation",
            ]
        )
        original_receipt = GroundingPlaceReceipt(
            candidate_id="amap:original-venue",
            category="venue",
            location=PlanningLocation(
                longitude=116.4,
                latitude=39.9,
                source=CoordinateSource.PROVIDER_FACT,
            ),
        )
        state.grounding = GroundingArtifacts(
            plan=deepcopy(plan),
            strategy="agent_real_poi",
            provider_receipts=(original_receipt,),
        )
        self.planner._new_repair_agent = Mock(return_value=object())

        def ground_patch(patch_plan, _request, patch_intent, *, receipt_sink):
            self.assertEqual(len(patch_plan["timeline"]), 1)
            self.assertEqual(
                patch_intent["hard_trip_items"],
                [{"kind": "restaurant", "keyword": "晚餐"}],
            )
            patch_plan["timeline"][0].update(
                {
                    "poi_id": "amap:patched-restaurant",
                    "venue_name": "真实晚餐餐厅",
                    "venue_address": "测试地址",
                    "venue_location": {"longitude": 116.41, "latitude": 39.91},
                }
            )
            patch_plan["poi_lock_report"] = {"locked": 1, "failed": []}
            receipt_sink(
                GroundingPlaceReceipt(
                    candidate_id="amap:patched-restaurant",
                    category="restaurant",
                    location=PlanningLocation(
                        longitude=116.41,
                        latitude=39.91,
                        source=CoordinateSource.PROVIDER_FACT,
                    ),
                )
            )

        self.planner._lock_agent_plan_to_real_pois = Mock(
            side_effect=ground_patch
        )
        self.planner._validate_plan_rules = Mock(return_value=after_report)
        runtime = PlannerNodeRuntime(
            self.planner,
            services=_services(
                run_observed_operation=lambda _name, operation: operation(),
                run_agent_observed=Mock(return_value="repaired-json"),
                safe_parse_json=Mock(return_value=repaired),
            ),
        )

        artifacts = runtime.run_repair(
            prepared,
            intent,
            context,
            plan,
            validation,
            request={},
            run_state=state,
        )

        self.assertIsInstance(artifacts, RepairArtifacts)
        self.assertEqual(artifacts.status, "accepted")
        self.assertEqual(artifacts.attempt_count, 1)
        self.assertEqual(len(plan["timeline"]), 2)
        self.assertEqual(plan["timeline"][:1], original_timeline)
        self.assertEqual(
            plan["timeline"][1]["poi_id"],
            "amap:patched-restaurant",
        )
        self.assertEqual(plan["plan_id"], "plan-one")
        self.assertTrue(plan["quality_report"]["passed"])
        self.assertEqual(state.completed_nodes[-1], "repair")
        self.assertEqual(state.repair.status, "accepted")
        self.assertEqual(
            [item.candidate_id for item in state.grounding.provider_receipts],
            ["amap:original-venue", "amap:patched-restaurant"],
        )
        self.assertEqual(state.constraint_shadow.status, "skipped")

    def test_repair_node_rolls_back_rejected_candidate(self):
        prepared = _prepared(execution_mode="agent")
        intent = IntentArtifacts(
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "restaurant", "keyword": "晚餐"}
                ]
            },
            scenario={},
            memory_context={},
        )
        context = PlanningContextArtifacts(
            "", "", "", {}, {}, {}, {"status": "UNAVAILABLE"}
        )
        before = {
            "passed": False,
            "issues": [
                {"severity": "error", "category": "hard_requirement"}
            ],
        }
        validation = ValidationArtifacts(before, {"enabled": False})
        plan = {"plan_id": "original", "timeline": [{"activity_type": "play"}]}
        original = dict(plan)
        state = _running_state(execution_mode="agent")
        state.completed_nodes.extend(
            [
                "intent_resolution",
                "context_collection",
                "plan_generation",
                "poi_grounding",
                "validation",
            ]
        )
        self.planner._new_repair_agent = Mock(return_value=object())
        self.planner._lock_agent_plan_to_real_pois = Mock()
        self.planner._validate_plan_rules = Mock(return_value=before)
        runtime = PlannerNodeRuntime(
            self.planner,
            services=_services(
                run_observed_operation=lambda _name, operation: operation(),
                run_agent_observed=Mock(return_value="still-invalid"),
                safe_parse_json=Mock(
                    return_value={
                        "target_kind": "restaurant",
                        "target_keyword": "晚餐",
                        "node": {
                            "activity_type": "eat",
                            "title": "晚餐",
                            "start_time": "17:30",
                            "end_time": "19:00",
                        },
                    }
                ),
            ),
        )

        artifacts = runtime.run_repair(
            prepared,
            intent,
            context,
            plan,
            validation,
            request={},
            run_state=state,
        )

        self.assertEqual(artifacts.status, "rejected")
        self.assertEqual(artifacts.reason_code, "HARD_REQUIREMENT_STILL_MISSING")
        self.assertEqual(plan, original)

    def test_repair_node_skips_non_hard_errors_without_llm_call(self):
        state = _running_state(execution_mode="agent")
        state.completed_nodes.extend(
            [
                "intent_resolution",
                "context_collection",
                "plan_generation",
                "poi_grounding",
                "validation",
            ]
        )
        run_agent = Mock()
        runtime = PlannerNodeRuntime(
            self.planner,
            services=_services(
                run_observed_operation=lambda _name, operation: operation(),
                run_agent_observed=run_agent,
            ),
        )
        artifacts = runtime.run_repair(
            _prepared(execution_mode="agent"),
            IntentArtifacts({}, {}, {}),
            PlanningContextArtifacts("", "", "", {}, {}, {}),
            {"timeline": [{"activity_type": "play"}]},
            ValidationArtifacts(
                {
                    "passed": False,
                    "issues": [
                        {"severity": "error", "category": "execution"}
                    ],
                },
                {},
            ),
            request={},
            run_state=state,
        )

        self.assertEqual(artifacts.status, "skipped")
        self.assertEqual(artifacts.reason_code, "NO_REPAIRABLE_ISSUES")
        self.assertEqual(artifacts.attempt_count, 0)
        run_agent.assert_not_called()

    def test_repair_node_skips_when_remaining_budget_is_too_low(self):
        state = AgentRunState.create(
            run_id="run-low-budget",
            request={"execution_mode": "agent"},
            control_policy=RunControlPolicy(total_deadline_seconds=10.0),
            monotonic_clock=lambda: 0.0,
        )
        state.mark_running()
        state.completed_nodes.extend(
            [
                "intent_resolution",
                "context_collection",
                "plan_generation",
                "poi_grounding",
                "validation",
            ]
        )
        run_agent = Mock()
        runtime = PlannerNodeRuntime(
            self.planner,
            services=_services(
                run_observed_operation=lambda _name, operation: operation(),
                run_agent_observed=run_agent,
            ),
        )

        artifacts = runtime.run_repair(
            _prepared(execution_mode="agent"),
            IntentArtifacts({}, {}, {}),
            PlanningContextArtifacts("", "", "", {}, {}, {}),
            {"timeline": [{"activity_type": "play"}]},
            ValidationArtifacts(
                {
                    "passed": False,
                    "issues": [
                        {
                            "severity": "error",
                            "category": "hard_requirement",
                        }
                    ],
                },
                {},
            ),
            request={},
            run_state=state,
        )

        self.assertEqual(artifacts.status, "skipped")
        self.assertEqual(
            artifacts.reason_code,
            "INSUFFICIENT_DEADLINE_BUDGET",
        )
        self.assertEqual(artifacts.attempt_count, 0)
        run_agent.assert_not_called()

    def test_repair_node_fails_closed_when_response_is_invalid(self):
        state = _running_state(execution_mode="agent")
        state.completed_nodes.extend(
            [
                "intent_resolution",
                "context_collection",
                "plan_generation",
                "poi_grounding",
                "validation",
            ]
        )
        plan = {"plan_id": "original", "timeline": [{"activity_type": "play"}]}
        original = dict(plan)
        self.planner._new_repair_agent = Mock(return_value=object())
        runtime = PlannerNodeRuntime(
            self.planner,
            services=_services(
                run_observed_operation=lambda _name, operation: operation(),
                run_agent_observed=Mock(return_value="not-json"),
                safe_parse_json=Mock(return_value=None),
            ),
        )

        artifacts = runtime.run_repair(
            _prepared(execution_mode="agent"),
            IntentArtifacts({}, {}, {}),
            PlanningContextArtifacts("", "", "", {}, {}, {}),
            plan,
            ValidationArtifacts(
                {
                    "passed": False,
                    "issues": [
                        {
                            "severity": "error",
                            "category": "hard_requirement",
                        }
                    ],
                },
                {},
            ),
            request={},
            run_state=state,
        )

        self.assertEqual(artifacts.status, "failed")
        self.assertEqual(artifacts.reason_code, "REPAIR_PATCH_INVALID")
        self.assertEqual(artifacts.attempt_count, 1)
        self.assertEqual(plan, original)

    def test_post_node_checkpoint_prevents_cancelled_artifact_completion(self):
        state = _running_state(execution_mode="fast")
        state.completed_nodes.append("intent_resolution")
        context_result = {
            "venue_results": "venues",
            "restaurant_results": "restaurants",
            "weather_response": "sunny",
            "availability_info": {},
            "poi_candidates": {},
            "fast_candidate_quality": {},
        }
        self.planner._collect_planning_context_fast = Mock(
            return_value=context_result,
        )

        def observe(_name, operation):
            result = operation()
            state.request_cancel("client_disconnected")
            return result

        runtime = PlannerNodeRuntime(
            self.planner,
            services=_services(run_observed_operation=observe),
        )
        intent = IntentArtifacts(
            parsed_intent={},
            scenario={},
            memory_context={},
        )

        with self.assertRaises(RunCancelledError):
            runtime.run_context(
                _prepared(execution_mode="fast"),
                intent,
                request={},
                report=Mock(),
                run_state=state,
            )

        self.assertEqual(state.active_node, "context_collection")
        self.assertNotIn("context_collection", state.completed_nodes)
        self.assertIsNone(state.planning_context)

    def test_runtime_factory_captures_current_patchable_services(self):
        first_observer = Mock()
        second_observer = Mock()

        with patch(
            "app.agents.activity_planner_agent._run_observed_operation",
            first_observer,
        ):
            first_runtime = self.planner._planner_node_runtime()
        with patch(
            "app.agents.activity_planner_agent._run_observed_operation",
            second_observer,
        ):
            second_runtime = self.planner._planner_node_runtime()

        self.assertIs(
            first_runtime._services.run_observed_operation,
            first_observer,
        )
        self.assertIs(
            second_runtime._services.run_observed_operation,
            second_observer,
        )

    def test_prepare_input_uses_state_mode_and_updates_request_once(self):
        request = {
            "message": "  下午看电影  ",
            "city": " 北京 ",
            "district": "朝阳区",
            "planning_mode": "detailed",
            "execution_mode": "unsupported",
        }
        state = _running_state(execution_mode="agent")
        self.planner._resolve_location_context = Mock(
            return_value=(
                "北京",
                "朝阳区",
                {"source": "manual_city", "city": "北京"},
            )
        )

        prepared = self.planner._prepare_planning_input(
            request,
            run_state=state,
        )

        self.assertIsInstance(prepared, PreparedPlanningInput)
        self.assertEqual(prepared.safe_message, "下午看电影")
        self.assertEqual(prepared.execution_mode, "agent")
        self.assertEqual(request["city"], "北京")
        self.assertEqual(request["district"], "朝阳区")
        self.assertIs(state.prepared_input, prepared)

    def test_fast_intent_node_records_typed_artifacts_and_memory_order(self):
        prepared = _prepared(execution_mode="fast")
        state = _running_state(execution_mode="fast")
        memory = _MemoryService()
        detector = Mock()
        detector.detect.return_value = {
            "primary": "friends",
            "prefer": ["朋友聚会"],
        }
        self.planner._fast_intent_with_llm = Mock(
            return_value={
                "hard_activity_keywords": ["电影"],
                "hard_food_keywords": ["烧烤"],
            }
        )
        self.planner._apply_message_hard_requirements = Mock(
            side_effect=lambda parsed, _message: parsed
        )

        with (
            patch(
                "app.agents.activity_planner_agent._run_observed_operation",
                side_effect=lambda _name, operation: operation(),
            ),
            patch(
                "app.agents.activity_planner_agent.get_scenario_detector",
                return_value=detector,
            ),
            patch(
                "app.agents.activity_planner_agent.get_memory_service",
                return_value=memory,
            ),
        ):
            artifacts = self.planner._run_intent_node(
                prepared,
                request={"avoid_places": ["旧地点"]},
                report=Mock(),
                run_state=state,
            )

        self.assertIsInstance(artifacts, IntentArtifacts)
        self.assertEqual(artifacts.parsed_intent["avoid_places"], ["旧地点"])
        self.assertEqual([call[0] for call in memory.calls], ["get", "record"])
        self.assertIs(state.intent_artifacts, artifacts)
        self.assertEqual(state.completed_nodes, ["intent_resolution"])
        self.assertIsNone(state.active_node)

    def test_confirmed_group_facts_override_llm_in_both_modes(self):
        for mode in ("fast", "agent"):
            with self.subTest(mode=mode):
                host = Mock()
                guessed = {"group_size": 2, "group_details": {"has_elderly": False}}
                host._fast_intent_with_llm.return_value = deepcopy(guessed)
                host._apply_message_hard_requirements.side_effect = lambda parsed, message: parsed
                detector = Mock()
                detector.detect.return_value = {"primary": "friends", "prefer": []}
                services = _services(
                    run_observed_operation=Mock(side_effect=lambda name, callback: callback()),
                    safe_parse_json=Mock(return_value=deepcopy(guessed)),
                    get_scenario_detector=Mock(return_value=detector),
                    get_memory_service=Mock(return_value=_MemoryService()),
                )
                result = PlannerNodeRuntime(host, services=services).run_intent(
                    _prepared(execution_mode=mode), report=Mock(),
                    request={"group_size": 4, "group_info": {"has_elderly": True}},
                )
                self.assertEqual(result.parsed_intent["group_size"], 4)
                self.assertTrue(result.parsed_intent["group_details"]["has_elderly"])
                self.assertEqual(detector.detect.call_args.kwargs["parsed_intent"]["group_size"], 4)

    def test_context_node_preserves_fast_and_agent_collection_branches(self):
        intent = IntentArtifacts(
            parsed_intent={"activity": "电影"},
            scenario={},
            memory_context={},
        )
        for mode in ("fast", "agent"):
            context = {
                "venue_results": "venues",
                "restaurant_results": "restaurants",
                "weather_response": "sunny",
                "availability_info": {"available": True},
                "poi_candidates": {"venues": [], "restaurants": []},
                "fast_candidate_quality": {"low": False},
                "poi_candidate_evidence": (
                    {
                        "status": "AVAILABLE",
                        "source_counts": {"amap_mcp_same_call": 2},
                        "categories": {
                            "venue": {
                                "status": "AVAILABLE",
                                "attempt_count": 1,
                                "parsed_count": 1,
                                "candidate_count": 1,
                            }
                        },
                    }
                    if mode == "agent"
                    else {}
                ),
            }
            with self.subTest(mode=mode):
                planner = object.__new__(MultiAgentActivityPlanner)
                planner._collect_planning_context_fast = Mock(return_value=context)
                planner._collect_planning_context_parallel = Mock(
                    return_value=context
                )
                state = _running_state(execution_mode=mode)
                state.completed_nodes.append("intent_resolution")

                with patch(
                    "app.agents.activity_planner_agent._run_observed_operation",
                    side_effect=lambda _name, operation: operation(),
                ):
                    artifacts = planner._run_context_node(
                        _prepared(execution_mode=mode),
                        intent,
                        request={"avoid_places": []},
                        report=Mock(),
                        run_state=state,
                    )

                self.assertIsInstance(artifacts, PlanningContextArtifacts)
                self.assertIs(state.planning_context, artifacts)
                self.assertEqual(
                    state.completed_nodes,
                    ["intent_resolution", "context_collection"],
                )
                if mode == "fast":
                    planner._collect_planning_context_fast.assert_called_once()
                    planner._collect_planning_context_parallel.assert_not_called()
                else:
                    planner._collect_planning_context_fast.assert_not_called()
                    planner._collect_planning_context_parallel.assert_called_once()

    def test_agent_context_trace_contains_counts_not_candidate_identity(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        planner._collect_planning_context_parallel = Mock(
            return_value={
                "venue_results": "sensitive agent prose",
                "restaurant_results": "restaurant prose",
                "weather_response": "sunny",
                "availability_info": {},
                "poi_candidates": {
                    "venues": [
                        {
                            "id": "private-poi-id",
                            "name": "Private Park",
                            "address": "Private Address",
                        }
                    ],
                    "restaurants": [],
                },
                "fast_candidate_quality": {},
                "poi_candidate_evidence": {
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
            }
        )
        state = _running_state(execution_mode="agent")
        state.completed_nodes.append("intent_resolution")
        trace = RunTrace(run_id="run-context-evidence", log_events=False)

        with (
            patch(
                "app.agents.activity_planner_agent._run_observed_operation",
                side_effect=lambda _name, operation: operation(),
            ),
            patch(
                "app.agents.planner_nodes.get_current_run_trace",
                return_value=trace,
            ),
        ):
            planner._run_context_node(
                _prepared(execution_mode="agent"),
                IntentArtifacts({}, {}, {}),
                request={},
                report=Mock(),
                run_state=state,
            )

        event = trace.snapshot()[0]
        serialized = str(event)
        self.assertEqual(
            event["event"],
            "planning_context_evidence_collected",
        )
        self.assertEqual(
            event["metadata"]["categories"]["venue"]["candidate_count"],
            1,
        )
        for secret in (
            "private-poi-id",
            "Private Park",
            "Private Address",
            "sensitive agent prose",
        ):
            self.assertNotIn(secret, serialized)

    def test_failed_context_node_remains_active_for_failure_location(self):
        state = _running_state(execution_mode="fast")
        state.completed_nodes.append("intent_resolution")
        self.planner._collect_planning_context_fast = Mock(
            side_effect=RuntimeError("context failed")
        )

        with patch(
            "app.agents.activity_planner_agent._run_observed_operation",
            side_effect=lambda _name, operation: operation(),
        ):
            with self.assertRaisesRegex(RuntimeError, "context failed"):
                self.planner._run_context_node(
                    _prepared(execution_mode="fast"),
                    IntentArtifacts({}, {}, {}),
                    request={},
                    report=Mock(),
                    run_state=state,
                )

        self.assertEqual(state.active_node, "context_collection")
        self.assertEqual(state.completed_nodes, ["intent_resolution"])
        self.assertIsNone(state.planning_context)

    def test_plan_generation_preserves_fast_and_agent_branches_and_snapshot(self):
        intent = IntentArtifacts(
            parsed_intent={"activity": "电影"},
            scenario={"primary": "friends"},
            memory_context={"used_labels": ["朋友聚会"]},
        )
        context = PlanningContextArtifacts(
            venue_results="venues",
            restaurant_results="restaurants",
            weather_response="sunny",
            availability_info={"available": True},
            poi_candidates={"venues": [], "restaurants": []},
            fast_candidate_quality={"low": False},
        )

        for mode in ("fast", "agent"):
            with self.subTest(mode=mode):
                planner = object.__new__(MultiAgentActivityPlanner)
                planner._create_fast_plan = Mock(
                    return_value={"plan_id": "fast-plan"}
                )
                planner._enrich_plan_reasons = Mock()
                planner._build_planner_query = Mock(return_value="planner-query")
                planner.planner_agent = object()
                planner._parse_plan_response = Mock(
                    return_value={"plan_id": "agent-plan"}
                )
                state = _running_state(execution_mode=mode)
                state.completed_nodes.extend(
                    ["intent_resolution", "context_collection"]
                )

                with (
                    patch(
                        "app.agents.activity_planner_agent._run_observed_operation",
                        side_effect=lambda _name, operation: operation(),
                    ),
                    patch(
                        "app.agents.activity_planner_agent._run_agent_observed",
                        return_value='{"plan_id": "agent-plan"}',
                    ),
                ):
                    artifacts = planner._run_plan_generation_node(
                        _prepared(execution_mode=mode),
                        intent,
                        context,
                        request={},
                        report=Mock(),
                        run_state=state,
                    )

                self.assertIsInstance(artifacts, PlanGenerationArtifacts)
                self.assertIsNot(state.plan_generation, artifacts)
                self.assertIsNot(state.plan_generation.plan, artifacts.plan)
                artifacts.plan["mutated_after_snapshot"] = True
                self.assertNotIn(
                    "mutated_after_snapshot",
                    state.plan_generation.plan,
                )
                self.assertEqual(state.completed_nodes[-1], "plan_generation")
                if mode == "fast":
                    self.assertEqual(artifacts.source, "deterministic_fast")
                    self.assertFalse(artifacts.grounding_required)
                    planner._create_fast_plan.assert_called_once()
                    planner._build_planner_query.assert_not_called()
                    self.assertEqual(
                        state.constraint_shadow.status,
                        "evaluated",
                    )
                else:
                    self.assertEqual(artifacts.source, "agent_llm")
                    self.assertTrue(artifacts.grounding_required)
                    planner._create_fast_plan.assert_not_called()
                    planner._build_planner_query.assert_called_once()
                    self.assertIsNone(state.constraint_shadow)

    def test_constraint_shadow_failure_does_not_change_fast_plan(self):
        planner = object.__new__(MultiAgentActivityPlanner)
        planner._create_fast_plan = Mock(return_value={"plan_id": "kept-plan"})
        planner._enrich_plan_reasons = Mock()
        state = _running_state(execution_mode="fast")
        state.completed_nodes.extend(["intent_resolution", "context_collection"])
        intent = IntentArtifacts({}, {}, {})
        context = PlanningContextArtifacts(
            venue_results="venues",
            restaurant_results="restaurants",
            weather_response="sunny",
            availability_info={},
            poi_candidates={"venues": [], "restaurants": []},
            fast_candidate_quality={},
        )

        with (
            patch(
                "app.agents.activity_planner_agent._run_observed_operation",
                side_effect=lambda _name, operation: operation(),
            ),
            patch(
                "app.agents.planner_nodes.adapt_fast_context_to_problem",
                side_effect=ValueError("adapter failed"),
            ),
        ):
            artifacts = planner._run_plan_generation_node(
                _prepared(execution_mode="fast"),
                intent,
                context,
                request={},
                report=Mock(),
                run_state=state,
            )

        self.assertEqual(artifacts.plan["plan_id"], "kept-plan")
        self.assertEqual(state.plan_generation.plan["plan_id"], "kept-plan")
        self.assertEqual(state.constraint_shadow.status, "failed")
        self.assertEqual(
            state.constraint_shadow.reason_code,
            "CONSTRAINT_SHADOW_FAILED",
        )

    def test_constraint_shadow_trace_is_non_span_and_contains_no_poi_identity(self):
        prepared = _prepared(execution_mode="agent")
        trace = RunTrace(run_id="run-shadow-trace", log_events=False)

        with patch(
            "app.agents.planner_nodes.get_current_run_trace",
            return_value=trace,
        ):
            artifacts = PlannerNodeRuntime._run_constraint_shadow(
                prepared=prepared,
                intent_artifacts=IntentArtifacts({}, {}, {}),
                context_artifacts=PlanningContextArtifacts(
                    venue_results="sensitive venue text",
                    restaurant_results="sensitive restaurant text",
                    weather_response="sunny",
                    availability_info={},
                    poi_candidates={},
                    fast_candidate_quality={},
                ),
                plan={"plan_id": "private-plan"},
                request={"message": "private message"},
            )

        event = trace.snapshot()[0]
        serialized = str(event)
        self.assertEqual(artifacts.status, "skipped")
        self.assertEqual(event["event"], "constraint_shadow_completed")
        self.assertNotIn("private-plan", serialized)
        self.assertNotIn("private message", serialized)
        self.assertNotIn("sensitive venue text", serialized)
        self.assertEqual(
            trace.observability_summary()["node"]["call_count"],
            0,
        )

    def test_infeasible_shadow_trace_preserves_production_selection_count(self):
        trace = RunTrace(run_id="run-infeasible-count", log_events=False)
        artifacts = ConstraintShadowArtifacts(
            status="evaluated",
            policy_version="agent-shadow-v1",
            production_candidate_ids=("amap:private-one", "amap:private-two"),
        )

        with patch(
            "app.agents.planner_nodes.get_current_run_trace",
            return_value=trace,
        ):
            PlannerNodeRuntime._emit_constraint_shadow(
                artifacts,
                _prepared(execution_mode="agent"),
            )

        event = trace.snapshot()[0]
        self.assertEqual(event["metadata"]["production_selection_count"], 2)
        self.assertNotIn("private-one", str(event))

    def test_shadow_trace_projects_identity_free_catalog_attribution(self):
        from app.agents.constraint_shadow_attribution import SelectionAttribution

        trace = RunTrace(run_id="run-attribution-trace", log_events=False)
        artifacts = ConstraintShadowArtifacts(
            status="evaluated",
            policy_version="agent-shadow-v1",
            production_candidate_ids=("amap:private-one", "amap:private-two"),
            selection_attribution=SelectionAttribution(
                catalog_attribution_code=(
                    "PRODUCTION_OUTSIDE_CONTEXT_CATALOG"
                ),
                production_catalog_member_count=0,
                production_outside_catalog_count=2,
                shadow_category_counts=(
                    ("restaurant", 1),
                    ("venue", 1),
                ),
                production_category_counts=(
                    ("restaurant", 1),
                    ("venue", 1),
                ),
                category_sequence_matches=True,
            ),
        )

        with patch(
            "app.agents.planner_nodes.get_current_run_trace",
            return_value=trace,
        ):
            PlannerNodeRuntime._emit_constraint_shadow(
                artifacts,
                _prepared(execution_mode="agent"),
            )

        metadata = trace.snapshot()[0]["metadata"]
        self.assertEqual(
            metadata["catalog_attribution_code"],
            "PRODUCTION_OUTSIDE_CONTEXT_CATALOG",
        )
        self.assertEqual(metadata["production_catalog_member_count"], 0)
        self.assertEqual(metadata["production_outside_catalog_count"], 2)
        self.assertTrue(metadata["category_sequence_matches"])
        self.assertNotIn("private-one", str(metadata))

    def test_fast_constraint_shadow_compares_real_selection_with_production(self):
        intent = IntentArtifacts(
            parsed_intent={
                "group_size": 2,
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "电影院"},
                    {"kind": "restaurant", "keyword": "烧烤"},
                ],
            },
            scenario={},
            memory_context={},
        )
        context = PlanningContextArtifacts(
            venue_results="venues",
            restaurant_results="restaurants",
            weather_response="sunny",
            availability_info={},
            poi_candidates={
                "venues": [
                    {
                        "id": "replay:fixture-one:venues:0",
                        "name": "朝阳星光影城",
                        "type": "电影院",
                        "address": "北京市朝阳区测试路1号",
                        "location": {
                            "longitude": 116.4,
                            "latitude": 39.9,
                        },
                        "keyword": "朝阳区电影院",
                    }
                ],
                "restaurants": [
                    {
                        "id": "replay:fixture-one:restaurants:0",
                        "name": "炭火烧烤店",
                        "type": "烧烤",
                        "address": "北京市朝阳区测试路2号",
                        "location": {
                            "longitude": 116.41,
                            "latitude": 39.9,
                        },
                        "keyword": "朝阳区烧烤",
                    }
                ],
            },
            fast_candidate_quality={},
        )
        plan = {
            "timeline": [
                {
                    "activity_type": "play",
                    "poi_id": "replay:fixture-one:venues:0",
                },
                {
                    "activity_type": "eat",
                    "poi_id": "replay:fixture-one:restaurants:0",
                },
            ]
        }

        artifacts = PlannerNodeRuntime._run_constraint_shadow(
            prepared=_prepared(execution_mode="fast"),
            intent_artifacts=intent,
            context_artifacts=context,
            plan=plan,
            request={},
        )

        self.assertEqual(artifacts.status, "evaluated")
        self.assertEqual(artifacts.policy_version, "fast-shadow-v2")
        self.assertEqual(artifacts.solve_result.status, "feasible")
        self.assertEqual(
            artifacts.production_candidate_ids,
            (
                "replay:fixture-one:venues:0",
                "replay:fixture-one:restaurants:0",
            ),
        )
        self.assertTrue(artifacts.selection_matches)
        self.assertEqual(artifacts.selection_comparison.code, "EXACT_MATCH")
        self.assertEqual(artifacts.selection_comparison.overlap_count, 2)
        self.assertEqual(
            artifacts.selection_attribution.catalog_attribution_code,
            "PRODUCTION_ALL_IN_CONTEXT_CATALOG",
        )
        self.assertEqual(
            artifacts.selection_attribution.production_catalog_member_count,
            2,
        )
        self.assertTrue(
            artifacts.selection_attribution.category_sequence_matches
        )
        self.assertEqual(artifacts.production_route_draft.status, "partial")
        self.assertEqual(artifacts.production_route_draft.ready_leg_count, 1)
        self.assertEqual(artifacts.shadow_route_draft.status, "partial")
        self.assertEqual(artifacts.shadow_route_draft.ready_leg_count, 1)

    def test_shadow_trace_route_readiness_is_identity_free(self):
        trace = RunTrace(run_id="run-route-readiness", log_events=False)
        problem = PlanningProblem(
            window=PlanningWindow(start_minute=840, end_minute=1080),
            requirements=(
                PlanningRequirement(
                    requirement_id="venue",
                    order=0,
                    category="venue",
                ),
            ),
            candidates=(
                PlanningCandidate(
                    candidate_id="amap:private-venue",
                    category="venue",
                    location=PlanningLocation(
                        longitude=116.4,
                        latitude=39.9,
                        source=CoordinateSource.PROVIDER_FACT,
                    ),
                ),
            ),
            origin_location=PlanningLocation(
                longitude=116.39,
                latitude=39.89,
                source=CoordinateSource.REQUEST_FACT,
            ),
        )
        draft = build_selection_route_draft(
            problem,
            ("amap:private-venue",),
            source="production",
        )
        artifacts = ConstraintShadowArtifacts(
            status="evaluated",
            policy_version="agent-shadow-v1",
            problem=problem,
            production_route_draft=draft,
            shadow_route_draft=build_selection_route_draft(
                problem,
                ("amap:private-venue",),
                source="shadow",
            ),
        )

        with patch(
            "app.agents.planner_nodes.get_current_run_trace",
            return_value=trace,
        ):
            PlannerNodeRuntime._emit_constraint_shadow(
                artifacts,
                _prepared(execution_mode="agent"),
            )

        metadata = trace.snapshot()[0]["metadata"]
        self.assertEqual(
            metadata["route_readiness"]["production"]["status"],
            "complete",
        )
        self.assertEqual(
            metadata["route_readiness"]["shadow"]["ready_leg_count"],
            1,
        )
        self.assertNotIn("private-venue", str(metadata))
        self.assertNotIn("116.4", str(metadata))

    def test_constraint_shadow_prefix_is_diagnosed_not_marked_exact(self):
        artifacts = PlannerNodeRuntime._run_constraint_shadow(
            prepared=_prepared(execution_mode="fast"),
            intent_artifacts=IntentArtifacts(
                parsed_intent={
                    "hard_trip_items": [
                        {"kind": "venue", "keyword": "电影院"},
                    ]
                },
                scenario={},
                memory_context={},
            ),
            context_artifacts=PlanningContextArtifacts(
                venue_results="venues",
                restaurant_results="restaurants",
                weather_response="sunny",
                availability_info={},
                poi_candidates={
                    "venues": [
                        {
                            "id": "replay:fixture-one:venues:0",
                            "name": "朝阳星光影城",
                            "type": "电影院",
                            "address": "北京市朝阳区测试路1号",
                            "location": {"longitude": 116.4, "latitude": 39.9},
                        }
                    ],
                    "restaurants": [],
                },
                fast_candidate_quality={},
            ),
            plan={
                "timeline": [
                    {
                        "activity_type": "play",
                        "poi_id": "replay:fixture-one:venues:0",
                    },
                    {
                        "activity_type": "eat",
                        "poi_id": "replay:fixture-one:restaurants:0",
                    },
                ]
            },
            request={},
        )

        self.assertFalse(artifacts.selection_matches)
        self.assertEqual(
            artifacts.selection_comparison.code,
            "SHADOW_SUBSEQUENCE_OF_PRODUCTION",
        )
        self.assertEqual(artifacts.selection_comparison.overlap_count, 1)

    def test_agent_grounding_does_not_rewrite_generation_snapshot(self):
        prepared = _prepared(execution_mode="agent")
        intent = IntentArtifacts(
            parsed_intent={"activity": "电影"},
            scenario={},
            memory_context={},
        )
        generated = PlanGenerationArtifacts(
            plan={"plan_id": "agent-plan", "weather_summary": "晴"},
            source="agent_llm",
            grounding_required=True,
        )
        state = _running_state(execution_mode="agent")
        state.completed_nodes.extend(
            ["intent_resolution", "context_collection", "plan_generation"]
        )
        state.plan_generation = PlanGenerationArtifacts(
            plan={"plan_id": "agent-plan", "weather_summary": "晴"},
            source="agent_llm",
            grounding_required=True,
        )
        self.planner._lock_agent_plan_to_real_pois = Mock(
            side_effect=lambda plan, *_args, **_kwargs: plan.update(
                {"grounded": True}
            )
        )
        self.planner._trim_extra_nodes_after_hard_trip = Mock()
        self.planner._build_exception_strategies = Mock(return_value=[])
        self.planner._enrich_plan_reasons = Mock()

        with patch(
            "app.agents.activity_planner_agent._run_observed_operation",
            side_effect=lambda _name, operation: operation(),
        ):
            artifacts = self.planner._run_grounding_node(
                prepared,
                intent,
                generated,
                request={},
                run_state=state,
            )

        self.assertIsInstance(artifacts, GroundingArtifacts)
        self.assertTrue(artifacts.plan["grounded"])
        self.assertNotIn("grounded", state.plan_generation.plan)
        self.assertTrue(state.grounding.plan["grounded"])
        self.assertEqual(state.completed_nodes[-1], "poi_grounding")
        self.assertEqual(state.constraint_shadow.status, "skipped")
        self.assertEqual(
            state.constraint_shadow.reason_code,
            "STRUCTURED_CANDIDATES_UNAVAILABLE",
        )

    def test_agent_shadow_evaluates_structured_context_after_grounding(self):
        prepared = _prepared(execution_mode="agent")
        intent = IntentArtifacts(
            parsed_intent={
                "group_size": 2,
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "电影院"},
                ],
            },
            scenario={},
            memory_context={},
        )
        context = PlanningContextArtifacts(
            venue_results="agent prose",
            restaurant_results="",
            weather_response="sunny",
            availability_info={},
            poi_candidates={
                "venues": [
                    {
                        "id": "amap-poi-1",
                        "name": "朝阳星光影城",
                        "type": "电影院",
                        "address": "北京市朝阳区测试路1号",
                        "location": {
                            "longitude": 116.4,
                            "latitude": 39.9,
                        },
                    }
                ],
                "restaurants": [],
            },
            fast_candidate_quality={},
            poi_candidate_evidence={"status": "AVAILABLE"},
        )
        generated = PlanGenerationArtifacts(
            plan={
                "plan_id": "agent-plan",
                "weather_summary": "晴",
                "timeline": [{"activity_type": "play"}],
            },
            source="agent_llm",
            grounding_required=True,
        )
        state = _running_state(execution_mode="agent")
        state.completed_nodes.extend(
            ["intent_resolution", "context_collection", "plan_generation"]
        )
        state.planning_context = context
        self.planner._lock_agent_plan_to_real_pois = Mock(
            side_effect=lambda plan, *_args, **_kwargs: plan["timeline"][0].update(
                {"poi_id": "amap-poi-1"}
            )
        )
        self.planner._trim_extra_nodes_after_hard_trip = Mock()
        self.planner._build_exception_strategies = Mock(return_value=[])
        self.planner._enrich_plan_reasons = Mock()

        with patch(
            "app.agents.activity_planner_agent._run_observed_operation",
            side_effect=lambda _name, operation: operation(),
        ):
            self.planner._run_grounding_node(
                prepared,
                intent,
                generated,
                context_artifacts=context,
                request={},
                run_state=state,
            )

        self.assertEqual(state.constraint_shadow.status, "evaluated")
        self.assertEqual(
            state.constraint_shadow.policy_version,
            "agent-shadow-v1",
        )
        self.assertEqual(
            state.constraint_shadow.production_candidate_ids,
            ("amap:amap-poi-1",),
        )
        self.assertTrue(state.constraint_shadow.selection_matches)
        self.assertEqual(
            state.constraint_shadow.selection_attribution.catalog_attribution_code,
            "PRODUCTION_ALL_IN_CONTEXT_CATALOG",
        )

    def test_provider_receipt_completes_only_production_route_endpoint(self):
        prepared = _prepared(execution_mode="agent")
        prepared.home_location = {
            "longitude": 116.39,
            "latitude": 39.89,
        }
        intent = IntentArtifacts(
            parsed_intent={
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "电影院"},
                ],
            },
            scenario={},
            memory_context={},
        )
        context = PlanningContextArtifacts(
            venue_results="agent prose",
            restaurant_results="",
            weather_response="sunny",
            availability_info={},
            poi_candidates={
                "venues": [
                    {
                        "id": "context-poi",
                        "name": "上下文影城",
                        "type": "电影院",
                        "address": "北京市测试路1号",
                        "location": {
                            "longitude": 116.4,
                            "latitude": 39.9,
                        },
                    }
                ],
                "restaurants": [],
            },
            fast_candidate_quality={},
            poi_candidate_evidence={"status": "AVAILABLE"},
        )
        generated = PlanGenerationArtifacts(
            plan={
                "plan_id": "agent-plan",
                "weather_summary": "晴",
                "timeline": [{"activity_type": "play"}],
            },
            source="agent_llm",
            grounding_required=True,
        )
        state = _running_state(execution_mode="agent")
        state.completed_nodes.extend(
            ["intent_resolution", "context_collection", "plan_generation"]
        )
        state.planning_context = context

        def lock(plan, *_args, receipt_sink=None, **_kwargs):
            plan["timeline"][0].update({"poi_id": "outside-poi"})
            receipt_sink(
                GroundingPlaceReceipt(
                    candidate_id="amap:outside-poi",
                    category="venue",
                    location=PlanningLocation(
                        longitude=116.42,
                        latitude=39.92,
                        source=CoordinateSource.PROVIDER_FACT,
                    ),
                )
            )

        self.planner._lock_agent_plan_to_real_pois = Mock(side_effect=lock)
        self.planner._trim_extra_nodes_after_hard_trip = Mock()
        self.planner._build_exception_strategies = Mock(return_value=[])
        self.planner._enrich_plan_reasons = Mock()

        with patch(
            "app.agents.activity_planner_agent._run_observed_operation",
            side_effect=lambda _name, operation: operation(),
        ):
            artifacts = self.planner._run_grounding_node(
                prepared,
                intent,
                generated,
                context_artifacts=context,
                request={"home_location": prepared.home_location},
                run_state=state,
            )

        self.assertEqual(len(artifacts.provider_receipts), 1)
        self.assertEqual(
            self.planner._lock_agent_plan_to_real_pois.call_args.kwargs[
                "poi_candidates"
            ],
            context.poi_candidates,
        )

        self.assertEqual(len(state.constraint_shadow.problem.candidates), 1)
        self.assertEqual(
            state.constraint_shadow.selection_attribution.catalog_attribution_code,
            "PRODUCTION_OUTSIDE_CONTEXT_CATALOG",
        )
        route = state.constraint_shadow.production_route_draft
        self.assertEqual(route.status, "complete")
        self.assertEqual(route.located_selection_count, 1)
        self.assertEqual(route.supplemental_location_count, 1)

    def test_validation_preserves_mode_specific_progress_and_typed_result(self):
        intent = IntentArtifacts(
            parsed_intent={"activity": "电影"},
            scenario={},
            memory_context={},
        )
        quality_report = {
            "passed": True,
            "score": 100,
            "issues": [],
        }

        for mode in ("fast", "agent"):
            with self.subTest(mode=mode):
                planner = object.__new__(MultiAgentActivityPlanner)
                planner._validate_plan_rules = Mock(return_value=quality_report)
                state = _running_state(execution_mode=mode)
                state.completed_nodes.extend(
                    ["intent_resolution", "context_collection", "plan_generation"]
                )
                if mode == "agent":
                    state.completed_nodes.append("poi_grounding")
                progress = Mock()
                plan = {"plan_id": f"{mode}-plan"}

                with patch(
                    "app.agents.activity_planner_agent._run_observed_operation",
                    side_effect=lambda _name, operation: operation(),
                ):
                    artifacts = planner._run_validation_node(
                        _prepared(execution_mode=mode),
                        intent,
                        plan,
                        request={},
                        report=progress,
                        run_state=state,
                    )

                self.assertIsInstance(artifacts, ValidationArtifacts)
                self.assertEqual(plan["quality_report"], quality_report)
                self.assertFalse(plan["llm_quality_report"]["enabled"])
                self.assertIsNot(state.validation, artifacts)
                self.assertEqual(state.completed_nodes[-1], "validation")
                self.assertEqual(
                    [call.args[2] for call in progress.call_args_list],
                    [84, 92, 100],
                )

    def test_failed_validation_remains_active_for_failure_location(self):
        state = _running_state(execution_mode="fast")
        state.completed_nodes.extend(
            ["intent_resolution", "context_collection", "plan_generation"]
        )
        self.planner._validate_plan_rules = Mock(
            side_effect=RuntimeError("validator failed")
        )

        with patch(
            "app.agents.activity_planner_agent._run_observed_operation",
            side_effect=lambda _name, operation: operation(),
        ):
            with self.assertRaisesRegex(RuntimeError, "validator failed"):
                self.planner._run_validation_node(
                    _prepared(execution_mode="fast"),
                    IntentArtifacts({}, {}, {}),
                    {},
                    request={},
                    report=Mock(),
                    run_state=state,
                )

        self.assertEqual(state.active_node, "validation")
        self.assertIsNone(state.validation)


if __name__ == "__main__":
    unittest.main()
