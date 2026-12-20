"""HTTP memory-write contracts on isolated stores; no live model or map calls."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.api.routes import memory_writes
from app.services.memory_write_store import MemoryWriteStore
from app.services.planning_session_store import PlanningSessionStore
from app.services.planning_workflow import PlanningWorkflow


class MemoryWriteRouteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.memories = MemoryWriteStore(Path(temp.name) / 'memory.db')
        self.sessions = PlanningSessionStore(Path(temp.name) / 'sessions.db')
        self.session = self.sessions.create_session(user_id='user1', original_request={'message':'情侣约会'})
        self.other = self.sessions.create_session(user_id='user2', original_request={'message':'亲子出游'})
        self.plan = {'plan_id':'p1', 'scenario':{'primary':'couple_date'}, 'timeline':[
            {'item_id':'cafe', 'activity_type':'play', 'venue_name':'测试咖啡馆'},
            {'item_id':'road', 'activity_type':'transport', 'title':'步行'}]}
        self.version = self.sessions.append_plan_version(session_id=self.session.session_id, plan=self.plan)
        workflow = PlanningWorkflow(self.sessions, llm_call=lambda *args: self.fail('Feedback must not call the planner'))
        for target, value in (
            ('app.api.routes.memory_writes.PlanningWorkflow', workflow),
            ('app.api.routes.memory_writes.get_memory_write_store', self.memories),
            ('app.services.memory_feedback.get_memory_write_store', self.memories),
        ):
            patcher = patch(target, return_value=value); patcher.start(); self.addCleanup(patcher.stop)
        app = FastAPI(); app.include_router(memory_writes.router, prefix='/api')
        self.client = TestClient(app); self.addCleanup(self.client.close)
        self.base = '/api/activity/sessions/' + self.session.session_id
        self.body = {'request_id':'r1','item_id':'cafe','plan_version_id':self.version.version_id,'attitude':'like'}

    def test_receipt_and_duplicate_do_not_start_planning_or_claim_memory(self):
        first = self.client.post(self.base + '/memory-feedback', json=self.body)
        self.assertEqual(first.status_code, 200, first.text)
        result = first.json()['data']
        duplicate = self.client.post(self.base + '/memory-feedback', json=self.body).json()['data']
        self.assertEqual(result['event_id'], duplicate['event_id'])
        self.assertTrue(duplicate['duplicate'])
        self.assertFalse(self.sessions.get_session(self.session.session_id).pending_change_id)
        self.assertEqual(self.client.get(self.base + '/memories').json()['data']['preferences'], [])
        self.assertEqual(self.client.get(self.base + '/memory-feedback/' + result['event_id']).json()['data']['job']['status'], 'done')

    def test_invalid_target_version_and_payload_rejected(self):
        for changes in ({'item_id':'missing'}, {'item_id':'road'}, {'plan_version_id':'old'}, {'attitude':'fake'}, {'user_id':'other'}):
            response = self.client.post(self.base + '/memory-feedback', json={**self.body, **changes})
            self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.client.post('/api/activity/sessions/missing/memory-feedback', json=self.body).status_code,404)

    def test_reason_keeps_original_item_context_after_plan_changes(self):
        first = self.client.post(self.base + '/memory-feedback', json=self.body).json()['data']
        self.sessions.append_plan_version(session_id=self.session.session_id, plan={**self.plan,'plan_id':'p2','timeline':[]})
        response = self.client.post(self.base + '/memory-feedback', json={'request_id':'r2','parent_event_id':first['event_id'],'message':'只喜欢今天这次安排','reuse':'once'})
        self.assertEqual(response.status_code,200,response.text)
        result = response.json()['data']
        self.assertEqual(result['context']['target_name'],'测试咖啡馆')
        self.assertEqual(result['context']['plan_version_id'],self.version.version_id)
        self.assertIsNone(self.memories.claim())

    def test_feedback_status_and_reply_cannot_cross_users(self):
        event = self.client.post(self.base + '/memory-feedback',json=self.body).json()['data']['event_id']
        other = '/api/activity/sessions/' + self.other.session_id
        self.assertEqual(self.client.get(other + '/memory-feedback/' + event).status_code,422)
        self.assertEqual(self.client.post(other + '/memory-feedback',json={'request_id':'steal','parent_event_id':event,'message':'安静'}).status_code,422)

    def test_candidate_requires_confirmation_and_can_be_disabled(self):
        self.client.post(self.base + '/memory-feedback',json={**self.body,'message':'环境安静'})
        event = self.memories.claim()
        self.memories.finish(event, {'proposals':[{'subject':'咖啡馆','dimension':'环境','value':'安静','description':'喜欢安静的咖啡馆','relation':'prefer','source_quote':'环境安静'}]})
        pref = self.client.get(self.base + '/memories').json()['data']['preferences'][0]
        self.assertEqual(pref['status'],'candidate')
        self.assertFalse(self.memories.active_preferences('user1','couple_date'))
        other = '/api/activity/sessions/' + self.other.session_id
        self.assertEqual(self.client.post(other + '/memories/' + pref['id'] + '/decision',json={'action':'confirm'}).status_code,422)
        response = self.client.post(self.base + '/memories/' + pref['id'] + '/decision',json={'action':'confirm'})
        self.assertEqual(response.json()['data']['status'],'active')
        self.assertFalse(self.memories.active_preferences('user1','family_kid'))
        response = self.client.post(self.base + '/memories/' + pref['id'] + '/decision',json={'action':'delete'})
        self.assertEqual(response.json()['data']['status'],'deleted')
        self.assertFalse(self.memories.active_preferences('user1','couple_date'))
