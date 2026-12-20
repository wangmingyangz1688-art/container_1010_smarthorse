"""Offline regression: semantic selection is mocked, authority is not."""
from copy import deepcopy
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.services.memory_read import read_memory, search_branches, rank_candidates, finalize_memory, decision_tasks, record_search
from app.services.memory_write_store import MemoryWriteStore


def memory(id='m', **changes):
    return {"id": id, "user_id": "u", "scope": "scene", "scenario": "couple_date", "subject": "餐厅", "dimension": "菜系",
            "value": "湘菜", "relation": "prefer", "description": "约会时喜欢湘菜", "condition": "", "status": "active",
            "expires_at": None, "superseded_by": None, "updated_at": 1, "evidence_ids": ['e'], "conflicts_with": [], **changes}


def request(**changes):
    return {"message": "和女朋友吃饭，预算500元", "city": "南京", "district": "江宁", "group_size": 2, "budget_limit": 500,
            "requirements": {"meal": {"kind": "food", "values": ["吃饭"], "excluded": [], "source_text": "吃饭", "strength": "required", "scope": "all"}}, **changes}


def choice(id='m', **changes):
    return {"memory_id": id, "task_id": "meal", "applicability": "direct", "reason": "与本次用餐决策相关", "use": "search", "query": "湘菜", "evidence_field": "type", **changes}


def read(records=None, choices=None, req=None, **kwargs):
    return read_memory('u', 'couple_date', req or request(), store=Mock(active_preferences=Mock(return_value=records if records is not None else [memory()])),
                       selector=Mock(return_value={"choices": choices if choices is not None else [choice()]}), **kwargs)


def poi(id, type='餐饮服务;中餐厅', **changes):
    return {"id": id, "provider": "amap", "name": id, "type": type, "category": "restaurant", "city": "南京", "district": "江宁",
            "location": {"longitude": 118.8, "latitude": 32.0}, "average_cost": 50, **changes}


