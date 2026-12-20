"""Exercise the real Agent adapter boundary, not a mocked agent_json function."""
import json
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from hello_agents.core.exceptions import HelloAgentsException

from app.api.routes.planning_workflow import call
from app.services.assistant_errors import AssistantModelError, model_error
from app.services.planning_workflow import agent_json


class AssistantErrorTests(unittest.TestCase):
    def test_wrapped_provider_statuses_have_safe_typed_messages(self):
        for status, code in ((401, 'MODEL_AUTH_FAILED'), (403, 'MODEL_AUTH_FAILED'),
                             (429, 'MODEL_RATE_LIMITED'), (500, 'MODEL_UNAVAILABLE')):
            with self.subTest(status=status):
                error = model_error(HelloAgentsException(f'LLM调用失败: Error code: {status} - SECRET_TOKEN'))
                self.assertEqual(error.code, code)
                self.assertNotIn('SECRET_TOKEN', str(error))
        self.assertEqual(model_error(TimeoutError()).code, 'MODEL_TIMEOUT')

    def test_real_adapter_translates_auth_and_does_not_retry(self):
        llm = Mock()
        llm.invoke.side_effect = HelloAgentsException('LLM调用失败: Error code: 401 - SECRET_TOKEN')
        with patch('app.services.llm_service.get_llm', return_value=llm):
            with self.assertRaises(AssistantModelError) as caught:
                agent_json('planning_assistant', 'test', {'current_request': {'message': 'test'}})
        self.assertEqual(caught.exception.code, 'MODEL_AUTH_FAILED')
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(llm.invoke.call_count, 1)

    def test_real_adapter_success_serializes_context(self):
        llm = Mock()
        llm.invoke.return_value = json.dumps({'reply': '可以开始', 'proposal': None})
        with patch('app.services.llm_service.get_llm', return_value=llm):
            self.assertEqual(agent_json('planning_assistant', 'test', {'readiness': {'can_plan': True}})['reply'], '可以开始')
        self.assertIn('readiness', llm.invoke.call_args.args[0][-1]['content'])

    def test_programming_errors_are_not_classified_as_provider_outage(self):
        llm = Mock()
        llm.invoke.side_effect = TypeError('internal bug')
        with patch('app.services.llm_service.get_llm', return_value=llm):
            with self.assertRaises(TypeError):
                agent_json('planning_assistant', 'test', {})

    def test_http_diagnostics_do_not_leak_provider_messages(self):
        app = FastAPI()
        def fail():
            try:
                raise HelloAgentsException('Error code: 401 - SECRET_TOKEN user chat')
            except HelloAgentsException as exc:
                raise model_error(exc) from exc
        @app.get('/probe')
        async def probe():
            return await call(fail)
        with TestClient(app) as client, self.assertLogs('app.services.assistant_errors', level='ERROR') as logs:
            response = client.get('/probe')
        detail = response.json()['detail']
        self.assertEqual(response.status_code, 503)
        self.assertEqual(detail['code'], 'MODEL_AUTH_FAILED')
        self.assertFalse(detail['retryable'])
        self.assertTrue(detail['error_id'])
        self.assertIn(detail['error_id'], '\n'.join(logs.output))
        self.assertIn('frames=', '\n'.join(logs.output))
        self.assertNotIn('SECRET_TOKEN', response.text + '\n'.join(logs.output))

    def test_internal_exception_is_logged_with_safe_reference(self):
        app = FastAPI()
        def fail():
            raise TypeError('SECRET_TOKEN user chat')
        @app.get('/probe')
        async def probe():
            return await call(fail)
        with TestClient(app) as client, self.assertLogs('app.services.assistant_errors', level='ERROR') as logs:
            response = client.get('/probe')
        self.assertEqual(response.json()['detail']['code'], 'ASSISTANT_INTERNAL_ERROR')
        self.assertNotIn('SECRET_TOKEN', response.text + '\n'.join(logs.output))
