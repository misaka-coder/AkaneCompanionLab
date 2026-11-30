"""Real orchestration task queries use the query contract, not child schemas."""
import tempfile
import unittest
from unittest.mock import patch
from capcore import CapabilityResult
from companion_v01.tools.contracts import ToolExecutionResult
from tests.test_orchestration_host import _SlowReadonlyToolHandler, _real_build_adapter_tool_handlers
from tests.test_orchestration_host import _build_real_engine, _desktop_client, _dispatch_model_call


class OrchestrationTaskReadContractTests(unittest.TestCase):
    def test_large_child_output_pages_without_business_capability_and_with_one(self):
        class Probe(_SlowReadonlyToolHandler):
            def execute(self, *, call, context):
                text = 'BEGIN_' + '分页正文\n' * 16000 + '_END'
                cap = (CapabilityResult(is_error=False, status='ok', content={'tag':call['tag']}, value={'tag':call['tag']})
                       if call['tag'] == 'structured' else
                       CapabilityResult(is_error=True, status='failed', reason='probe_failed', content={'tag':call['tag']})
                       if call['tag'] == 'failed' else None)
                return ToolExecutionResult(tool_type=self.tool_type, followup_context=text, capability_result=cap)
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            probe = Probe()
            def handlers(*args, **kwargs):
                result = dict(_real_build_adapter_tool_handlers(*args, **kwargs))
                result[probe.tool_type] = probe
                return result
            try:
                with patch('companion_v01.tools.exposure.resolution.build_adapter_tool_handlers', side_effect=handlers):
                    for tag in ('structured', 'legacy', 'failed'):
                        code = """
const child = await tools.call('demo.slow_probe', {tag:TAG});
let cursor = null;
let full = '';
let pages = 0;
do {
  const page = await tools.call('read_task_output', {task_ref:child.task_ref, ...(cursor ? {cursor}: {})});
  if (page.kind !== 'ok') return {child,page};
  full += page.data.output;
  cursor = page.data.next_cursor;
  pages++;
} while (cursor && pages < 30);
const waited = await tools.wait(child.task_ref);
return {childKind:child.kind,waitStatus:waited.status,pages,done:!cursor,starts:full.startsWith('BEGIN_'),ends:full.endsWith('_END'),length:full.length};
""".replace('TAG', repr(tag))
                        result, _ = _dispatch_model_call(engine,
                            {'type':'capability_invoke','capability_id':'capability_exec',
                             'arguments':{'code':code,'timeout_seconds':60}},
                            profile_user_id='alice',session_id='paged-query',
                            now_ts=1712400000,client_context=_desktop_client())
                        cap = result.capability_result
                        payload = cap.value if cap.has_value else cap.content
                        self.assertEqual(payload['status'], 'completed', payload)
                        value = payload['value']
                        self.assertTrue(value.get('done'), value)
                        self.assertTrue(value['starts'], value)
                        self.assertTrue(value['ends'], value)
                        self.assertGreater(value['pages'], 1, value)
                        self.assertEqual(value['childKind'], 'ok' if tag != 'failed' else 'error')
                        self.assertEqual(value['waitStatus'], 'failed' if tag == 'failed' else 'succeeded')
                        self.assertEqual(value['length'], len('BEGIN_' + '分页正文\n' * 16000 + '_END'))
            finally:
                engine.close()

    def test_terminal_child_contract_is_not_reused_as_task_query(self):
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            try:
                code = """
const child = await tools.call('list_memory_conversations', {limit: 2});
const first = await tools.call('read_task_output', {task_ref: child.task_ref});
const viewed = await tools.call('read_task_output', {task_ref: child.task_ref, output_view:'head_tail'});
return {child, first, viewed};
"""
                result, _ = _dispatch_model_call(engine,
                    {'type':'capability_invoke','capability_id':'capability_exec',
                     'arguments':{'code':code,'timeout_seconds':40}},
                    profile_user_id='alice',session_id='query-regression',
                    now_ts=1712400000,client_context=_desktop_client())
                cap = result.capability_result
                payload = cap.value if cap.has_value else cap.content
                self.assertEqual(payload['status'], 'completed', payload)
                for key in ('child', 'first', 'viewed'):
                    value = payload['value'][key]
                    self.assertEqual(value['status'], 'succeeded', value)
                for key in ('first', 'viewed'):
                    data = payload['value'][key]['data']
                    self.assertEqual(data['status'], 'succeeded')
                    self.assertIn('output', data)
                    self.assertNotIn('items', data)
                    self.assertNotIn('job_id', data)
                    self.assertNotIn('summary', data)
            finally:
                engine.close()
