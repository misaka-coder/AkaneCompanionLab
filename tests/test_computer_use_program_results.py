"""Raw computer_use values and schema: projection never parses columns-v1."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

from capcore import validate_tool_spec_result
from companion_v01.computer_use.contracts import COMPUTER_USE_TOOL_SPEC
from companion_v01.execution.broker.contracts import BrokerExecutionResult
from companion_v01.tools.execution.desktop import _satellite_result
from companion_v01.tools.orchestration.host import OrchestrationHostExecutor
from companion_v01.tools.protocol.invocation import ToolInvocation


class ComputerUseProgramResultTests(unittest.TestCase):
    def project(self, data, action='observe', status='succeeded'):
        result, envelope = _satellite_result(SimpleNamespace(),spec=COMPUTER_USE_TOOL_SPEC,
            invocation=ToolInvocation(name='computer_use',arguments={'action':action}),
            broker_result=BrokerExecutionResult(status=status, reason='' if status=='succeeded' else 'unknown_effect',data=deepcopy(data)),
            profile_user_id='owner',session_id='program')
        outcome = OrchestrationHostExecutor._normalize_dispatch_outcome(result,envelope,spec=COMPUTER_USE_TOOL_SPEC)
        return result, outcome

    def test_raw_uia_null_and_false_fixed_context_and_detail_survive(self):
        rows = [{'element_id':'e','name':'Ready','stable_identity':False,'enabled':False,'value':None},
                {'name':None,'enabled':None}]
        data = {'ok':True,'action_state':'not_started','observation_state':'partial','context_ref':'fixed-context',
                'elements':rows,'text_complete':False,'focus_evidence':{'source':'unknown'},
                'detail':{'text':'full text','text_complete':False,'children':[]}}
        result, outcome = self.project(data)
        self.assertEqual(outcome.status,'succeeded',outcome)
        self.assertEqual(outcome.data['elements'],rows)
        self.assertEqual(outcome.data['context_ref'],'fixed-context')
        self.assertEqual(outcome.data['detail'],data['detail'])
        self.assertTrue(validate_tool_spec_result(COMPUTER_USE_TOOL_SPEC,result.capability_result.value).ok)
        data['elements'][0]['value']='changed'
        self.assertIsNone(outcome.data['elements'][0]['value'])

    def test_live_windows_and_real_workflow_field_names_are_declared(self):
        for action, fields in [('list_windows', {'windows':[{'window_id':'window','title':'Editor'}], 'total':1,'next_offset':None}),
                               ('run_steps', {'workflow_id':'flow','workflow_state':'completed','workflow_kind':'verified_steps',
                                  'next_step':2,'completed_steps':2,'task_verified':False,'steps':[]})]:
            data = {'ok':True,'action_state':'not_started','observation_state':'complete', **fields}
            _, outcome = self.project(data,action=action)
            self.assertEqual(outcome.status,'succeeded',outcome)
            for key, value in fields.items():
                self.assertIn(key,COMPUTER_USE_TOOL_SPEC.output_schema['properties'])
                self.assertEqual(outcome.data[key],value)

    def test_unknown_action_is_error_evidence_not_retryable_success(self):
        data = {'ok':False,'action_state':'unknown','observation_state':'failed','context_ref':'original','reason':'unknown_effect'}
        result, outcome = self.project(data, action='click',status='execution_unknown')
        self.assertTrue(result.capability_result.is_error)
        self.assertFalse(result.capability_result.has_value)
        self.assertEqual(outcome.status,'execution_unknown')
        self.assertEqual(outcome.data['action_state'],'unknown')