class MemoryReadTests(unittest.TestCase):
    def test_only_active_same_user_scene_or_global_records_are_eligible(self):
        records = [memory('valid'), memory('global', scope='user', scenario=''), memory('kid', scenario='family_kid'),
                   memory('foreign', user_id='other'), memory('candidate', status='candidate'), memory('old', superseded_by='new'),
                   memory('expired', expires_at=time.time()-1), memory('deleted', status='deleted')]
        selector = Mock(return_value={"choices": []})
        read_memory('u', 'couple_date', request(), store=Mock(active_preferences=Mock(return_value=records)), selector=selector)
        self.assertEqual({m['id'] for m in selector.call_args.args[0]['memories']}, {'valid', 'global'})
        self.assertNotIn('user_id', selector.call_args.args[0])

    def test_unsupported_ids_and_nonexistent_tasks_cannot_be_selected(self):
        result = read(choices=[choice('invented'), choice(task_id='coffee')])
        self.assertEqual(result['selected'], [])
        self.assertEqual(result['omitted'][0]['reason'], 'not_selected')

    def test_irrelevant_feedback_is_not_automatically_used(self):
        result = read([memory(), memory('coffee', subject='咖啡馆', dimension='环境', value='安静')],
                      [choice(), choice('coffee', applicability='irrelevant', reason='本次没有咖啡环节')])
        self.assertEqual([m['memory_id'] for m in result['selected']], ['m'])
        self.assertEqual(result['omitted'][0]['reason'], 'irrelevant')

    def test_conditions_require_current_fact_quote_not_memory_self_evidence(self):
        m = memory(condition='晚上出行时')
        self.assertEqual(read([m])['selected'], [])
        result = read([m], [choice(condition_fact='message', condition_quote='晚上')])
        self.assertEqual(result['omitted'][0]['reason'], 'condition_unverified')
        result = read([m], [choice(condition_fact='message', condition_quote='晚上')], request(message='和女朋友晚上吃饭'))
        self.assertEqual(len(result['selected']), 1)

    def test_current_explicit_exclusion_wins_without_deleting_memory(self):
        req = request(); req['requirements']['meal']['excluded'] = ['湘菜']
        result = read(req=req)
        self.assertEqual(result['selected'], [])
        self.assertEqual(result['omitted'][0]['reason'], 'conflict')

    def test_scene_wins_general_same_dimension_and_duplicates_do_not_fill_budget(self):
        result = read([memory('general', scope='user', value='清淡'), memory('scene')], [choice('general'), choice('scene')])
        self.assertEqual([m['memory_id'] for m in result['selected']], ['scene'])
        result = read([memory('a'), memory('b', evidence_ids=['e','f'])], [choice('a'), choice('b')])
        self.assertEqual([m['memory_id'] for m in result['selected']], ['b'])

    def test_unresolved_same_scope_conflict_not_decided_by_recency(self):
        result = read([memory('old'), memory('new', value='清淡', updated_at=999, conflicts_with=['old'])], [choice('old'), choice('new')])
        self.assertEqual(result['selected'], [])
        self.assertEqual({m['reason'] for m in result['omitted']}, {'unresolved_conflict'})

    def test_request_and_intent_remain_unmodified(self):
        req, intent = request(), {'hard_food_keywords': ['西餐']}
        before = deepcopy((req, intent))
        result = read(req=req, intent=intent)
        self.assertEqual((req, intent), before)
        self.assertEqual(result['stable_preferences'], [])
        self.assertEqual(result['used_labels'], [])  # selected != used

    def test_optional_query_preserves_base_and_does_not_create_missing_activity(self):
        result = read()
        self.assertEqual(search_branches(result, 'restaurant', ['餐厅']), ['餐厅', '湘菜'])
        self.assertEqual(search_branches(result, 'venue', []), [])
        self.assertEqual(result['search_branches'][0]['evidence_claim'], False)

    def test_subjective_and_avoid_memories_cannot_be_search_filters(self):
        result = read([memory(value='安静', dimension='环境')], [choice(query='安静餐厅', evidence_field='none')])
        self.assertEqual(result['selected'][0]['use'], 'rank')
        self.assertEqual(search_branches(result, 'restaurant', ['餐厅']), ['餐厅'])
        result = read([memory(relation='avoid')])
        self.assertEqual(result['selected'][0]['use'], 'rank')

    def test_no_structured_tasks_means_dialogue_only(self):
        req = request(requirements={})
        result = read(req=req, choices=[choice(task_id='draft')])
        self.assertEqual(result['selected'][0]['use'], 'clarify')
        self.assertEqual(search_branches(result, 'restaurant', ['餐厅']), ['餐厅'])

    def test_model_failure_never_falls_back_to_unfiltered_memory(self):
        result = read_memory('u', 'couple_date', request(), store=Mock(active_preferences=Mock(return_value=[memory()])), selector=Mock(side_effect=TimeoutError))
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['selected'], [])

    def test_no_memories_no_model_call(self):
        selector = Mock(side_effect=AssertionError('must not call'))
        result = read_memory('u', 'couple_date', request(), store=Mock(active_preferences=Mock(return_value=[])), selector=selector)
        selector.assert_not_called(); self.assertEqual(result['status'], 'empty')

    def test_real_provider_type_can_help_ranking_generated_prose_cannot(self):
        result = read()
        a = poi('a', description='这里是湘菜，安静', tags=['湘菜'], keyword='湘菜')
        b = poi('b', type='餐饮服务;中餐厅;湘菜')
        ranked = rank_candidates(result, [a,b], 'restaurant', request())
        self.assertEqual([p['id'] for p in ranked], ['b','a'])
        self.assertEqual([a['status'] for a in result['candidate_assessments']], ['unknown','supported'])
        self.assertEqual(result['candidate_assessments'][1]['evidence'][0]['field'], 'type')

    def test_no_evidence_does_not_mean_conflicting(self):
        result = read([memory(value='安静')], [choice(use='rank', evidence_field='none')])
        original = [poi('a', rating=5), poi('b', rating=3)]
        self.assertEqual(rank_candidates(result, original, 'restaurant', request()), original)
        self.assertTrue(all(a['status']=='unknown' for a in result['candidate_assessments']))

    def test_budget_and_distance_tiers_cannot_be_overridden_by_memory(self):
        result = read()
        original = [poi('near'), poi('far', type='湘菜', location={'longitude':119.1,'latitude':32.0})]
        req = request(home_location={'longitude':118.8,'latitude':32.0})
        self.assertEqual(rank_candidates(result, original, 'restaurant', req), original)
        original = [poi('cheap'), poi('expensive', type='湘菜', average_cost=1000)]
        self.assertEqual(rank_candidates(result, original, 'restaurant', request()), original)

    def test_explicit_requirements_still_take_precedence_in_ranking(self):
        result = read()
        req = request(); req['requirements']['meal'].update(values=['西餐'], verification='place_capability')
        original = [poi('western', type='餐饮服务;西餐厅'), poi('hunan', type='湘菜')]
        self.assertEqual(rank_candidates(result, original, 'restaurant', req), original)

    def test_explanation_separates_search_ranking_and_final_evidence(self):
        result = read(); search_branches(result, 'restaurant', ['餐厅']); record_search(result, 'restaurant', '湘菜', 'completed', 1)
        rank_candidates(result, [poi('a'),poi('b', type='湘菜')], 'restaurant', request())
        final = finalize_memory(result, {'timeline':[{'poi_id':'a','activity_type':'eat'}]})
        self.assertEqual(final['outcomes'][0]['status'], 'not_verified')
        self.assertTrue(final['outcomes'][0]['rank_changed'])
        self.assertEqual(final['outcomes'][0]['search_queries'], ['湘菜'])
        self.assertNotIn('prompt', final)
        final = finalize_memory(result, {'timeline':[{'poi_id':'b','activity_type':'eat'}]})
        self.assertEqual(final['outcomes'][0]['status'], 'supported')

    def test_read_identifier_changes_after_memory_or_requirement_update(self):
        self.assertNotEqual(read()['read_id'], read([memory(updated_at=2)])['read_id'])
        self.assertNotEqual(read()['read_id'], read(req=request(budget_limit=300))['read_id'])

    def test_many_other_scenes_do_not_hide_older_relevant_memories(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryWriteStore(Path(directory)/'memory.db')
            with store.connect() as db:
                for n in range(105):
                    db.execute("INSERT INTO memory_v2_preferences(id,user_id,scope,scenario,subject,dimension,value,relation,condition,description,status,origin,created_at,updated_at) VALUES(?, 'u', 'scene', ?, '餐厅', '菜系', '湘菜', 'prefer', '', '偏好湘菜', 'active', 'extracted', 1, ?)",
                               (str(n), 'couple_date' if n == 0 else 'family_kid', n))
            self.assertEqual([p['id'] for p in store.active_preferences('u','couple_date')], ['0'])


if __name__ == '__main__':
    unittest.main()
