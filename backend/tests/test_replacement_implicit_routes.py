"""Adjacent activities need a real route even when the display omitted a leg."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.services.planning_route_input import route_needs, RouteQueryError, RouteFeasibilityError
from app.services.planning_replacement import update_adjacent_routes


def stop(identity, start, end, longitude, mode=""):
    return {"item_id": identity, "activity_type": "eat" if identity == "meal" else "extra",
            "venue_name": identity, "start_time": start, "end_time": end,
            "venue_location": {"longitude": longitude, "latitude": 31.9298},
            "transportation": mode, "estimated_cost": 20}


class ImplicitRouteTests(unittest.TestCase):
    def setUp(self):
        self.plan = {"timeline": [stop("meal", "11:50", "13:00", 118.82),
                                  stop("mall", "13:00", "15:00", 118.83, "步行")]}
        self.amap = Mock()
        self.amap.plan_route_by_coordinates.return_value = SimpleNamespace(
            success=True, data={"duration_seconds": 600, "distance_m": 500})

    def test_preflight_accepts_implicit_route_without_mutating_original(self):
        before = deepcopy(self.plan)
        self.assertEqual(route_needs(self.plan, "meal", {}, {}), [])
        self.assertEqual(self.plan, before)

    def test_queries_and_inserts_route_preserving_neighbor_and_target_identity(self):
        mall = deepcopy(self.plan["timeline"][1])
        update_adjacent_routes(self.amap, self.plan, 0, {}, {})
        meal, route, after = self.plan["timeline"]
        self.assertEqual(meal["item_id"], "meal")
        self.assertEqual(meal["end_time"], "12:50")
        self.assertEqual(after, mall)
        self.assertEqual((route["activity_type"], route["start_time"], route["end_time"]),
                         ("transport", "12:50", "13:00"))
        self.assertEqual(route["route_source"], "amap")
        from app.models.schemas import TimelineItem
        TimelineItem.model_validate(route)
        self.amap.plan_route_by_coordinates.assert_called_once_with(118.82,31.9298,118.83,31.9298)

    def test_ambiguous_mode_prompts_instead_of_assuming_walking(self):
        self.plan["timeline"][1]["transportation"] = ""
        self.assertEqual([n["field"] for n in route_needs(self.plan,"meal",{},{})], ["return_mode"])
        self.assertEqual(route_needs(self.plan,"meal",{},{"return_mode":"driving"}), [])
        update_adjacent_routes(self.amap,self.plan,0,{}, {"route_input":{"return_mode":"driving"}})
        self.assertEqual(self.amap.plan_route_by_coordinates.call_args.kwargs,{"route_type":"driving"})

    def test_internal_route_cannot_be_omitted_by_boundary_choice(self):
        self.plan["timeline"][1]["venue_location"] = {}
        with self.assertRaisesRegex(ValueError, "坐标"):
            route_needs(self.plan,"meal",{}, {"return_policy":"omit"})

    def test_both_missing_legs_are_inserted_without_index_drift(self):
        before = stop("before", "10:00", "11:40", 118.81)
        self.plan["timeline"][0]["transportation"] = "步行"
        self.plan["timeline"].insert(0,before)
        frozen = deepcopy([before,self.plan["timeline"][-1]])
        update_adjacent_routes(self.amap,self.plan,1,{}, {})
        self.assertEqual([i["activity_type"] for i in self.plan["timeline"]],
                         ["extra","transport","eat","transport","extra"])
        self.assertEqual([self.plan["timeline"][0],self.plan["timeline"][-1]], frozen)
        self.assertEqual(self.amap.plan_route_by_coordinates.call_count,2)

    def test_query_failure_never_inserts_estimated_leg(self):
        before = deepcopy(self.plan)
        self.amap.plan_route_by_coordinates.return_value = SimpleNamespace(success=False,retryable=False,error_code="unavailable")
        with self.assertRaises(RouteQueryError):
            update_adjacent_routes(self.amap,self.plan,0,{}, {})
        self.assertEqual(self.plan,before)

    def test_insufficient_stay_still_rejects_candidate(self):
        self.amap.plan_route_by_coordinates.return_value.data["duration_seconds"] = 3600
        with self.assertRaises(RouteFeasibilityError):
            update_adjacent_routes(self.amap,self.plan,0,{}, {})
        self.assertFalse(any(i["activity_type"]=="transport" for i in self.plan["timeline"]))

    def test_full_replacement_previews_new_routes_and_keeps_locked_neighbors(self):
        from tests import test_planning_workflow as fixtures
        case = fixtures.PlanningWorkflowTests('test_real_replacement_preserves_other_stops_and_identity_without_old_ticket_copy')
        case.setUp()
        self.addCleanup(case.doCleanups)
        plan = deepcopy(case.version.plan)
        plan['timeline'] = [i for i in plan['timeline'] if i['activity_type'] != 'transport']
        for i in plan['timeline'][1:]:
            i['transportation'] = '步行'
        case.version = case.store.append_plan_version(session_id=case.session.session_id, plan=plan)
        case.store.update_session_context(case.session.session_id, locked_item_ids=['before','after'])
        change = case.change()
        case.store.claim_change(change.change_id)
        amap = case.replacement_providers()
        with patch('app.services.amap_service.get_amap_service',return_value=amap), patch(
                'app.services.memory_read.read_for_request',return_value={'selected':[],'read_id':'offline'}):
            case.workflow.run(change.change_id)
        snapshot = case.workflow.change_snapshot(case.session.session_id,change.change_id)
        self.assertEqual(snapshot['phase'],'preview',snapshot['error'])
        preview = snapshot['preview_plan']
        self.assertEqual(preview['timeline'][0],case.version.plan['timeline'][0])
        self.assertEqual(preview['timeline'][-1],case.version.plan['timeline'][-1])
        self.assertEqual(preview['timeline'][2]['poi_id'],'new-poi')
        self.assertEqual([i['activity_type'] for i in preview['timeline']],
                         ['play','transport','play','transport','eat'])
        self.assertEqual(case.store.get_current_plan_version(case.session.session_id).version_id,case.version.version_id)
        new_rows = [d for d in snapshot['diff'] if d['before'] is None]
        self.assertEqual(len(new_rows),2)
        self.assertTrue(all(d['after']['activity_type']=='transport' for d in new_rows))
