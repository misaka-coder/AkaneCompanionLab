"""Real broker regression: script-local call counters must not be session IDs."""
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_orchestration_host import _build_real_engine, _desktop_client, _dispatch_model_call


class OrchestrationInvocationIdentityTests(unittest.TestCase):
    def test_repeated_scripts_keep_distinct_broker_requests(self):
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            try:
                for limit in (1, 2):
                    code = "return await tools.call('list_memory_conversations', {limit: " + str(limit) + "});"
                    result, _ = _dispatch_model_call(
                        engine, {'type': 'capability_invoke', 'capability_id': 'capability_exec',
                                 'arguments': {'code': code, 'timeout_seconds': 40}}, 
                        profile_user_id='alice', session_id='identity-regression',
                        now_ts=1712400000, client_context=_desktop_client())
                    payload = (result.capability_result.value if result.capability_result.has_value
                               else result.capability_result.content)
                    self.assertEqual(payload['status'], 'completed', payload)
                    value = payload['value']
                    self.assertNotIn('invocation_id_request_conflict', json.dumps(value))
                    self.assertEqual(value['status'], 'succeeded', value)
                    self.assertIsInstance(value['data']['items'], list)
            finally:
                engine.close()

    def test_automatic_command_wait_uses_distinct_poll_identities(self):
        from companion_v01.tools.orchestration.bridge import OrchestrationBridge
        original_init = OrchestrationBridge.__init__
        def short_polls(bridge, *args, **kwargs):
            kwargs['max_wait_slice_seconds'] = 1
            original_init(bridge, *args, **kwargs)
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            try:
                with patch.object(engine.tool_handlers['run_command'], '_permission_decision',
                                  return_value=SimpleNamespace(allowed=True)), patch.object(
                                      OrchestrationBridge, '__init__', short_polls):
                    result, _ = _dispatch_model_call(engine,
                        {'type':'capability_invoke','capability_id':'capability_exec',
                         'arguments':{'code': """
return await tools.call('run_command', {
  command:'Start-Sleep -Seconds 4; Write-Output AUTO_WAIT_DONE', initial_wait_seconds:1
});
""", 'timeout_seconds':40}},
                        profile_user_id='alice',session_id='automatic-wait',
                        now_ts=1712400000,client_context=_desktop_client())
                    cap = result.capability_result
                    payload = cap.value if cap.has_value else cap.content
                    self.assertEqual(payload['status'], 'completed', payload)
                    self.assertEqual(payload['value']['status'], 'succeeded', payload)
                    self.assertIn('AUTO_WAIT_DONE', json.dumps(payload['value']))
                    self.assertNotIn('invocation_id_', json.dumps(payload['value']))
            finally:
                engine.close()

    def test_failed_command_query_succeeds_but_wait_still_fails(self):
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            try:
                with patch.object(engine.tool_handlers['run_command'], '_permission_decision',
                                  return_value=SimpleNamespace(allowed=True)):
                    result, _ = _dispatch_model_call(engine,
                        {'type':'capability_invoke','capability_id':'capability_exec',
                         'arguments':{'code': """
const child = await tools.call('run_command', {command:'Write-Output EXPECTED_FAILURE; exit 7'});
const query = await tools.call('read_task_output', {task_ref:child.task_ref});
const waited = await tools.wait(child.task_ref);
return {child, query, waited};
""", 'timeout_seconds':40}},
                        profile_user_id='alice',session_id='failed-command-query',
                        now_ts=1712400000,client_context=_desktop_client())
                    cap = result.capability_result
                    payload = cap.value if cap.has_value else cap.content
                    self.assertEqual(payload['status'], 'completed', payload)
                    value = payload['value']
                    self.assertEqual(value['child']['status'], 'failed', value)
                    self.assertEqual(value['query']['status'], 'succeeded', value)
                    self.assertEqual(value['query']['data']['status'], 'failed', value)
                    self.assertEqual(value['query']['data']['exit_code'], 7, value)
                    self.assertIn('EXPECTED_FAILURE', json.dumps(value['query']['data']))
                    self.assertEqual(value['waited']['status'], 'failed', value)
                    text = result.followup_context
                    self.assertIn('脚本 completed', text)
                    self.assertIn('run_command · call · failed', text)
                    query_text = next(section for section in text.split('【子调用 ')
                                      if 'read_task_output · call · succeeded' in section)
                    self.assertIn('1 | EXPECTED_FAILURE', query_text)
                    self.assertIn('"status":"failed"', query_text)
                    self.assertIn('"exit_code":7', query_text)
            finally:
                engine.close()

    def test_command_cancel_timeout_queries_and_unknown_reference(self):
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            try:
                with patch.object(engine.tool_handlers['run_command'], '_permission_decision',
                                  return_value=SimpleNamespace(allowed=True)):
                    result, _ = _dispatch_model_call(engine,
                        {'type':'capability_invoke','capability_id':'capability_exec',
                         'arguments':{'code': """
const h = await tools.start('run_command', {command:'Start-Sleep -Seconds 30'});
await tools.cancel(h);
const cancelled = await tools.wait(h);
const cancelledQuery = await tools.call('read_task_output', {task_ref:h.task_ref});
const timed = await tools.call('run_command', {command:'Start-Sleep -Seconds 4',timeout_seconds:1});
const timedQuery = await tools.call('read_task_output', {task_ref:timed.task_ref});
const timedWait = await tools.wait(timed.task_ref);
const unknown = await tools.call('read_task_output', {task_ref:'execrun_nonexistent_acceptance'});
return {cancelled,cancelledQuery,timed,timedQuery,timedWait,unknown};
""", 'timeout_seconds':40}},
                        profile_user_id='alice',session_id='command-query-boundaries',
                        now_ts=1712400000,client_context=_desktop_client())
                    cap = result.capability_result
                    payload = cap.value if cap.has_value else cap.content
                    self.assertEqual(payload['status'], 'completed', payload)
                    value = payload['value']
                    self.assertEqual(value['cancelled']['status'], 'cancelled', value)
                    self.assertEqual(value['cancelledQuery']['status'], 'succeeded', value)
                    self.assertEqual(value['cancelledQuery']['data']['status'], 'cancelled', value)
                    self.assertEqual(value['timedQuery']['status'], 'succeeded', value)
                    self.assertEqual(value['timedQuery']['data']['status'], 'timed_out', value)
                    self.assertEqual(value['timedWait']['status'], 'failed', value)
                    self.assertNotEqual(value['timed']['status'], 'succeeded', value)
                    self.assertNotEqual(value['unknown']['status'], 'succeeded', value)
            finally:
                engine.close()

    def test_parallel_run_command_uses_distinct_requests(self):
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            try:
                with patch.object(engine.tool_handlers['run_command'], '_permission_decision',
                                  return_value=SimpleNamespace(allowed=True)):
                    for _ in range(2):
                        result, _ = _dispatch_model_call(engine,
                            {'type':'capability_invoke','capability_id':'capability_exec',
                             'arguments':{'code': """
const children = await Promise.all(['alpha','beta'].map(tag => tools.call('run_command', {command:'echo '+tag})));
const handle = await tools.start('run_command', {command:'echo started'});
const waited = await tools.wait(handle);
return {children, waited};
""", 'timeout_seconds':40}},
                            profile_user_id='alice',session_id='parallel-commands',
                            now_ts=1712400000,client_context=_desktop_client())
                        cap = result.capability_result
                        payload = cap.value if cap.has_value else cap.content
                        self.assertEqual(payload['status'], 'completed', payload)
                        for child in [*payload['value']['children'],payload['value']['waited']]:
                            self.assertEqual(child['status'], 'succeeded', child)
                        text = json.dumps(payload['value'])
                        self.assertIn('alpha', text)
                        self.assertIn('beta', text)
                        self.assertIn('started', text)
            finally:
                engine.close()

    def test_mixed_parallel_and_started_calls_across_scripts(self):
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            try:
                for _ in range(2):
                    result, _ = _dispatch_model_call(engine,
                        {'type': 'capability_invoke', 'capability_id': 'capability_exec',
                         'arguments': {'code': """
const first = await tools.call('list_memory_conversations', {limit:1});
const parallel = await Promise.all([1,2,3].map(limit => tools.call('list_memory_conversations', {limit})));
const handle = await tools.start('list_memory_conversations', {limit:4});
const waited = await tools.wait(handle);
return {first, parallel, waited};
""", 'timeout_seconds':40}},
                        profile_user_id='alice', session_id='mixed-identity',
                        now_ts=1712400000, client_context=_desktop_client())
                    cap = result.capability_result
                    payload = cap.value if cap.has_value else cap.content
                    self.assertEqual(payload['status'], 'completed', payload)
                    values = payload['value']
                    for child in [values['first'], *values['parallel'], values['waited']]:
                        self.assertEqual(child['status'], 'succeeded', child)
                    self.assertNotIn('invocation_id_', json.dumps(values))
            finally:
                engine.close()
