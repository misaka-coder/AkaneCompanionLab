"""HTTP, durable admission and history tests for structured skill selections."""
from dataclasses import replace
import threading
import unittest

from companion_v01.memcore_integration.branches import capture_branch_prefix
from companion_v01.skills.requested import WORKBENCH_REQUESTED_SKILLS as SKILLS
from tests import test_agent_session_runtime as agent_fixture
from tests import test_workbench_branches as branch_fixture
from tests import test_workbench_sessions as fixture


class WorkbenchSkillMessagesTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.WorkbenchSessionTests.asyncSetUp
    asyncTearDown = fixture.WorkbenchSessionTests.asyncTearDown
    post = fixture.WorkbenchSessionTests.post
    get = fixture.WorkbenchSessionTests.get
    wait_for = fixture.WorkbenchSessionTests.wait_for

    async def test_request_validation_precedes_admission(self):
        for skills in ("coding-project", {}, 7, [None], [" ", "good"], ["Bad"], ["skill:x"], ["../foo"]):
            with self.subTest(skills=skills):
                response = await self.post('/messages', request_id='validate', message='original', requested_skills=skills)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()['detail'], 'invalid_requested_skills')
        response = await self.post('/messages', request_id='validate', message='original', requested_skills=list('abcd'))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['detail'], 'too_many_requested_skills')
        self.assertFalse(self.engine.started.is_set())
        self.assertEqual((await self.get('/events')).json()['events'], [])

    async def test_role_payload_idempotency_and_public_input(self):
        body = dict(request_id='role-skills', message='original text')
        first = await self.post('/messages', **body, requested_skills=[' coding-project ', 'a.b-0_x', 'coding-project'])
        self.assertEqual(first.status_code, 202, first.text)
        run_id = first.json()['run_id']
        await self.wait_for(self.engine.started.is_set)
        self.assertEqual(self.engine.inputs[0]['message'], body['message'])
        self.assertEqual(self.engine.inputs[0][SKILLS], ['coding-project', 'a.b-0_x'])
        item = self.inbox.get_desktop_input(run_id, **self.workbench.recovery.coordinates(self.scope))
        self.assertEqual(item.payload['turn_payload'][SKILLS], ['coding-project', 'a.b-0_x'])
        replay = await self.post('/messages', **body, requested_skills=['coding-project', 'a.b-0_x'])
        self.assertEqual(replay.status_code, 202, replay.text)
        self.assertEqual(replay.json()['run_id'], run_id)
        conflict = await self.post('/messages', **body, requested_skills=['another'])
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()['reason'], 'source_event_identity_collision')
        events = (await self.get('/events')).json()['events']
        inputs = [event['data'] for event in events if event['type'] == 'input']
        self.assertEqual(len(inputs), 1)
        self.assertEqual(inputs[0]['text'], body['message'])
        self.assertEqual(inputs[0]['requested_skills'], ['coding-project', 'a.b-0_x'])
        self.assertNotIn(SKILLS, inputs[0])

    async def test_omitted_null_and_empty_have_identical_admission(self):
        body = dict(request_id='no-skill', message='plain')
        receipts = [await self.post('/messages', **body, **value) for value in
                    ({}, {'requested_skills': None}, {'requested_skills': []})]
        self.assertTrue(all(r.status_code == 202 for r in receipts))
        self.assertEqual(len({r.json()['run_id'] for r in receipts}), 1)
        await self.wait_for(self.engine.started.is_set)
        self.assertNotIn(SKILLS, self.engine.inputs[0])

    async def test_active_working_agent_queues_skill_input_as_separate_turn(self):
        started, release = threading.Event(), threading.Event()
        requests = []

        def run(request, *, cancelled):
            requests.append(request)
            if request.task == 'first':
                started.set()
                release.wait(5)
            return fixture.SubagentRunResult('succeeded', request.child_session_id, reply_text='done', summary='done')

        self.runtime.providers = fixture._providers(run)
        created = await self.post('/sessions', name='test', request_id='create')
        body = dict(agent_id=created.json()['agent_id'])
        first = await self.post('/messages', **body, request_id='first', message='first')
        self.assertEqual(first.status_code, 202, first.text)
        first_run = first.json()['run_id']
        try:
            await self.wait_for(started.is_set)
            steer = await self.post('/messages', **body, request_id='steer', message='plain followup')
            self.assertEqual(steer.status_code, 202, steer.text)
            self.assertEqual(steer.json()['run_id'], first_run)
            skill = await self.post('/messages', **body, request_id='skill', message='plain skill turn', requested_skills=['abc'])
            self.assertEqual(skill.status_code, 202, skill.text)
            skill_run = skill.json()['run_id']
            self.assertNotEqual(skill_run, first_run)
            queued = self.store.get(skill_run, owner=self.scope.owner)
            self.assertEqual(queued.status, 'queued')
            self.assertEqual(queued.payload['input_record'][SKILLS], ['abc'])
            replay = await self.post('/messages', **body, request_id='skill', message='plain skill turn', requested_skills=[' abc '])
            self.assertEqual(replay.status_code, 202, replay.text)
            self.assertEqual(replay.json()['run_id'], skill_run)
            conflict = await self.post('/messages', **body, request_id='skill', message='plain skill turn')
            self.assertEqual(conflict.status_code, 409)
            self.assertEqual([request.task for request in requests], ['first'])
            pages = (await self.get('/events', **body)).json()['events']
            skill_event = next(event for event in pages if event['type'] == 'input' and event['run_id'] == skill_run)
            self.assertEqual(skill_event['data']['requested_skills'], ['abc'])
            self.assertEqual(skill_event['data']['text'], 'plain skill turn')
        finally:
            release.set()
        await self.wait_for(lambda: self.store.get(skill_run, owner=self.scope.owner).status == 'succeeded')
        self.assertEqual([req.task for req in requests], ['first', 'plain skill turn'])
        self.assertEqual(requests[-1].input_record[SKILLS], ['abc'])


class WorkbenchSkillBranchTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = branch_fixture.WorkbenchBranchTests.asyncSetUp
    asyncTearDown = branch_fixture.WorkbenchBranchTests.asyncTearDown
    post = fixture.WorkbenchSessionTests.post
    get = fixture.WorkbenchSessionTests.get
    wait_for = fixture.WorkbenchSessionTests.wait_for

    async def test_history_and_edited_input_preserve_original_selection(self):
        row = self.engine.store.add_message(**self.coords, role='user', content='original', source_id='cut',
            memory_metadata={SKILLS: ['a', 'b']})
        history = (await self.get('/history')).json()['messages']
        self.assertEqual(history[-1]['requested_skills'], ['a', 'b'])
        self.assertEqual(history[-1]['content'], 'original')
        self.assertNotIn(SKILLS, history[-1]['memory_metadata'])
        system = self.manager._get_system(**self.coords, warm_index=False)
        core = self.manager._memcore_module
        handle = system.begin_turn(stimuli=[core.TimelineEntryInput(source_id='cut', kind='message.user',
            origin='user', turn_role='stimulus', semantic_text='original', trace_metadata={SKILLS: ['a', 'b']})])
        self.assertTrue(system.complete_turn(turn_id=handle.turn_id, semantic_text='done',
            provider_output_raw='done').completed)
        edited = await self.post('/branches', event_id=f"history:{row['seq_no']}", text='replacement', request_id='edit')
        self.assertEqual(edited.status_code, 202, edited.text)
        result = edited.json()
        await self.wait_for(lambda: self.store.get(result['run_id'], owner=self.scope.owner).status == 'succeeded')
        self.assertEqual(self.agent_inputs[0].task, 'replacement')
        self.assertEqual(self.agent_inputs[0].input_record[SKILLS], ['a', 'b'])


class WorkbenchSkillTraceTests(unittest.TestCase):
    setUp = agent_fixture.AgentSessionRuntimeTests.setUp
    wire_model = agent_fixture.AgentSessionRuntimeTests.wire_model

    def test_shared_turn_retains_skills_in_sqlite_and_native_trace_after_finalization(self):
        self.wire_model([{'role': 'assistant', 'content': 'Finished.'}])
        request = replace(self.request, task='Original user text', sender_kind='human', sender_id='desktop:alice',
            input_record={SKILLS: ['missing-skill'], 'source_message_id': 'skill-original'},
            execution_context={**self.request.execution_context, 'client_mode': 'desktop_pet', 'actor_stable_id': 'desktop:alice'})
        outcome = self.driver(request, cancelled=lambda: False)
        self.assertEqual(outcome.status, 'succeeded', outcome)
        coords = dict(profile_user_id=request.child_session_id, session_id=request.child_session_id, character_pack_id='')
        row = next(row for row in self.engine.store.get_session_messages(**coords) if row['role'] == 'user')
        self.assertEqual(row['content'], request.task)
        self.assertEqual(row['memory_metadata'][SKILLS], ['missing-skill'])
        snapshot = capture_branch_prefix(self.engine.memcore_manager, coordinates=coords, message_id='skill-original')
        self.assertEqual(snapshot['input_requested_skills'], ['missing-skill'])
        messages = self.wire_requests[0]['messages']
        self.assertNotIn('missing-skill', str([row for row in messages if row['role'] == 'user']))
