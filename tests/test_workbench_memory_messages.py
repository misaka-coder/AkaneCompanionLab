"""Explicit memory selections travel as verified metadata, not as user prose."""
import threading
import unittest
from unittest.mock import patch

from companion_v01.channels.desktop.workbench.memory_requests import WORKBENCH_REQUESTED_MEMORIES as MEMORIES
from companion_v01.channels.desktop.workbench.memory_scope import JournalReadError
from tests import test_workbench_sessions as fixture


def read_fixture(workbench, scope, agent_id, *, conversation, memory_id):
    if conversation != 'current' or memory_id not in {'one', 'two'}:
        raise JournalReadError(404, 'memory_not_found')
    return {'status': 'ready', 'card': {'memory_id': memory_id, 'node_type': 'episodic', 'title': 'Actual title',
                                       'period_label': '2026-11-22', 'summary': 'MUST NOT PERSIST'}}


def display(sid):
    return {'memory_id': sid, 'conversation': 'current', 'node_type': 'episodic', 'title': 'Actual title',
            'period_label': '2026-11-22'}


class WorkbenchMemoryMessagesTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.WorkbenchSessionTests.asyncSetUp
    asyncTearDown = fixture.WorkbenchSessionTests.asyncTearDown
    post = fixture.WorkbenchSessionTests.post
    get = fixture.WorkbenchSessionTests.get
    wait_for = fixture.WorkbenchSessionTests.wait_for

    async def test_admission_only_keeps_verified_display_metadata(self):
        values = [None, {'memory_id': 'bad', 'conversation': 'invalid-alias'},
                  {'memory_id': ' one ', 'title': 'forged', 'summary': 'forged'}, {'memory_id': 'one'},
                  {'memory_id': 'two', 'conversation': 'current'}, {'memory_id': 'extra'}]
        with patch('companion_v01.channels.desktop.workbench.memory_journal.read_card', side_effect=read_fixture) as read:
            response = await self.post('/messages', request_id='memory-ref', message='original', requested_memories=values)
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(read.call_count, 2)
        await self.wait_for(self.engine.started.is_set)
        self.assertEqual(self.engine.inputs[0]['message'], 'original')
        self.assertEqual(self.engine.inputs[0][MEMORIES], [display('one'), display('two')])
        page = (await self.get('/events')).json()
        event = next(e for e in page['events'] if e['type'] == 'input')
        self.assertEqual(event['data']['requested_memories'], [display('one'), display('two')])
        self.assertNotIn(MEMORIES, event['data'])

    async def test_unavailable_reference_is_ignored_and_history_hides_internal_key(self):
        with patch('companion_v01.channels.desktop.workbench.memory_journal.read_card', side_effect=read_fixture):
            response = await self.post('/messages', request_id='unreadable', message='ordinary',
                                       requested_memories=[{'memory_id': 'denied', 'conversation': 'group:999'}])
        self.assertEqual(response.status_code, 202, response.text)
        await self.wait_for(self.engine.started.is_set)
        self.assertNotIn(MEMORIES, self.engine.inputs[0])
        self.engine.store.add_message(profile_user_id=self.scope.profile, session_id=self.scope.session,
            character_pack_id=self.scope.character, role='user', content='history body',
            memory_metadata={MEMORIES: [{**display('one'), 'summary': 'hidden'}]})
        item = (await self.get('/history', view='conversation')).json()['messages'][-1]
        self.assertEqual(item['content'], 'history body')
        self.assertEqual(item['requested_memories'], [display('one')])
        self.assertNotIn(MEMORIES, item['memory_metadata'])

    async def test_busy_working_agent_queues_verified_memory_as_successor(self):
        started, release = threading.Event(), threading.Event()
        requests = []

        def run(request, *, cancelled):
            requests.append(request)
            if request.task == 'first':
                started.set()
                release.wait(8)
            return fixture.SubagentRunResult('succeeded', request.child_session_id, reply_text='done', summary='done')

        self.runtime.providers = fixture._providers(run)
        agent_id = (await self.post('/sessions', name='test', request_id='create')).json()['agent_id']
        first = await self.post('/messages', agent_id=agent_id, request_id='first', message='first')
        try:
            await self.wait_for(started.is_set)
            with patch('companion_v01.channels.desktop.workbench.memory_journal.read_card', side_effect=read_fixture):
                second = await self.post('/messages', agent_id=agent_id, request_id='second', message='second',
                                         requested_memories=[{'memory_id': 'one'}])
            self.assertEqual(second.status_code, 202, second.text)
            job_id = second.json()['run_id']
            self.assertNotEqual(job_id, first.json()['run_id'])
            job = self.store.get(job_id, owner=self.scope.owner)
            self.assertEqual(job.status, 'queued')
            self.assertEqual(job.payload['input_record'][MEMORIES], [display('one')])
        finally:
            release.set()
        await self.wait_for(lambda: self.store.get(job_id, owner=self.scope.owner).status == 'succeeded')
        self.assertEqual(requests[-1].input_record[MEMORIES], [display('one')])
