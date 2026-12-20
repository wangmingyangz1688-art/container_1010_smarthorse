"""Offline regressions for shared evidence, spatial measures and recoveries."""
import asyncio
import json
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from app.models.planning_requirements import PlanningRequirement
from app.domain.requirement_contract import requirement_checks
from app.services.activity_evidence import enrich_activity_evidence
from app.services.geocode_result import parse_geocodes, unique_geocode
from app.services.planning_decisions import PlanningDecisionRequired, PlanningServiceError, failure_details
from app.services.replacement_selection import select_candidate
from app.services.spatial_requirements import assess_spatial, resolve_anchors, rank_spatial_candidates
from app.services.tool_gateway import ToolOperationError, ToolResult


def stop():
    return {'item_id':'one','poi_id':'p1','activity_type':'play', 'venue_name':'真实场所', 'poi_type':'风景名胜;公园',
            'poi_grounding_status':'locked','venue_location':{'longitude':118.81,'latitude':31.93},
            'start_time':'12:00','end_time':'13:00'}


def spatial(metric='straight_line_m', relation='within', limit=2000, strength='required'):
    return PlanningRequirement(kind='spatial',values=['靠近参照地点'],source_text='希望靠近指定地点',strength=strength,
        spatial={'anchor_name':'明确校区南门','metric':metric,'relation':relation,'limit':limit,'mode':'walking'}).model_dump()


class GeocodeEvidenceTests(unittest.TestCase):
    def test_search_error_payload_is_not_an_empty_success(self):
        from app.services.amap_service import AmapService
        for response in ('{"error":"quota"}', '{"status":"0","info":"rejected"}'):
            with self.assertRaises(ToolOperationError):
                AmapService._parse_mcp_pois(response)
        self.assertEqual(AmapService._parse_mcp_pois('{"pois":[]}'), [])

    def test_both_provider_shapes_and_duplicate_coordinate(self):
        for shape in ('return','geocodes'):
            rows = parse_geocodes(json.dumps({shape:[{'location':'118.81,31.93','level':'门址'}]}))
            point = unique_geocode(rows + rows)
            self.assertEqual(point.longitude,118.81)

    def test_empty_ambiguous_invalid_and_provider_rejected_are_distinct(self):
        self.assertIsNone(unique_geocode(parse_geocodes('{"return":[]}')))
        for raw in ('{"return":[{"location":"0,0"}]}','{"error":"quota"}','not json'):
            with self.assertRaises(ToolOperationError):
                parse_geocodes(raw)
        for raw in ('{"return":[{"location":"118,32","level":"市"}]}',
                    '{"return":[{"location":"118,32"},{"location":"119,32"}]}'):
            with self.assertRaises(PlanningDecisionRequired) as e:
                unique_geocode(parse_geocodes(raw))
            self.assertEqual(e.exception.code,'address_ambiguous')

    def test_sync_and_async_service_preserve_parser_coordinate(self):
        from app.services.amap_service import AmapService
        service = AmapService.__new__(AmapService)
        def execute(**kwargs):
            return SimpleNamespace(success=True,data=kwargs['parser']('{"return":[{"location":"118,32"}]}'))
        service._mcp_gateway_execute = execute
        async def execute_async(**kwargs):
            return execute(**kwargs)
        service._mcp_gateway_execute_async = execute_async
        self.assertEqual(service.geocode('具体地点').latitude,32)
        self.assertEqual(asyncio.run(service.geocode_async('具体地点')).latitude,32)
        service._mcp_gateway_execute = lambda **kw: SimpleNamespace(success=False,error_code='timeout',retryable=True)
        with self.assertRaises(PlanningServiceError) as e:
            service.geocode('具体地点')
        self.assertTrue(failure_details(e.exception)['retryable'])


