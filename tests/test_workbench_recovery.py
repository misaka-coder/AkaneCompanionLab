"""Recovery projections/control use real original Jobs/inbox and authenticated ASGI."""
from companion_v01.prompts.contracts import ContextRequest
import time
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.generation.retry import GenerationRetryMixin, RETRY_WAIT_SOURCE_ID, generation_scope
from companion_v01.jobs.observations import observation_scope
from companion_v01.model_runtime.failures import ModelFailure
from companion_v01.model_runtime.retry import RequestBudget, RetryDecision, request_budget_scope
from tests import test_workbench_sessions as fixtures
from tests import test_agent_job_recovery_store as store_fixtures
from tests.test_host_subagent_jobs import _HoldingBackgroundTasks


class WorkbenchRecoveryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.WorkbenchSessionTests.asyncSetUp
    asyncTearDown = fixtures.WorkbenchSessionTests.asyncTearDown
    post = fixtures.WorkbenchSessionTests.post
    get = fixtures.WorkbenchSessionTests.get
    wait_for = fixtures.WorkbenchSessionTests.wait_for

    async def queued(self):
        return await self.queue.enqueue(session_key='owner\0desktop', profile_user_id='owner',
            session_id='desktop', source='desktop_pet', source_event_id='queued', kind='turn',
            payload={'turn_payload': {**self.identity, 'message': 'queued'}}, schedule=False)

    async def test_idle_and_queued_cas_stop_never_execute_or_expose_token(self):
        idle = (await self.get('/state')).json()
        self.assertEqual(idle['status'], 'idle')
        self.assertFalse(idle['maintenance']['available'])
        receipt = await self.queued()
        state = (await self.get('/state')).json()
        self.assertEqual(state['run_id'], receipt['item_id'])
        self.assertEqual(state['origin'], 'desktop_pet')
        for epoch, revision in ((True, state['state_revision']), (1, state['state_revision']),
                                (state['execution_epoch'], 'stale')):
            response = await self.post('/stop', run_id=state['run_id'],
                expected_execution_epoch=epoch, expected_revision=revision)
            self.assertTrue(response.status_code == 400 or not response.json()['ok'])
        ticket = dict(run_id=state['run_id'], expected_execution_epoch=state['execution_epoch'],
                      expected_revision=state['state_revision'])
        self.assertTrue((await self.post('/stop', **ticket)).json()['ok'])
        self.assertFalse((await self.post('/stop', **ticket)).json()['ok'])
        self.assertFalse(self.engine.inputs)
        self.assertNotIn('claim_token', str(state))
        self.assertNotIn('control_id', str(state))

    async def test_live_retry_is_reopened_from_exact_run_and_epoch_then_cleared(self):
        receipt = (await self.post('/messages', message='slow', request_id='retry')).json()
        await self.wait_for(self.engine.started.is_set)
        state = (await self.get('/state')).json()
        facts = dict(stage='retrying', reason='temporary_service_failure', last_failure={'kind':'http_status', 'status_code':503},
            actual_attempts=2, attempts_basis='sdk_admissions', next_retry_at=None,
            logical_request_id='request-one', wait_id='wait-one', wait_order=1,
            wait_source_id=RETRY_WAIT_SOURCE_ID)
        sink = self.workbench.observer(self.scope, '', receipt['run_id'], epoch=state['execution_epoch'])
        sink('model_retry', facts, '')
        again = (await self.get('/state')).json()
        self.assertEqual(again['recovery']['stage'], 'retrying')
        self.assertEqual(again['recovery']['actual_attempts'], 2)
        self.assertEqual(again['state_revision'], state['state_revision'])
        late = self.workbench.observer(self.scope, '', receipt['run_id'], epoch=999)
        late('model_retry', {**facts, 'stage':'retry_wait_ended'}, '')
        self.assertEqual((await self.get('/state')).json()['recovery']['stage'], 'retrying')
        self.workbench.record(self.scope, '', receipt['run_id'], 'stale-epoch', 'model_retry',
                              {**facts, 'execution_epoch':999})
        self.assertEqual((await self.get('/state')).json()['recovery']['stage'], 'retrying')
        sink('model_retry', {**facts, 'stage':'retry_wait_ended', 'next_retry_at':None}, '')
        self.assertEqual((await self.get('/state')).json()['recovery']['stage'], 'running')
        with patch.object(self.store, 'agent_view_events', side_effect=sqlite3.OperationalError('locked')):
            unavailable = await self.get('/state')
        self.assertEqual(unavailable.status_code, 200)
        self.assertEqual(unavailable.json()['state_revision'], state['state_revision'])
        self.assertEqual(unavailable.json()['recovery']['stage'], 'running')

    async def test_wait_identity_out_of_order_four_calls_and_store_reopen(self):
        from companion_v01.channels.desktop.workbench.recovery import WorkbenchRecovery
        from companion_v01.jobs.store.service import HostJobStore
        receipt = (await self.post('/messages', message='slow', request_id='wait-identities')).json()
        await self.wait_for(self.engine.started.is_set)
        original = (await self.get('/state')).json()
        run = receipt['run_id']
        facts = dict(stage='retrying', reason='temporary', last_failure={'kind':'http_status'},
            actual_attempts=1, attempts_basis='sdk_admissions', next_retry_at=None,
            logical_request_id='logical-one', execution_epoch=original['execution_epoch'],
            wait_source_id=RETRY_WAIT_SOURCE_ID)
        index = 0
        def save(order, *, stage='retrying', logical='logical-one', wait=None, **extra):
            nonlocal index
            index += 1
            self.workbench.record(self.scope, '', run, f'pair:{index}', 'model_retry',
                {**facts, 'wait_order':order, 'wait_id':wait or f'wait-{order}',
                 'logical_request_id':logical, 'stage':stage, **extra})
        def reopened_stage():
            # New store/reducer instances: no retained process/view fold state.
            reopened = SimpleNamespace(engine=SimpleNamespace(host_subagent_jobs=SimpleNamespace(
                bind_recovery_observer=lambda _: None)), store=HostJobStore(self.root / 'jobs.db'))
            reducer = WorkbenchRecovery(reopened)
            state = {**original, 'recovery':dict(original['recovery'])}
            reducer.short_retry(self.scope, '', state)
            self.assertEqual(state['state_revision'], original['state_revision'])
            return state['recovery']['stage']
        for order in range(1, 5):
            save(order)
            self.assertEqual(reopened_stage(), 'retrying')
            if order > 1:
                save(order-1, stage='retry_wait_ended')  # old close cannot clear new wait
                self.assertEqual(reopened_stage(), 'retrying')
            save(order, stage='retry_wait_ended')
            save(order)  # same wait's start delivered after its end
            self.assertEqual(reopened_stage(), 'running')
        save(5, logical='logical-two')
        for _ in range(205):
            self.workbench.record(self.scope, '', run, f'noise:{_}', 'tool_result', {})
        save(4)  # older start after the newer logical request, across page boundary
        save(4, stage='retry_wait_ended')
        save(999, execution_epoch=original['execution_epoch']+1)
        self.assertEqual(reopened_stage(), 'retrying')
        save(5, logical='logical-two', stage='retry_wait_ended')
        save(1)  # very late oldest start cannot resurrect a completed wait
        self.assertEqual(reopened_stage(), 'running')
        save(6, logical='logical-three')
        save(6, logical='ambiguous', wait='different')  # equal orders are not UUID-sortable
        self.assertEqual(reopened_stage(), 'running')
        save(7, logical='logical-four', stage='retry_wait_ended')
        for number in range(205):
            self.workbench.record(self.scope, '', run, f'noise-close:{number}', 'tool_result', {})
        save(7, logical='logical-four')  # newest page has start, close is on an earlier page
        self.assertEqual(reopened_stage(), 'running')
        save(8, logical='logical-five')
        self.workbench.record(self.scope, '', run, 'old-protocol', 'model_retry', facts)
        self.assertEqual(reopened_stage(), 'running')  # no wait identity is not proof
        save(9, logical='restart', wait_source_id='prior-host-process')
        self.assertEqual(reopened_stage(), 'running')
        self.assertEqual((await self.get('/state')).json()['run_id'], run)

    async def test_retry_read_failure_or_page_limit_never_exposes_unclosed_start(self):
        state = {'status':'running', 'run_id':'run', 'execution_epoch':1, 'recovery':{'stage':'running'}}
        row = {'sequence':100, 'run_id':'run', 'type':'model_retry', 'data':{
            'logical_request_id':'logical', 'wait_id':'wait', 'wait_order':1, 'stage':'retrying',
            'wait_source_id':RETRY_WAIT_SOURCE_ID,
            'execution_epoch':1, 'reason':'temporary', 'last_failure':{}, 'actual_attempts':1,
            'attempts_basis':'sdk_admissions', 'next_retry_at':None}}
        incomplete = {'ok':True, 'has_more':True, 'events':[row]}
        with patch.object(self.store, 'agent_view_events', return_value=incomplete) as read:
            self.workbench.recovery.short_retry(self.scope, '', state)
            self.assertEqual(read.call_count, 20)
            self.assertEqual(state['recovery']['stage'], 'running')
        with patch.object(self.store, 'agent_view_events', side_effect=[incomplete, {'ok':False}]):
            self.workbench.recovery.short_retry(self.scope, '', state)
            self.assertEqual(state['recovery']['stage'], 'running')
        with patch.object(self.store, 'agent_view_events', side_effect=sqlite3.OperationalError('locked')):
            self.workbench.recovery.short_retry(self.scope, '', state)
            self.assertEqual(state['recovery']['stage'], 'running')

    async def test_wait_observations_never_replace_nonrunning_owner(self):
        receipt = await self.agent_recovery(due=time.time()+90)
        agent, run = receipt['agent_id'], receipt['job_id']
        state = (await self.get('/state', agent_id=agent)).json()
        self.workbench.record(self.scope, agent, run, 'late-short-wait', 'model_retry', {
            'logical_request_id':'logical', 'wait_id':'wait', 'wait_order':1,
            'wait_source_id':RETRY_WAIT_SOURCE_ID,
            'execution_epoch':state['execution_epoch'], 'stage':'retrying',
            'reason':'temporary', 'last_failure':{}, 'actual_attempts':1,
            'attempts_basis':'sdk_admissions', 'next_retry_at':None})
        after = (await self.get('/state', agent_id=agent)).json()
        self.assertEqual(after['recovery'], state['recovery'])
        self.assertEqual(after['state_revision'], state['state_revision'])

    async def test_http_cancel_wakes_original_delayed_worker(self):
        invoked = []
        async def handler(key, items):
            invoked.append(items)
        self.queue.register_handler('desktop_pet', handler)
        key = 'delayed-original-worker'
        receipt = await self.queue.enqueue(session_key=key, profile_user_id='owner', session_id='desktop',
            source='desktop_pet', source_event_id='delayed', kind='turn', available_at=time.time()+3600,
            payload={'turn_payload': {**self.identity, 'message':'waiting'}})
        await self.wait_for(lambda: key in self.queue._workers)
        state = (await self.get('/state')).json()
        response = await self.post('/stop', run_id=receipt['item_id'],
            expected_execution_epoch=state['execution_epoch'], expected_revision=state['state_revision'])
        self.assertTrue(response.json()['ok'], response.text)
        await self.wait_for(lambda: key not in self.queue._workers)
        self.assertFalse(invoked)

    async def test_private_old_control_token_is_not_returned(self):
        # Include a historical record written before the new channel projection.
        self.store.append_agent_view_event(**self.scope.view_coordinates(), run_id='old', event_key='old',
            kind='run_start', data={'control_id':'private-token', 'attempt':1})
        response = await self.get('/events')
        self.assertNotIn('private-token', response.text)
        self.assertNotIn('control_id', response.text)

    async def agent_recovery(self, *, due):
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        receipt = self.runtime.submit(owner=self.scope.owner, task='original', label='recovery',
            working_directory=str(self.root), allowed_tools=(), conversation_ref='fixture',
            character_pack_id=self.scope.character, channel='desktop_pet', sender_kind='human',
            sender_id=self.scope.actor, idempotency_key='recover')
        job = self.store.claim(receipt['job_id'], worker_id='fixture', lease_seconds=60)['job']
        business = store_fixtures.AgentJobRecoveryStoreTests.business(self)
        business['episode']['started_at'] = time.time()
        business.update(next_attempt_at=due, retry_after_at=due)
        staged = self.store.stage_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=job.attempts, checkpoint=business)
        self.assertTrue(staged['ok'], staged)
        released = self.store.release_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=job.attempts, expected_revision=staged['revision'], available_at=due,
            manual_reason='route_identity_unverifiable')
        self.assertTrue(released['ok'], released)
        self.runtime._scheduled.discard(job.job_id)  # controlled fixture completed the original worker's release
        return receipt

    async def test_agent_cooldown_continue_and_stale_stop_use_original_job(self):
        receipt = await self.agent_recovery(due=time.time()+90)
        agent = receipt['agent_id']
        state = (await self.get('/state', agent_id=agent)).json()
        self.assertEqual(state['recovery']['stage'], 'manual_required')
        self.assertEqual(state['recovery']['actual_attempts'], 5)
        self.assertFalse(state['recovery']['continuable'])
        ticket = dict(agent_id=agent, run_id=receipt['job_id'], expected_execution_epoch=state['execution_epoch'],
                      expected_revision=state['state_revision'])
        continued = (await self.post('/continue', **ticket, request_id='continue-original')).json()
        self.assertFalse(continued['ok'])
        self.assertEqual(continued['reason'], 'retry_after_pending')
        stale = (await self.post('/stop', **{**ticket, 'expected_revision':state['state_revision']+1})).json()
        self.assertFalse(stale['ok'])
        self.assertTrue((await self.post('/stop', **ticket)).json()['ok'])
        self.assertTrue(self.store.get(receipt['job_id'], owner=self.scope.owner).cancel_requested or
                        self.store.get(receipt['job_id'], owner=self.scope.owner).status == 'cancelled')
        self.assertNotIn('route_ref', str(state))
        self.assertNotIn('route_generation', str(state))

    async def test_agent_continue_duplicate_and_late_observation_do_not_create_new_run(self):
        receipt = await self.agent_recovery(due=time.time()-1)
        from companion_v01.agent.subagents.model_route import SubagentModelRoute
        from companion_v01.model_runtime.contracts import ModelBundle, ModelExecutionTarget
        route = SubagentModelRoute(target=ModelExecutionTarget('chat', ModelBundle(object(), 'fixture'),
            'fixture', 'test'), mode='inherit', thinking_mode='default',
            reasoning_effort='', max_output_tokens=1024, timeout_seconds=30)
        self.runtime.recovery_route_resolver = lambda job: route
        state = (await self.get('/state', agent_id=receipt['agent_id'])).json()
        ticket = dict(agent_id=receipt['agent_id'], run_id=receipt['job_id'],
            expected_execution_epoch=state['execution_epoch'], expected_revision=state['state_revision'],
            request_id='same-intent')
        first = (await self.post('/continue', **ticket)).json()
        second = (await self.post('/continue', **ticket)).json()
        self.assertTrue(first['ok'], first)
        self.assertTrue(second['ok'], second)
        self.assertEqual(len(self.runtime.background_tasks.calls), 2)  # original + exactly one continuation
        self.assertEqual((await self.get('/state', agent_id=receipt['agent_id'])).json()['run_id'], receipt['job_id'])
        job = self.store.get(receipt['job_id'], owner=self.scope.owner)
        self.workbench.recovery.observe_agent(job, {'run_id':job.job_id, 'execution_epoch':999,
            'state_revision':state['state_revision'], 'recovery':{'stage':'waiting_service'}})
        self.assertFalse([event for event in (await self.get('/events', agent_id=receipt['agent_id'])).json()['events']
                          if event['type'] == 'model_recovery' and event['data']['execution_epoch'] == 999])

    async def test_maintenance_uses_original_role_and_child_memory_coordinates(self):
        seen = []
        def snapshot(**kwargs):
            seen.append(kwargs)
            return {'available':True, 'state':'receiving_summary', 'committed':False, 'actual_attempts':1}
        self.engine.memcore_manager.compaction_recovery_snapshot = snapshot
        role = (await self.get('/state')).json()
        created = (await self.post('/sessions', name='child', request_id='child-maintenance')).json()
        agent = created['agent_id']
        child = (await self.get('/state', agent_id=agent)).json()
        self.assertEqual(seen, [dict(profile_user_id='owner', session_id='desktop', character_pack_id='cecilia'),
                                dict(profile_user_id=agent, session_id=agent, character_pack_id='')])
        self.assertFalse(child['maintenance']['committed'])
        self.assertEqual(role['usage']['requests'], 0)
        self.assertEqual(child['usage']['requests'], 0)


