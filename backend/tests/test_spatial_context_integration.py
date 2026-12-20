"""The generation boundary must retain anchored search results and their order."""
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from app.agents.activity_planner_agent import MultiAgentActivityPlanner
from app.agents.run_state import IntentArtifacts
from app.models.schemas import Location, POIInfo
from app.services.spatial_requirements import rank_spatial_candidates
from tests.test_planner_nodes import _prepared, _running_state


class SpatialContextIntegrationTests(unittest.TestCase):
    def request(self):
        return {'city':'北京', 'requirements': {
            'activity': {'kind':'activity', 'values':['参观博物馆'], 'excluded':[],
                'source_text':'参观博物馆', 'scope':'all', 'strength':'required',
                'capability_map':{'参观博物馆':'museum'}},
            'near': {'kind':'spatial', 'values':['靠近校区南门'], 'source_text':'靠近校区南门',
                'scope':'all', 'strength':'preferred', 'spatial':{
                    'anchor_name':'校区南门','metric':'straight_line_m','relation':'prefer_near',
                    'mode':None,'limit':None}},
        }}

    def test_agent_and_fast_get_anchored_candidates_without_memory_and_with_memory(self):
        near=POIInfo(id='near',name='附近博物馆',type='科教文化服务;博物馆',address='校区附近1号',
                     location=Location(longitude=116.401,latitude=39.9))
        far={'id':'far','name':'原远处博物馆','location':{'longitude':116.5,'latitude':39.9},
             'type':'科教文化服务;博物馆'}
        for mode in ('agent','fast'):
            for with_memory in (False,True):
                with self.subTest(mode=mode,with_memory=with_memory):
                    context={'venue_results':'原玩乐搜索结果','restaurant_results':'原餐饮搜索结果',
                        'weather_response':'晴','availability_info':{},
                        'poi_candidates':{'venues':[deepcopy(far)],'restaurants':[]}}
                    planner=object.__new__(MultiAgentActivityPlanner)
                    planner._collect_planning_context_parallel=Mock(return_value=context)
                    planner._collect_planning_context_fast=Mock(return_value=context)
                    memory={'selected':[{'memory_id':'prefers-far'}] if with_memory else [],'prompt':''}
                    intent=IntentArtifacts(parsed_intent={},scenario={},memory_context=memory)
                    amap=Mock()
                    amap.geocode.return_value=Location(longitude=116.4,latitude=39.9)
                    amap.search_poi_rest.return_value=[near]
                    amap._poi_has_planning_evidence.return_value=True
                    # Simulate history preferring the distant place. Current
                    # spatial requirements must own the final pool order.
                    def remembered_order(_memory,candidates,*args):
                        return sorted(candidates,key=lambda c:c['id']!='far')
                    state = _running_state(execution_mode=mode)
                    state.completed_nodes.append('intent_resolution')
                    with patch('app.services.amap_service.get_amap_service',return_value=amap), patch(
                        'app.services.memory_read.rank_candidates',side_effect=remembered_order), patch(
                        'app.agents.activity_planner_agent._run_observed_operation',side_effect=lambda _name,op:op()):
                        artifacts=planner._run_context_node(_prepared(execution_mode=mode),intent,
                            request=self.request(),report=Mock(),run_state=state)
                    self.assertEqual([p['id'] for p in artifacts.poi_candidates['venues']],['near','far'])
                    self.assertIn('校区南门',artifacts.venue_results)
                    self.assertIn('不是新增活动站点',artifacts.venue_results)
                    self.assertIn('附近博物馆',artifacts.venue_results)
                    self.assertIn('路线距离或交通时间仍需按要求核验',artifacts.venue_results)
                    self.assertLess(artifacts.venue_results.index('附近博物馆'),artifacts.venue_results.index('原远处博物馆'))
                    amap.search_poi_rest.assert_called_once_with('校区南门 博物馆','北京')

    def test_one_stop_preference_does_not_reorder_the_whole_plan_pool(self):
        request=self.request()
        request['requirements']['near']['scope']='meal'
        anchors={'near':{'location':{'longitude':116.4,'latitude':39.9}}}
        candidates=[{'id':'far','location':{'longitude':116.5,'latitude':39.9}},
                    {'id':'near','location':{'longitude':116.401,'latitude':39.9}}]
        self.assertEqual(rank_spatial_candidates(candidates,request,anchors),candidates)
        self.assertEqual(rank_spatial_candidates(candidates,request,anchors,item_id='other'),candidates)
        self.assertEqual(rank_spatial_candidates(candidates,request,anchors,item_id='meal')[0]['id'],'near')


if __name__ == '__main__':
    unittest.main()
