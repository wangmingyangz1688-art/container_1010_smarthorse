"""Offline regressions for missing endpoints, bounded retries and resumption."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.services.planning_route_input import route_needs, RouteQueryError, RouteFeasibilityError
from app.services.planning_replacement import update_adjacent_routes
from app.services.planning_workflow import PlanningWorkflow
from app.services.planning_session_store import PlanningSessionStore, PlanVersionConflict
from app.services.amap_service import AmapService
from app.services.tool_gateway import ToolOperationError
from tests.test_planning_workflow import original_plan


class RouteInputTests(unittest.TestCase):
    def setUp(self):
        self.plan = original_plan()
        self.request = {"city": "南京", "message": "看展", "start_time": "09:00", "duration_hours": 5}
        self.amap = Mock()
        self.amap.plan_route_by_coordinates.return_value = SimpleNamespace(success=True, data={"duration_seconds": 600, "distance_m": 500})

    def test_first_stop_missing_origin_and_mixed_mode_require_explicit_input(self):
        self.plan["timeline"] = self.plan["timeline"][1:]
        self.plan["timeline"][0]["transportation"] = "步行/打车"
        needs = route_needs(self.plan, "target", self.request, {})
        self.assertEqual({n["field"] for n in needs}, {"departure", "departure_mode"})
        self.assertEqual(route_needs(self.plan, "target", self.request, {"departure_policy": "omit"}), [])

    def test_omit_boundary_keeps_other_activity_and_uses_coordinate_route(self):
        self.plan["timeline"] = self.plan["timeline"][1:]
        other = deepcopy(self.plan["timeline"][-1])
        update_adjacent_routes(self.amap, self.plan, 1, self.request, {"route_input": {"departure_policy": "omit"}})
        self.assertEqual(self.plan["timeline"][0]["item_id"], "target")
        self.assertEqual(self.plan["start_time"], "10:10")
        self.assertEqual(self.plan["timeline"][-1], other)
        self.amap.plan_route_by_coordinates.assert_called_once()
        self.amap.plan_route.assert_not_called()

    def test_last_stop_missing_return_can_be_explicitly_excluded(self):
        self.plan["timeline"] = self.plan["timeline"][:-1]
        needs = route_needs(self.plan, "target", self.request, {})
        self.assertEqual(needs[0]["field"], "return")
        update_adjacent_routes(self.amap, self.plan, 2, self.request, {"route_input": {"return_policy": "omit"}})
        self.assertEqual(self.plan["timeline"][-1]["item_id"], "target")
        self.assertEqual(self.plan["end_time"], "12:00")

    def test_driving_uses_known_coordinates_not_geocoding_again(self):
        self.plan["timeline"][1]["transportation"] = "打车"
        update_adjacent_routes(self.amap, self.plan, 2, self.request, {})
        self.assertEqual(self.amap.plan_route_by_coordinates.call_args_list[0].kwargs, {"route_type": "driving"})
        self.amap.geocode.assert_not_called()

    def test_transient_failure_retries_only_twice_and_preserves_checkpoint(self):
        self.amap.plan_route_by_coordinates.return_value = SimpleNamespace(success=False, data=None, retryable=True, error_code="TOOL_TIMEOUT")
        with self.assertRaises(RouteQueryError) as err:
            update_adjacent_routes(self.amap, self.plan, 2, self.request, {})
        self.assertTrue(err.exception.retryable)
        self.assertEqual(self.amap.plan_route_by_coordinates.call_count, 2)

    def test_invalid_response_is_not_repeated(self):
        self.amap.plan_route_by_coordinates.return_value = SimpleNamespace(success=False, data=None, retryable=False, error_code="TOOL_INVALID_RESPONSE")
        with self.assertRaises(RouteQueryError):
            update_adjacent_routes(self.amap, self.plan, 2, self.request, {})
        self.amap.plan_route_by_coordinates.assert_called_once()

    def test_too_long_travel_is_candidate_failure(self):
        self.amap.plan_route_by_coordinates.return_value.data["duration_seconds"] = 7200
        with self.assertRaises(RouteFeasibilityError):
            update_adjacent_routes(self.amap, self.plan, 2, self.request, {})

    def test_empty_and_error_routes_are_not_success(self):
        for raw in ({"error": "no geocoding results"}, {"route": {"paths": []}}, {"route": {"paths": [{"distance": 100, "duration": 0}]}}):
            with self.subTest(raw=raw), self.assertRaises(ToolOperationError):
                AmapService._parse_mcp_route(json.dumps(raw), "driving")

    def test_coordinate_driving_contract(self):
        service = AmapService()
        with patch.object(service, "_mcp_gateway_execute", return_value="result") as execute:
            self.assertEqual(service.plan_route_by_coordinates(118.7, 32.1, 118.8, 32.2, route_type="driving"), "result")
        self.assertEqual(execute.call_args.kwargs["tool_name"], "maps_direction_driving_by_coordinates")

    def test_waiting_input_persists_no_search_and_resume_reuses_change(self):
        with TemporaryDirectory() as folder:
            store = PlanningSessionStore(Path(folder) / "sessions.db")
            session = store.create_session(user_id="test", original_request=self.request)
            self.plan["timeline"] = self.plan["timeline"][1:]
            version = store.append_plan_version(session_id=session.session_id, plan=self.plan)
            change = store.create_change_request(session_id=session.session_id, operation="replace_item", base_plan_version_id=version.version_id, target_item_id="target")
            workflow = PlanningWorkflow(store, llm_call=Mock())
            store.claim_change(change.change_id)
            workflow.run(change.change_id)
            self.assertEqual(store.workflow(change.change_id)["phase"], "waiting_input")
            workflow.llm_call.assert_not_called()
            reopened = PlanningSessionStore(store.path)
            self.assertEqual(reopened.workflow(change.change_id)["phase"], "waiting_input")
            with self.assertRaises(ValueError):
                reopened.commit_change(change.change_id)
            reopened.supply_route_input(change.change_id, {"departure_policy": "omit"})
            self.assertTrue(reopened.claim_change(change.change_id))
            self.assertEqual(reopened.workflow(change.change_id)["checkpoint"]["route_input"]["departure_policy"], "omit")
            self.assertEqual(reopened.get_current_plan_version(session.session_id).version_id, version.version_id)
            reopened.cancel_workflow(change.change_id)
            with self.assertRaises(PlanVersionConflict):
                reopened.supply_route_input(change.change_id, {"departure_policy": "omit"})

    def test_assistant_receives_execution_failure_details(self):
        with TemporaryDirectory() as folder:
            store = PlanningSessionStore(Path(folder) / "sessions.db")
            session = store.create_session(user_id="test", original_request=self.request)
            version = store.append_plan_version(session_id=session.session_id, plan=self.plan)
            change = store.create_change_request(session_id=session.session_id, operation="replace_item", base_plan_version_id=version.version_id, target_item_id="target")
            store.claim_change(change.change_id)
            store.save_checkpoint(change.change_id, {"stage": "等待补充", "input_required": [{"field": "departure", "message": "缺出发位置"}], "selected_id": "saved"}, "waiting_input")
            llm = Mock(return_value={"reply": "请补充出发位置", "proposal": None})
            PlanningWorkflow(store, llm_call=llm).chat(session.session_id, "为什么不能换？")
            context = llm.call_args.args[2]
            self.assertEqual(context["execution_state"]["phase"], "waiting_input")
            self.assertEqual(context["execution_state"]["input_required"][0]["field"], "departure")