class ActivityDetailsTests(unittest.TestCase):
    def request(self,goal):
        return {'requirements':{'activity':PlanningRequirement(kind='activity',values=[goal],source_text=goal,
            capability_map={goal:'unsupported'}).model_dump()}}

    def test_unseen_activities_use_provider_details_not_phrase_dictionary(self):
        for goal,description in [('走登山步道','园内有对游客开放的登山步道'),('体验陶艺拉坯','提供陶艺拉坯体验课程'),
                                 ('攀岩体验','提供室内攀岩体验')]:
            plan, request = {'timeline':[stop()]}, self.request(goal)
            amap = Mock()
            amap.get_poi_detail.return_value = {'id':'p1','description':description}
            def interpret(payload):
                return {'assessments':[{'key':j['key'],'status':'supported','citations':[{'field':'description','quote':description}]} for j in payload['items']]}
            enrich_activity_evidence(plan,request,amap=amap,interpret=interpret)
            check = requirement_checks(plan,request)[0]
            self.assertEqual(check['status'],'satisfied',check)
            plan['timeline'][0]['poi_id'] = 'other'
            self.assertEqual(requirement_checks(plan,request)[0]['status'],'unknown')

    def test_fabricated_quote_or_wrong_provider_identity_never_passes(self):
        request = self.request('爬山')
        for raw,quote in [({'id':'other','description':'登山步道'},'登山步道'),
                          ({'id':'p1','description':'休闲绿地'},'登山步道')]:
            plan,amap = {'timeline':[stop()]},Mock()
            amap.get_poi_detail.return_value=raw
            def interpret(payload):
                return {'assessments':[{'key':j['key'],'status':'supported','citations':[{'field':'description','quote':quote}]} for j in payload['items']]}
            enrich_activity_evidence(plan,request,amap=amap,interpret=interpret)
            self.assertEqual(requirement_checks(plan,request)[0]['status'],'unknown')

    def test_generated_description_and_name_alone_not_evidence(self):
        plan,request,amap,model = {'timeline':[stop()]},self.request('爬山'),Mock(),Mock()
        plan['timeline'][0]['description']='这里提供登山路线'
        amap.get_poi_detail.return_value={'id':'p1','name':'登山乐园'}
        enrich_activity_evidence(plan,request,amap=amap,interpret=model)
        model.assert_not_called()
        self.assertEqual(requirement_checks(plan,request)[0]['status'],'unknown')

    def test_existing_category_proof_needs_no_detail_or_model_call(self):
        request = {'requirements':{'activity':PlanningRequirement(kind='activity',values=['唱歌'],source_text='唱歌',
            capability_map={'唱歌':'singing'}).model_dump()}}
        karaoke = {**stop(),'poi_type':'体育休闲服务;KTV'}
        park = {**stop(),'item_id':'park','poi_id':'park-id'}
        amap, model = Mock(), Mock()
        plan = {'timeline':[karaoke,park]}
        enrich_activity_evidence(plan,request,amap=amap,interpret=model)
        amap.get_poi_detail.assert_not_called()
        model.assert_not_called()
        self.assertEqual(requirement_checks(plan,request)[0]['status'],'satisfied')

    def test_detail_timeout_is_unknown_and_bounded(self):
        plan,request,amap = {'timeline':[stop()]},self.request('爬山'),Mock()
        amap.get_poi_detail.side_effect=TimeoutError()
        enrich_activity_evidence(plan,request,amap=amap,interpret=Mock())
        self.assertEqual(requirement_checks(plan,request)[0]['status'],'unknown')
        self.assertEqual(amap.get_poi_detail.call_count,1)


class SpatialEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.amap=Mock()
        self.anchors={'near':{'name':'校区南门','location':{'longitude':118.8,'latitude':31.93},'source':'amap_geocode'}}
        self.plan={'timeline':[stop()]}

    def test_numeric_limits_and_stale_coordinates(self):
        request={'requirements':{'near':spatial(limit=2000)}}
        assess_spatial(self.plan,request,self.amap,anchors=self.anchors)
        self.assertEqual(requirement_checks(self.plan,request)[0]['status'],'satisfied')
        self.amap.plan_route_by_coordinates.assert_not_called()
        self.plan['timeline'][0]['venue_location']['longitude']=119
        self.assertEqual(requirement_checks(self.plan,request)[0]['status'],'unknown')
        assess_spatial(self.plan,request,self.amap,anchors=self.anchors)
        self.assertEqual(requirement_checks(self.plan,request)[0]['status'],'violated')

    def test_route_minutes_not_straight_line_and_failure_not_zero(self):
        request={'requirements':{'near':spatial(metric='travel_minutes',limit=10)}}
        self.amap.plan_route_by_coordinates.return_value=SimpleNamespace(success=True,data={'duration_seconds':1200,'distance_m':500})
        assess_spatial(self.plan,request,self.amap,anchors=self.anchors)
        self.assertEqual(requirement_checks(self.plan,request)[0]['status'],'violated')
        self.amap.plan_route_by_coordinates.return_value=SimpleNamespace(success=False)
        assess_spatial(self.plan,request,self.amap,anchors=self.anchors)
        self.assertEqual(requirement_checks(self.plan,request)[0]['status'],'unknown')

    def test_closer_requires_old_plan_measured_from_same_anchor(self):
        request={'requirements':{'near':spatial(relation='closer_than_current',limit=None)}}
        old=deepcopy(self.plan)
        old['timeline'][0]['venue_location']['longitude']=118.9
        assess_spatial(self.plan,request,self.amap,anchors=self.anchors,baseline=old)
        self.assertEqual(requirement_checks(self.plan,request)[0]['status'],'satisfied')
        assess_spatial(self.plan,request,self.amap,anchors=self.anchors)
        self.assertEqual(requirement_checks(self.plan,request)[0]['status'],'unknown')

    def test_near_has_no_invented_hard_radius_and_ranks_coordinates(self):
        with self.assertRaises(ValueError):
            spatial(relation='prefer_near',limit=None)
        request={'requirements':{'near':spatial(relation='prefer_near',limit=None,strength='preferred')}}
        candidates=[{'id':'far','location':{'longitude':119,'latitude':32}}, {'id':'near','location':stop()['venue_location']}]
        self.assertEqual(rank_spatial_candidates(candidates,request,self.anchors)[0]['id'],'near')

    def test_route_mode_and_user_backed_anchor_are_required(self):
        from app.models.planning_requirements import merge_requirement_patches
        with self.assertRaises(ValueError):
            PlanningRequirement(kind='spatial',values=[],source_text='20分钟内',
                spatial={'anchor_name':'校区南门','metric':'travel_minutes','relation':'within','limit':20})
        with self.assertRaises(ValueError):
            merge_requirement_patches({}, {'near':spatial()})
        first=spatial(); first['source_text']='明确校区南门两公里内'
        saved=merge_requirement_patches({}, {'near':first})
        updated=merge_requirement_patches(saved, {'near':{'spatial':{'anchor_name':'另一校区北门'},'source_text':'改成另一校区北门'}})
        self.assertEqual(updated['near']['spatial']['limit'],2000)
        self.assertEqual(updated['near']['spatial']['relation'],'within')

    def test_unchanged_unrelated_spatial_evidence_is_retained(self):
        request={'requirements':{'near':spatial()}}
        request['requirements']['near']['scope']='one'
        assess_spatial(self.plan,request,self.amap,anchors=self.anchors)
        after=deepcopy(self.plan)
        after['timeline'].append({**stop(),'item_id':'two','poi_id':'p2'})
        assess_spatial(after,request,self.amap,anchors={},baseline=self.plan)
        self.assertEqual(requirement_checks(after,request)[0]['status'],'satisfied')

    def test_missing_anchor_needs_clarification(self):
        self.amap.geocode.return_value=None
        with self.assertRaises(PlanningDecisionRequired):
            resolve_anchors({'requirements':{'near':spatial()}},self.amap)


class SelectionRecoveryTests(unittest.TestCase):
    def call(self,llm,checkpoint):
        return select_candidate(llm,{},[{'id':'real'}],{'estimated_cost':25},checkpoint,lambda:None)

    def test_invalid_id_repaired_once_and_logged(self):
        model=Mock(side_effect=[{'poi_id':'invented'}, {'poi_id':'real','reason':'真实类别匹配','estimated_cost':25}])
        checkpoint={}
        self.assertEqual(self.call(model,checkpoint)[0]['id'],'real')
        self.assertEqual(len(checkpoint['selection_attempts']),2)

    def test_repeated_malformed_response_is_not_user_constraint_failure(self):
        model=Mock(return_value={'poi_id':'invented'})
        with self.assertRaises(PlanningServiceError) as e:
            self.call(model,{})
        self.assertEqual(e.exception.code,'invalid_candidate_selection')
        self.assertEqual(model.call_count,2)

    def test_refusal_keeps_reason_and_does_not_change_budget(self):
        checkpoint={}
        with self.assertRaises(PlanningDecisionRequired) as e:
            self.call(Mock(return_value={'poi_id':'','reason':'参考总费用可能超出本次预算'}),checkpoint)
        self.assertIn('参考总费用',str(e.exception))
        self.assertEqual(failure_details(e.exception)['kind'],'decision')
        self.assertNotIn('estimated_cost',checkpoint)

    def test_nonfinite_cost_cannot_enter_plan(self):
        with self.assertRaises(PlanningServiceError):
            self.call(Mock(return_value={'poi_id':'real','reason':'匹配','estimated_cost':float('inf')}),{})


if __name__ == '__main__':
    unittest.main()