class ShortRetryObservationTests(unittest.TestCase):
    def test_unexpected_exception_closes_only_its_wait_without_running(self):
        runtime = GenerationRetryMixin()
        runtime._record_generation_metric = lambda _: None
        budget = RequestBudget.generation()
        budget.admit()
        events = []
        failure = ModelFailure(kind='http_status', status_code=503)
        unexpected = RuntimeError('unexpected wait failure')
        with request_budget_scope(budget), generation_scope(ContextRequest(session_id="s", profile_user_id="u", user_message="", recent_raw=[], confirmed_snippets=[], now_ts=0, request_projection_state=None)), observation_scope(lambda kind,data,content: events.append((kind,data))), \
             patch('companion_v01.agent.generation.retry.wait_for_retry', side_effect=unexpected):
            with self.assertRaises(RuntimeError) as caught:
                runtime._wait_generation_retry(RetryDecision('retry', 'temporary', delay_s=10), failure)
        self.assertIs(caught.exception, unexpected)
        self.assertTrue(events[0][1]['logical_request_id'])
        self.assertEqual([event[1]['stage'] for event in events], ['retrying','retry_wait_ended'])
        self.assertEqual(events[0][1]['actual_attempts'], 1)
        self.assertEqual(events[0][1]['wait_id'], events[-1][1]['wait_id'])
        self.assertEqual(events[0][1]['wait_order'], events[-1][1]['wait_order'])
        self.assertIsNone(events[0][1]['next_retry_at'])
        self.assertIsNone(events[-1][1]['next_retry_at'])
        self.assertFalse(any(event[1].get('status') == 'succeeded' for event in events))
