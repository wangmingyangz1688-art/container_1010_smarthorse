"""Exercise real workflow state transitions with offline provider responses."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.models.schemas import Location
from tests import test_planning_workflow as workflow_fixtures
from tests.test_planning_evidence_recovery import spatial


class SharedVerificationPipelineTests(unittest.TestCase):
    def setUp(self):
        self.case = workflow_fixtures.PlanningWorkflowTests('test_real_replacement_preserves_other_stops_and_identity_without_old_ticket_copy')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.amap = self.case.replacement_providers()

    def run_change(self):
        change = self.case.change()
        self.case.store.claim_change(change.change_id)
        with patch('app.services.amap_service.get_amap_service', return_value=self.amap), patch(
            'app.services.memory_read.read_for_request', return_value={'selected':[],'read_id':'offline'}):
            self.case.workflow.run(change.change_id)
        return self.case.workflow.change_snapshot(self.case.session.session_id,change.change_id)

    def test_refusal_expands_search_once_without_relaxing_request(self):
        self.case.llm.side_effect = [{'keyword':'展览馆'}, {'poi_id':'','reason':'首轮暂无合适候选'},
            {'poi_id':'new-poi','reason':'补搜后确认候选匹配','estimated_cost':20}]
        result = self.run_change()
        self.assertEqual(result['phase'],'preview',result['error'])
        self.assertEqual(self.amap.search_poi.call_count,2)
        self.assertEqual(self.case.llm.call_count,3)
        self.assertEqual(self.case.store.get_session(self.case.session.session_id).confirmed_constraints,{'city':'南京'})
        self.case.assert_original_current()

    def test_measurement_rejects_far_candidate_then_previews_near_one(self):
        requirement = spatial(limit=500)
        requirement['scope']='target'
        self.case.store.update_session_context(self.case.session.session_id,confirmed_constraints={'city':'南京','requirements':{'near':requirement}})
        far = self.amap.search_poi.return_value[0].model_copy(deep=True)
        far.id='far'; far.location=Location(longitude=118.9,latitude=32.06)
        near = far.model_copy(deep=True)
        near.id='near'; near.location=Location(longitude=118.801,latitude=32.06)
        self.amap.search_poi.return_value=[far,near]
        self.amap.geocode=Mock(return_value=Location(longitude=118.8,latitude=32.06))
        self.amap.plan_route_by_coordinates.side_effect=None
        self.amap.plan_route_by_coordinates.return_value=SimpleNamespace(success=True,data={'duration_seconds':600,'distance_m':500})
        self.case.llm.side_effect=[{'keyword':'展览馆'}, {'poi_id':'far','reason':'候选一','estimated_cost':20},
                                 {'poi_id':'near','reason':'候选二','estimated_cost':20}]
        result=self.run_change()
        self.assertEqual(result['phase'],'preview',result['error'])
        self.assertEqual(result['preview_plan']['timeline'][2]['poi_id'],'near')
        check=result['preview_plan']['quality_report']['requirement_checks'][0]
        self.assertEqual(check['status'],'satisfied')
        self.assertLess(check['evidence'][0]['value'],500)
        self.case.assert_original_current()

    def test_only_bad_candidate_keeps_specific_diagnosis_not_generic_empty_pool(self):
        requirement=spatial(limit=10); requirement['scope']='target'
        self.case.store.update_session_context(self.case.session.session_id,confirmed_constraints={'city':'南京','requirements':{'near':requirement}})
        self.amap.geocode=Mock(return_value=Location(longitude=119,latitude=32.06))
        result=self.run_change()
        self.assertEqual(result['phase'],'failed')
        self.assertEqual(result['failure']['code'],'candidate_requirement_conflict')
        self.assertEqual(result['failure']['kind'],'decision')
        self.assertIn('实际条件核对',result['error'])
        self.case.assert_original_current()

    def test_provider_failure_distinct_from_successful_empty_search(self):
        from app.services.planning_decisions import PlanningServiceError
        self.amap.search_poi.side_effect=PlanningServiceError('search_timeout','服务超时')
        self.amap.search_poi_rest.side_effect=PlanningServiceError('search_timeout','服务超时')
        result=self.run_change()
        self.assertEqual(result['failure']['code'],'candidate_search_unavailable')
        self.assertTrue(result['failure']['retryable'])
        self.case.assert_original_current()


if __name__ == '__main__':
    unittest.main()
