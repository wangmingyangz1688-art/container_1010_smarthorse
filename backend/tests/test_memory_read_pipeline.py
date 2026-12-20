"""Entry-point integration with fake model and map provider; no live services."""
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch
try:
    from . import test_planning_workflow as workflow_fixture
    from . import test_planner_context as context_fixture
    from . import test_memory_read as fixtures
except ImportError:
    import test_planning_workflow as workflow_fixture
    import test_planner_context as context_fixture
    import test_memory_read as fixtures
from app.services.memory_read import read_memory, empty_context, rank_candidates


class MemoryReadPipelineTests(unittest.TestCase):
    def workflow(self):
        case = workflow_fixture.PlanningWorkflowTests('test_real_replacement_preserves_other_stops_and_identity_without_old_ticket_copy')
        case.setUp(); self.addCleanup(case.doCleanups)
        return case

    def test_chat_uses_separate_read_ledger_without_mutating_confirmed_facts(self):
        case = self.workflow()
        case.llm.side_effect = None
        case.llm.return_value = {'reply':'之前你偏好湘菜，这次也可以作为参考。','proposal':None}
        ledger = fixtures.read()
        before = deepcopy(case.store.get_session(case.session.session_id).confirmed_constraints)
        with patch('app.services.memory_read.read_for_request', return_value=ledger) as read:
            answer = case.workflow.chat(case.session.session_id, '有什么建议')
        self.assertEqual(case.llm.call_args.args[2]['memory_context']['read_id'], ledger['read_id'])
        self.assertEqual(answer['memory_context']['read_id'], ledger['read_id'])
        self.assertNotIn('prompt', answer['memory_context'])
        self.assertEqual(case.store.get_session(case.session.session_id).confirmed_constraints, before)
        self.assertIsNone(answer['proposal'])
        read.assert_called_once()

    def test_fast_optional_search_failure_retains_original_candidates(self):
        runtime, host, services, amap, _ = context_fixture._runtime()
        ledger = fixtures.read()
        def search(query, city, **kwargs):
            if '湘菜' in query:
                raise TimeoutError('optional search unavailable')
            return [{'id': query, 'name': query+'测试店', 'address':'测试地址', 'location':{'longitude':118.8,'latitude':32.0}}]
        amap.search_poi_rest.side_effect = search
        result = runtime.collect_planning_context_fast('南京','江宁', {'_memory_read_context':ledger}, '12:00', [], Mock())
        self.assertEqual(len(result['poi_candidates']['restaurants']), 1)
        queries = [c.args[0] for c in amap.search_poi_rest.call_args_list]
        self.assertIn('江宁餐厅', queries); self.assertIn('江宁湘菜', queries)
        self.assertEqual(ledger['search_branches'][0]['status'], 'failed')

    def test_agent_search_retains_hard_queries_and_adds_only_optional_branch(self):
        runtime, host, _, _, _ = context_fixture._runtime()
        ledger = fixtures.read()
        intent = {'hard_food_keywords':['西餐'],'_memory_read_context':ledger}
        runtime.search_restaurants('南京', '江宁', intent)
        calls = host._run_cached_agent_search.call_args_list
        self.assertTrue(any('西餐' in c.args[0] for c in calls))
        self.assertTrue(any('湘菜' in c.args[0] for c in calls))
        self.assertEqual(intent['hard_food_keywords'], ['西餐'])
        self.assertEqual(ledger['search_branches'][0]['status'], 'attempted')

    def test_replacement_uses_ledger_and_optional_failure_never_discards_baseline(self):
        case = self.workflow(); change = case.change(); case.store.claim_change(change.change_id)
        amap = case.replacement_providers()
        m = fixtures.memory(subject='展馆', dimension='类别', value='艺术馆')
        ledger = read_memory('u','couple_date',case.request,target=case.version.plan['timeline'][2],
            store=Mock(active_preferences=Mock(return_value=[m])),
            selector=Mock(return_value={'choices':[fixtures.choice(task_id='target',query='艺术馆')]}))
        baseline = amap.search_poi.return_value
        def search(query, city, **kwargs):
            if '艺术馆' in query:
                raise TimeoutError('optional unavailable')
            return baseline
        amap.search_poi.side_effect = search
        with patch('app.services.memory_read.read_for_request',return_value=ledger), patch('app.services.amap_service.get_amap_service',return_value=amap):
            case.workflow.run(change.change_id)
        state = case.store.workflow(change.change_id)
        self.assertEqual(state['phase'],'preview',state['error'])
        plan = state['checkpoint']['preview_plan']
        self.assertEqual(plan['timeline'][2]['poi_id'],'new-poi')
        self.assertEqual(plan['timeline'][2]['expected_keyword'],'美术馆')
        self.assertEqual(plan['memory_context']['read_id'],ledger['read_id'])
        self.assertEqual(case.llm.call_args.args[2]['memory_context']['read_id'],ledger['read_id'])
        self.assertEqual(len([i for i in plan['timeline'] if i['activity_type']!='transport']),3)
        case.assert_original_current()

    def test_bad_optional_candidate_data_does_not_break_planning(self):
        ledger = fixtures.read()
        candidates = [fixtures.poi('broken',location={'longitude':'not-a-number','latitude':32})]
        self.assertEqual(rank_candidates(ledger,candidates,'restaurant',fixtures.request()), candidates)
        self.assertEqual(ledger['ranking_status'],'unavailable')

    def test_compatible_preferences_are_not_mistaken_for_conflict(self):
        result = fixtures.read([fixtures.memory('a'),fixtures.memory('b',value='烧烤')], [fixtures.choice('a'),fixtures.choice('b',query='烧烤')])
        self.assertEqual({i['memory_id'] for i in result['selected']}, {'a','b'})


if __name__ == '__main__':
    unittest.main()

    def test_changed_memory_invalidates_dependent_resume_decisions_only(self):
        from app.services.planning_replacement import refresh_memory_checkpoint
        old = fixtures.read()
        checkpoint = {'memory_context': old, 'candidates': ['old'], 'selected_id':'old',
                      'route_-1': {'minutes':5}, 'route_1': {'minutes':6},
                      'search_keyword':'餐厅', 'route_input':{'origin':'user-approved'}}
        refresh_memory_checkpoint(checkpoint, deepcopy(old))
        self.assertIn('selected_id', checkpoint)
        stopped = empty_context('couple_date'); stopped['read_id'] = 'new'
        refresh_memory_checkpoint(checkpoint, stopped)
        for key in ('candidates', 'selected_id', 'route_-1', 'route_1'):
            self.assertNotIn(key, checkpoint)
        self.assertEqual(checkpoint['search_keyword'], '餐厅')
        self.assertEqual(checkpoint['route_input'], {'origin':'user-approved'})

    def test_selection_unavailable_on_resume_cannot_reuse_old_choice(self):
        from app.services.planning_replacement import refresh_memory_checkpoint
        ledger = fixtures.read()
        checkpoint = {'memory_context':ledger, 'selected_id':'old'}
        failed = deepcopy(ledger); failed.update(selected=[],status='unavailable')
        refresh_memory_checkpoint(checkpoint, failed)
        self.assertNotIn('selected_id', checkpoint)
