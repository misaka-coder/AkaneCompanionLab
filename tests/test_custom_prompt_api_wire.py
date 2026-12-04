"""Authenticated desk writes reach the next model request, not a synthetic turn."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from companion_v01.channels.desktop.auth import DESKTOP_CHAT_HEADER, DesktopConversationAuth
from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.routes.workbench import build_workbench_router
from tests import test_agent_session_runtime as fixtures


class CustomPromptApiWireTests(unittest.TestCase):
    setUp = fixtures.AgentSessionRuntimeTests.setUp
    wire_jobs = fixtures.AgentSessionRuntimeTests.wire_jobs
    wire_model = fixtures.AgentSessionRuntimeTests.wire_model

    def mount(self, replies):
        self.wire_model(replies)
        self.wire_jobs()
        refs = ConversationReferenceAuthority(self.root / 'refs.key', instance_id='one')
        service = DesktopWorkbench(engine=self.engine, queue=SimpleNamespace(register_handler=lambda *a, **kw: None),
                                   references=refs, turn_requests=None)
        self.engine.desktop_workbench = service
        prefix = '/api/bots/one'
        route = prefix + '/workbench/custom-prompts'
        auth = DesktopConversationAuth(AdminWriteAuth(token='fixture', require_token=True,
            allow_loopback_without_token=False), route_prefix=prefix)
        app = FastAPI()
        app.include_router(build_workbench_router(service=service, auth=auth), prefix=prefix)
        http = TestClient(app)
        self.addCleanup(http.close)
        http.headers[DESKTOP_CHAT_HEADER] = auth.issue()['token']
        desk = dict(real_user_id='master', user_id='desk-one', character_pack_id='cecilia')
        scope = service.scope(desk)
        return http, route, desk, service, scope

    def test_template_and_active_mutations_are_quiet_and_only_change_request_tail(self):
        http, route, desk, _, scope = self.mount([{'role': 'assistant', 'content': '<line>收到。</line>'}] * 5)

        def post(action, rev, **fields):
            count = len(self.wire_requests)
            r = http.post(route, json={**desk, 'action': action, 'expected_revision': rev, **fields})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(len(self.wire_requests), count)

        def turn(index):
            line = f'Prompt integration input {index}.'
            result = self.engine.process_turn({**desk, 'client_mode': 'desktop_pet', 'message': line,
                '_memory_desktop_ref': scope.conversation_ref, 'source_message_id': f'prompt-wire-{index}'})
            self.assertFalse(result.get('_transient_final_failure'), result)
            self.assertEqual(len(self.wire_requests), index + 1)
            messages = self.wire_requests[-1]['messages']
            at = next(i for i, m in enumerate(messages) if line in str(m.get('content')))
            return str(messages[at + 1:])

        fields = dict(title='Scene', text='wire-only-lantern', keep_on_compaction=False)
        post('save_template', 0, **fields)
        self.assertNotIn(fields['text'], turn(0))
        post('apply', 0, **fields)
        self.assertIn(fields['text'], turn(1))
        self.assertNotIn(fields['text'], turn(2))  # visible in history, not appended twice
        r = http.get(route, params=desk)
        self.assertEqual(r.status_code, 200, r.text)
        ident = r.json()['active'][0]['id']
        post('update', 1, id=ident, **{**fields, 'text': 'wire-only-sunrise'})
        self.assertIn('wire-only-sunrise', turn(3))
        post('end', 2, id=ident)
        ending = turn(4)
        self.assertIn('结束', ending)
        self.assertNotIn('wire-only-sunrise', ending)
        for wire in self.wire_requests[1:]:
            self.assertEqual(wire['tools'], self.wire_requests[0]['tools'])
            self.assertEqual([m for m in wire['messages'] if m['role'] == 'system'],
                             [m for m in self.wire_requests[0]['messages'] if m['role'] == 'system'])

    def test_work_job_gets_only_its_applied_copy(self):
        http, route, desk, service, scope = self.mount([{'role': 'assistant', 'content': 'Done.'}])
        self.engine.agent_reply_senders.register('desktop_workbench', build_workbench_reply_sender(service))
        new = service.sessions.create(scope, name='Prompt scope', request_id='create', working_directory=str(self.root))
        self.assertTrue(new['ok'], new)
        agent = new['agent_id']
        for target, marker in [('', 'desk-role-only'), (agent, 'desk-work-only')]:
            response = http.post(route, json={**desk, 'agent_id': target, 'action': 'apply', 'expected_revision': 0,
                'title': 'fixture', 'text': marker, 'keep_on_compaction': False})
            self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(self.wire_requests)
        with patch.object(service, 'history_boundary', return_value=0):
            receipt = asyncio.run(service.submit(scope, agent_id=agent, text='A new working turn.', request_id='work'))
        self.assertTrue(receipt['ok'], receipt)
        self.assertTrue(self.background.wait_idle(lane='subagents', timeout=20))
        job = self.jobs.get(receipt['job_id'], owner=scope.owner)
        self.assertEqual(job.status, 'succeeded', job)
        self.assertEqual(len(self.wire_requests), 1)
        messages = self.wire_requests[0]['messages']
        idx = next(i for i, msg in enumerate(messages) if 'A new working turn.' in str(msg.get('content')))
        self.assertIn('desk-work-only', str(messages[idx+1:]))
        self.assertNotIn('desk-role-only', str(messages))
