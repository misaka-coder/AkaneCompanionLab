"""Real MemCore prefix boundaries and authenticated branch/answer handoffs."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest

from companion_v01.memcore_integration.branches import capture_branch_prefix, import_branch_prefix
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.goals.service import GoalService
from companion_v01.questions import QuestionService
from tests import test_workbench_sessions as fixture
from tests.support.memcore import _FakeLLM, _FakeEmbeddingProvider
from tests import test_memcore_chat_prefix as prefix_fixture


class BranchMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.manager = MemcoreManager(backend='memcore', storage_path=Path(self.temp.name)/'memory.db',
            visible_scope='conversation', enable_flavor=False, shadow_compare=False,
            llm=_FakeLLM(), embedding_provider=_FakeEmbeddingProvider())
        self.coords = dict(profile_user_id='owner', session_id='desktop', character_pack_id='cecilia')
        self.system = self.manager._get_system(**self.coords, warm_index=False)

    def tearDown(self):
        self.manager.close()
        self.temp.cleanup()

    def turn(self, sid, text, *, closed=True):
        core = self.manager._memcore_module
        handle = self.system.begin_turn(stimuli=[core.TimelineEntryInput(source_id=sid,
            kind='message.user', origin='user', turn_role='stimulus', semantic_text=text,
            payload={'message_id': sid}, timestamp=100)])
        if closed:
            result = self.system.complete_turn(turn_id=handle.turn_id,
                semantic_text='回复：'+text, provider_output_raw='reply', timestamp=100)
            self.assertTrue(result.completed)
        return handle

    def test_frozen_prefix_is_visible_in_new_namespace_but_no_future_output_moves(self):
        self.turn('first', '此前事实')
        self.turn('edit', '旧输入')
        self.turn('future', '后来的事实')
        snapshot = capture_branch_prefix(self.manager, coordinates=self.coords, message_id='edit')
        self.assertEqual(snapshot['mode'], 'native_prefix')
        self.assertNotIn('entries', snapshot)
        self.assertNotIn('旧输入', str(snapshot))
        self.assertNotIn('后来的事实', str(snapshot))
        import_branch_prefix(self.manager, agent_id='new-agent', branch_id='test', snapshot=snapshot)
        import_branch_prefix(self.manager, agent_id='new-agent', branch_id='test', snapshot=snapshot)
        projection = self.manager.build_context_projection(profile_user_id='new-agent', session_id='new-agent',
            character_pack_id='', provider_profile='openai')
        self.assertIn('此前事实', str(projection))
        self.assertNotIn('后来的事实', str(projection))
        target = self.manager._get_system(profile_user_id='new-agent', session_id='new-agent',character_pack_id='',warm_index=False)
        entries = target.store.get_messages_by_time_range(namespace=target.namespace)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]['kind'], 'message.user')
        self.assertEqual(entries[0]['source_id'], 'first')
        self.assertEqual(len(self.system.store.get_messages_by_time_range(namespace=self.system.namespace)), 6)

    def test_open_human_input_is_editable_and_other_scope_is_rejected(self):
        self.turn('open', '未完成', closed=False)
        snapshot = capture_branch_prefix(self.manager, coordinates=self.coords, message_id='open')
        import_branch_prefix(self.manager, agent_id='empty-prefix', branch_id='open', snapshot=snapshot)
        target = self.manager._get_system(profile_user_id='empty-prefix', session_id='empty-prefix',character_pack_id='',warm_index=False)
        self.assertEqual(target.store.get_messages_by_time_range(namespace=target.namespace), [])
        with self.assertRaisesRegex(ValueError, 'persisted_input'):
            capture_branch_prefix(self.manager, coordinates={**self.coords,'session_id':'other'}, message_id='open')

    def test_inherited_handles_and_private_index_do_not_rebind_source_namespace(self):
        from companion_v01.jobs.store.service import HostJobStore
        from companion_v01.tools.protocol.references import memory_reference_scope
        self.manager.reference_store = references = HostJobStore(Path(self.temp.name)/'references.db')
        self.turn('first', '保留原作者')
        self.turn('edit', '重新开始')
        source_scope = memory_reference_scope(**self.coords)
        handle = references.tool_reference(scope=source_scope, kind='mem', target='first')
        snapshot = capture_branch_prefix(self.manager, coordinates=self.coords, message_id='edit')
        import_branch_prefix(self.manager, agent_id='isolated', branch_id='index', snapshot=snapshot)
        child = self.manager._get_system(profile_user_id='isolated',session_id='isolated',character_pack_id='',warm_index=False)
        self.assertIsNot(child.index, self.system.index)
        target_scope = memory_reference_scope(profile_user_id='isolated',session_id='isolated',character_pack_id='')
        self.assertEqual(references.resolve_tool_reference(scope=target_scope,kind='mem',reference=handle),'first')
        child_ref = references.tool_reference(scope=target_scope, kind='mem', target='child-own-entry')
        references.tool_reference(scope=source_scope, kind='mem', target='later-parent-entry')
        import_branch_prefix(self.manager, agent_id='isolated', branch_id='index', snapshot=snapshot)
        self.assertEqual(references.resolve_tool_reference(scope=target_scope,kind='mem',reference=child_ref),'child-own-entry')
        self.assertEqual(child.open_memory(memory_id='first',view='content')['status'],'ok')
        self.assertTrue(self.manager.forget_subagent('isolated')['ok'])
        self.assertIn('保留原作者',str(self.system.open_memory(memory_id='first',view='content')))


class BranchCompactionTests(unittest.TestCase):
    """Exercise committed kernel compactions, not synthetic summary fixtures."""
    scope = prefix_fixture.PrefixManagerTests.scope
    setUp = prefix_fixture.PrefixManagerTests.setUp
    tools = prefix_fixture.PrefixManagerTests.tools
    context = prefix_fixture.PrefixManagerTests.context
    capture = prefix_fixture.PrefixManagerTests.capture

    def close_input(self, source_id, text):
        result = self.engine._complete_memcore_input_turn(
            turn_id=self.turn_id,
            assistant_record={'source_id':source_id+'-final','content':'reply '+text,'timestamp':104},
            memory_metadata=None, provider_output_raw='reply '+text, **self.scope)
        self.assertTrue(result['ok'], result)

    def next_input(self, source_id, text):
        opened = self.manager.begin_input_turn(
            {'source_id':source_id,'content':text,'timestamp':103}, **self.scope)
        self.assertTrue(opened['ok'], opened)
        self.turn_id = opened['turn_id']

    def assert_raw_prefix(self, snapshot):
        import_branch_prefix(self.manager, agent_id='prefix-check', branch_id='check', snapshot=snapshot)
        child = self.manager._get_system(profile_user_id='prefix-check', session_id='prefix-check',character_pack_id='',warm_index=False)
        rows = child.store.get_messages_by_time_range(namespace=child.namespace)
        self.assertIn('Please develop fixture', str(rows))
        self.assertIn('verified raw evidence', str(rows))
        self.assertNotIn('EDIT-EXCLUDED', str(rows))
        self.assertNotIn('FUTURE-EXCLUDED', str(rows))
        context = child.build_context_projection(provider_profile='openai_chat')
        self.assertIn('Please develop fixture', str(context.payloads))
        self.assertNotIn('EDIT-EXCLUDED', str(context.payloads))
        self.assertNotIn('FUTURE-EXCLUDED', str(context.payloads))
        self.assertTrue(all(entry['seq_no'] < snapshot['before_seq'] for entry in rows))

    def test_completed_working_compaction_preserves_strict_raw_branch_prefix(self):
        self.tools(body='verified raw evidence ' * 2000)
        context, payloads = self.context()
        prefix_fixture.measure_main(self, context, payloads, tokens=self.system.config.tool_card_input_token_trigger)
        result = self.manager.compact_due_sync(provider_profile='openai_chat', **self.scope)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['stats']['compaction_stage'], 'tool_cards', result)
        self.assertIs(self.llm._create_completion.call_args.kwargs['payload']['stream'], True)
        self.assertIn('compact_reloadable', str(self.manager.build_context_surface(
            provider_profile='openai_chat',current_source_id='input',**self.scope)))
        self.close_input('input','past answer')
        self.next_input('edit','EDIT-EXCLUDED')
        context, payloads = self.context(current_source_id='edit')
        self.capture(context,payloads)
        self.close_input('edit','EDIT-EXCLUDED')
        self.next_input('future','FUTURE-EXCLUDED')
        context, payloads = self.context(current_source_id='future')
        self.capture(context,payloads)
        self.close_input('future','FUTURE-EXCLUDED')
        snapshot = capture_branch_prefix(self.manager,coordinates=self.scope,source_id='edit')
        self.assert_raw_prefix(snapshot)

    def test_completed_ordinary_compaction_cannot_lend_future_summary_to_branch(self):
        # Short evidence stays verbatim: history (not the large-tool-card stage) is due.
        self.tools(body='verified raw evidence')
        context, payloads = self.context()
        self.capture(context, payloads)
        self.close_input('input','past answer')
        self.next_input('edit','EDIT-EXCLUDED')
        context, payloads = self.context(current_source_id='edit')
        self.capture(context,payloads)
        self.close_input('edit','EDIT-EXCLUDED')
        self.next_input('future','FUTURE-EXCLUDED')
        context, payloads = self.context(current_source_id='future')
        self.capture(context,payloads)
        self.close_input('future','FUTURE-EXCLUDED')
        before = capture_branch_prefix(self.manager,coordinates=self.scope,source_id='edit')
        self.llm._create_completion.return_value = prefix_fixture.CompletionStream(
            '{"diary_summary":"SUMMARY-ONLY-SENTINEL FUTURE-EXCLUDED"}')
        prefix_fixture.seed_closed_history(self,current_source_id=prefix_fixture.open_dialogue(
            self,source_id='later',text='new measured turn',timestamp=110))
        prefix_fixture.measure_history_fixture(self)
        result = self.manager.compact_due_sync(provider_profile='openai_chat', **self.scope)
        self.assertTrue(result['ok'], result)
        self.assertIs(self.llm._create_completion.call_args.kwargs['payload']['stream'], True)
        summaries = self.system.store.get_visible_episodic_summaries(
            namespace=self.system.namespace,limit=10,cross_conversation=False)
        self.assertTrue(summaries, result)
        self.assertIn('SUMMARY-ONLY-SENTINEL',str(summaries))
        self.assertIn('FUTURE-EXCLUDED',str(summaries))
        after = capture_branch_prefix(self.manager,coordinates=self.scope,source_id='edit')
        self.assertEqual(after,before)
        self.assert_raw_prefix(after)


class WorkbenchBranchTests(unittest.IsolatedAsyncioTestCase):
    post = fixture.WorkbenchSessionTests.post
    get = fixture.WorkbenchSessionTests.get
    wait_for = fixture.WorkbenchSessionTests.wait_for

    async def asyncSetUp(self):
        await fixture.WorkbenchSessionTests.asyncSetUp(self)
        self.engine.goal_service = GoalService(store=self.engine.store)
        self.engine.question_service = QuestionService(store=self.engine.store)
        self.manager = MemcoreManager(backend='memcore', storage_path=self.root/'memory.db',
            visible_scope='conversation',enable_flavor=False,shadow_compare=False,
            llm=_FakeLLM(),embedding_provider=_FakeEmbeddingProvider())
        self.engine.memcore_manager = self.manager
        self.coords = self.workbench.branches.memory_coordinates(self.scope, '')
        self.agent_inputs = []
        def run(request, *, cancelled):
            self.agent_inputs.append(request)
            return fixture.SubagentRunResult('succeeded', request.child_session_id, reply_text='分支完成', summary='分支完成')
        self.runtime.providers = fixture._providers(run)

    async def asyncTearDown(self):
        self.engine.release.set()
        self.queue.request_shutdown()
        await self.queue.close(timeout=3)
        self.background.close(timeout=3)
        await self.client.aclose()
        self.manager.close()
        self.temp.cleanup()

    def source(self, request_id='edit-me'):
        system = self.manager._get_system(**self.coords,warm_index=False)
        core = self.manager._memcore_module
        for sid,text in [('old','此前事实'),(request_id,'编辑前正文'),('future','未来事实')]:
            handle = system.begin_turn(stimuli=[core.TimelineEntryInput(source_id=sid,kind='message.user',
                origin='user',turn_role='stimulus',semantic_text=text,payload={'message_id':sid},timestamp=100)])
            self.assertTrue(system.complete_turn(turn_id=handle.turn_id,semantic_text='输出 '+text,
                provider_output_raw='reply',timestamp=100).completed)
        checkpoint = self.workbench.goal_checkpoint(self.scope,'','run-old')
        return self.workbench.record(self.scope,'','run-old','input:'+request_id,'input',
            {'message_id':request_id,'speaker':'我','text':'编辑前正文','goal_checkpoint':checkpoint},'编辑前正文')['sequence']

    async def test_branch_new_identity_idempotency_and_no_goal_future_leak(self):
        goal = self.engine.goal_service.create('分支点目标',**self.coords)['goal']
        seq = self.source()
        self.engine.goal_service.update(goal['goal_id'],goal['revision'],{'objective':'未来目标'},**self.coords)
        response = await self.post('/branches',agent_id='',event_id=f'event:{seq}',text='新编辑输入',request_id='branch-one')
        self.assertEqual(response.status_code,202,response.text)
        result = response.json()
        self.assertTrue(result['agent_id'])
        self.assertEqual(result['branch']['goal_copy']['source_revision'],goal['revision'])
        copied = self.engine.goal_service.get_current(profile_user_id=result['agent_id'],session_id=result['agent_id'],character_pack_id='')
        self.assertEqual(copied['objective'],'分支点目标')
        self.assertEqual(copied['status'],'paused')
        self.assertNotEqual(copied['goal_id'],goal['goal_id'])
        again = (await self.post('/branches',agent_id='',event_id=f'event:{seq}',text='新编辑输入',request_id='branch-one')).json()
        self.assertEqual(again['agent_id'],result['agent_id'])
        self.assertTrue(again['duplicate'])
        conflict = await self.post('/branches',agent_id='',event_id=f'event:{seq}',text='不同内容',request_id='branch-one')
        self.assertEqual(conflict.status_code,400)
        listed=(await self.get('/branches')).json()
        self.assertEqual(len(listed['branches']),1)
        self.assertNotIn('snapshot',listed['branches'][0])
        self.assertTrue((await self.get('/sessions')).json()['sessions'][0]['branch'])
        await self.wait_for(lambda: self.store.get(result['run_id'], owner=self.scope.owner).status == 'succeeded')
        self.assertEqual(self.agent_inputs[0].task, '新编辑输入')
        self.assertEqual(self.agent_inputs[0].execution_context['actor_stable_id'], self.scope.actor)

    async def test_other_scope_or_nonhuman_event_cannot_branch(self):
        seq=self.source()
        other={**self.identity,'user_id':'elsewhere','event_id':f'event:{seq}','text':'new','request_id':'wrong-scope'}
        response=await self.client.post('/api/bots/one/workbench/branches',json=other,headers=self.headers)
        self.assertEqual(response.status_code,400)
        seq=self.workbench.record(self.scope,'','run','assistant','final',{'text':'not user'},'not user')['sequence']
        self.assertEqual((await self.post('/branches',event_id=f'event:{seq}',text='new',request_id='not-human')).status_code,400)

    async def test_fork_after_is_inclusive_idle_idempotent_and_no_future_notes(self):
        # Display/admission order need not match the original memory commit order.
        early=self.workbench.record(self.scope,'','run-future','queued','input',{'message_id':'future','text':'EARLY_FUTURE'},'EARLY_FUTURE')['sequence']
        process=self.workbench.record(self.scope,'','run-future','preview','speech_segment',{'text':'LATE_PREVIEW'},'LATE_PREVIEW')['sequence']
        seq=self.source(); system=self.manager._get_system(**self.coords,warm_index=False)
        system.update_turn_metadata('edit-me', {'topic_terms':['LATER_TAG']})
        future=self.workbench.record(self.scope,'','run-next','input:future','input',{'message_id':'future'},'future')['sequence']
        body=dict(mode='fork_after',event_id=f'event:{seq}',request_id='inclusive')
        response=await self.post('/branches',**body); self.assertEqual(response.status_code,200,response.text)
        result=response.json(); agent=result['agent_id']; self.assertFalse(result['duplicate']); self.assertNotIn('run_id',result)
        self.assertTrue((await self.post('/branches',**body)).json()['duplicate'])
        self.assertEqual(self.agent_inputs,[])
        visible=(await self.get('/events',agent_id=agent,after=0,limit=200)).json()['events']
        self.assertIn(seq,[e['sequence'] for e in visible]); self.assertNotIn(future,[e['sequence'] for e in visible])
        for hidden in (early,process):
            self.assertNotIn(hidden,[e['sequence'] for e in visible])
            self.assertEqual((await self.get(f'/content/{hidden}',agent_id=agent)).status_code,400)
        nested=await self.post('/branches',mode='fork_after',agent_id=agent,event_id=f'event:{seq}',request_id='ancestor-cut')
        self.assertEqual(nested.status_code,409,nested.text)
        child=self.manager._get_system(profile_user_id=agent,session_id=agent,character_pack_id='',warm_index=False)
        rows=child.store.get_messages_by_time_range(namespace=child.namespace)
        self.assertEqual(len(rows),3); self.assertEqual(rows[-1]['source_id'],'edit-me'); self.assertNotIn('LATER_TAG',str(rows))
        wrong=await self.post('/branches',**{**body,'event_id':f'event:{future}'}); self.assertEqual(wrong.status_code,400)
        missing=self.workbench.record(self.scope,'','run-next','final','final',{'text':'no anchor'},'no anchor')['sequence']
        self.assertEqual((await self.post('/branches',mode='fork_after',event_id=f'event:{missing}',request_id='missing')).status_code,409)
        self.assertEqual((await self.post('/branches',**body,text='must not send')).status_code,400)

    async def test_fork_after_final_keeps_native_final_and_not_next_input(self):
        self.source(); system=self.manager._get_system(**self.coords,warm_index=False)
        raw=system.store.get_messages_by_time_range(namespace=system.namespace)
        event=self.workbench.record(self.scope,'','run-old','display-final','final',{
            'status':'completed','text':'输出 编辑前正文','fork_after_source_id':raw[3]['source_id']},'输出 编辑前正文')['sequence']
        response=await self.post('/branches',mode='fork_after',event_id=f'event:{event}',request_id='final-cut')
        self.assertEqual(response.status_code,200,response.text)
        agent=response.json()['agent_id']; child=self.manager._get_system(profile_user_id=agent,session_id=agent,character_pack_id='',warm_index=False)
        self.assertEqual([r['source_id'] for r in child.store.get_messages_by_time_range(namespace=child.namespace)],
                         [r['source_id'] for r in raw[:4]])
        self.assertIn(event,[e['sequence'] for e in (await self.get('/events',agent_id=agent,after=0)).json()['events']])

    async def test_prefix_projects_only_desktop_dialogue_and_the_attested_cut_final(self):
        import json
        import sqlite3
        system = self.manager._get_system(**self.coords, warm_index=False)
        core = self.manager._memcore_module
        for name, kind, actor, channel in [
            ('desktop','message.user',self.scope.actor,'desktop'),
            ('qq','message.user',self.scope.actor,'qq_private'),
            ('other','message.user','desktop:another','desktop'),
            ('host','event.host_turn',None,None),
            ('selected-host','event.host_turn',None,None),
            ('future','message.user',self.scope.actor,'desktop')]:
            handle = system.begin_turn(stimuli=[core.TimelineEntryInput(source_id=name, kind=kind,
                origin='user' if actor else 'environment',turn_role='stimulus',semantic_text='input:'+name,
                actor=core.Actor(stable_id=actor, display_name='actor') if actor else None,
                payload={'channel':channel,'message_id': name, 'private_blob':'NOT DISPLAYABLE'},timestamp=100)])
            result = system.complete_turn(turn_id=handle.turn_id,semantic_text='final:'+name,
                provider_output_raw='<line say="reading">RAW-WIRE-ONLY</line>',timestamp=100)
            self.assertTrue(result.completed)
            if name=='selected-host':
                cut = result.final_entry.source_id
        event = self.workbench.record(self.scope,'','host-selected','final','final',{
            'status':'completed','fork_after_source_id':cut,'text':'final:selected-host'},'final:selected-host')
        receipt = await self.post('/branches', mode='fork_after', event_id=f"event:{event['sequence']}",request_id='prefix-projection')
        self.assertEqual(receipt.status_code,200,receipt.text)
        child = receipt.json()['agent_id']
        async def history(**params):
            return await self.get('/history',agent_id=child,view='fork_prefix',**params)
        page = (await history()).json()
        self.assertEqual([r['content'] for r in page['messages']], ['input:desktop','final:desktop','final:selected-host'])
        self.assertNotIn('RAW-WIRE',str(page)); self.assertNotIn('NOT DISPLAYABLE',str(page))
        self.assertFalse(page['has_more'])
        # A child rewrite or a corrupted/mismatched manifest cannot lend post-cut text to the frozen page.
        manifest, database = self.manager._branch_paths((child,child,''))
        from contextlib import closing
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE messages SET content='rewritten' WHERE source_id=?",(cut,))
        self.assertEqual([r['content'] for r in (await history()).json()['messages']], ['input:desktop','final:desktop'])
        saved = json.loads(manifest.read_text())
        manifest.write_text(json.dumps({**saved,'through_seq':saved['through_seq']+1}),encoding='utf-8')
        self.assertEqual((await history()).status_code,400)

    async def test_display_and_content_follow_exact_prefix_including_nested_edits(self):
        past = self.workbench.record(self.scope, '', 'past-run', 'old', 'input',
            {'message_id': 'old', 'text': '此前事实'}, '此前事实')['sequence']
        cut = self.source()
        future = self.workbench.record(self.scope, '', 'future-run', 'future', 'input',
            {'message_id': 'future', 'text': '未来事实'}, '未来事实')['sequence']
        response = await self.post('/branches', event_id=f'event:{cut}', text='重新开始', request_id='display-edit')
        self.assertEqual(response.status_code, 202, response.text)
        agent = response.json()['agent_id']
        await self.wait_for(lambda: self.store.get(response.json()['run_id'], owner=self.scope.owner).status == 'succeeded')
        visible = (await self.get('/events', agent_id=agent, after=0, limit=200)).json()['events']
        sequences = [event['sequence'] for event in visible]
        self.assertIn(past, sequences)
        self.assertNotIn(cut, sequences)
        self.assertNotIn(future, sequences)
        self.assertIn('重新开始', str(visible))
        self.assertEqual((await self.get(f'/content/{past}', agent_id=agent)).json()['text'], '此前事实')
        self.assertEqual((await self.get(f'/content/{future}', agent_id=agent)).status_code, 400)
        # Forward pagination must not flip to DESC merely because it has a cut.
        page = (await self.get('/events', agent_id=agent, after=0, limit=1)).json()
        self.assertEqual(page['events'][0]['sequence'], past)
        self.assertTrue(page['has_more'])
        nested = await self.post('/branches', agent_id=agent, event_id=f'event:{past}',
            text='修改更早的消息', request_id='nested-edit')
        self.assertEqual(nested.status_code, 202, nested.text)
        child = nested.json()['agent_id']
        visible = (await self.get('/events', agent_id=child, after=0, limit=200)).json()['events']
        self.assertNotIn(past, [event['sequence'] for event in visible])
        self.assertNotIn('重新开始', str(visible))
        self.assertEqual((await self.get(f'/content/{past}', agent_id=child)).status_code, 400)
        native = self.manager._get_system(profile_user_id=child, session_id=child, character_pack_id='', warm_index=False)
        self.assertEqual(native.store.get_messages_by_time_range(namespace=native.namespace), [])

    async def test_legacy_human_input_can_restart_with_its_earlier_history(self):
        self.source()
        rows = [self.engine.store.add_message(**self.coords, role='user', content=text, source_id=sid)
            for sid, text in [('old', '更早正文'), ('missing1','host only'), ('missing2','host only'),
                              ('edit-me', '历史正文'), ('future', '不应继承')]]
        response = await self.post('/branches', event_id=f"history:{rows[3]['seq_no']}",
            text='改写历史正文', request_id='legacy-edit')
        self.assertEqual(response.status_code, 202, response.text)
        agent = response.json()['agent_id']
        page = (await self.get('/history', agent_id=agent,limit=1)).json()
        self.assertFalse(page['has_more']); self.assertIsNone(page['next_before_seq'])
        self.assertEqual([row['source_id'] for row in page['messages']], ['old'])
        visible = (await self.get('/events', agent_id=agent, after=0)).json()['events']
        self.assertNotIn('编辑前正文', str(visible))

    async def test_edit_stops_active_original_route_before_replacement(self):
        cut = self.source()
        running = (await self.post('/messages', message='正在执行的旧后文', request_id='old-running')).json()
        await self.wait_for(self.engine.started.is_set)
        queued = await self.queue.enqueue(session_key='\0'.join((self.coords['profile_user_id'], self.coords['session_id'])),
            profile_user_id=self.scope.profile, session_id=self.scope.session, source='desktop_workbench',
            source_event_id='queued-old-tail', kind='turn',
            payload={'turn_payload':{**self.identity,'message':'排队的旧后文'}}, schedule=False)
        response = await self.post('/branches', event_id=f'event:{cut}', text='从这里继续', request_id='stop-and-edit')
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(self.inbox.get(running['run_id']).status, 'committed')
        self.assertEqual(self.inbox.get(queued['item_id']).status, 'cancelled')
        self.assertEqual(len(self.engine.inputs), 1)
        self.assertFalse(self.engine.turn_coordinator.active_token(self.coords['profile_user_id'], self.coords['session_id']))

    async def test_pending_cancellation_keeps_other_character_and_channels(self):
        items = []
        for source, character in [('desktop_workbench', 'cecilia'), ('desktop_workbench', 'other'), ('qq', 'cecilia')]:
            receipt = await self.queue.enqueue(session_key='not-scheduled', profile_user_id=self.scope.profile,
                session_id=self.scope.session, source=source, source_event_id=source + character, kind='turn',
                payload={'turn_payload': {'character_pack_id': character}}, schedule=False)
            items.append(receipt['item_id'])
        result = await self.queue.cancel_queued_workbench_inputs(profile_user_id=self.scope.profile,
            session_id=self.scope.session, character_pack_id='cecilia')
        self.assertEqual([item.item_id for item in result['cancelled']], [items[0]])
        self.assertEqual([self.inbox.get(item).status for item in items], ['cancelled','queued','queued'])

    async def test_questions_answer_routes_original_agent_and_retries_no_duplicate(self):
        created=self.engine.question_service.publish('选择',kind='single',options=[{'option_id':'a','label':'甲'}, {'option_id':'b','label':'乙'}],
            allow_custom=False,**self.coords)
        question=created['question']
        listed=(await self.get('/questions')).json()
        self.assertEqual(listed['questions'][0]['question_id'],question['question_id'])
        self.assertNotIn('profile_user_id',listed['questions'][0])
        body=dict(question_id=question['question_id'],expected_revision=question['revision'],selected=['a'],custom='',answer_id='answer-one')
        response=await self.post('/questions/answer',**body)
        self.assertEqual(response.status_code,202,response.text)
        self.assertTrue(response.json()['delivery']['ok'])
        repeat=(await self.post('/questions/answer',**body)).json()
        self.assertTrue(repeat['duplicate'])
        self.assertEqual(repeat['delivery']['run_id'],response.json()['delivery']['run_id'])
        self.engine.release.set()
        await self.wait_for(lambda:self.inbox.get(repeat['delivery']['run_id']).status=='committed')
        self.assertEqual(len(self.engine.inputs),1)
        self.assertIn(question['question_id'],self.engine.inputs[0]['message'])
        events = (await self.get('/events', after=0)).json()['events']
        answer = next(event for event in events if event['type'] == 'input')
        self.assertEqual(answer['data']['text'], '甲')
        self.assertEqual(answer['data']['input_kind'], 'question_answer')

    async def test_busy_answer_is_durable_safe_boundary_input_not_an_extra_turn(self):
        first=(await self.post('/messages',message='正在工作',request_id='running')).json()
        await self.wait_for(self.engine.started.is_set)
        question=self.engine.question_service.publish('运行中提问',kind='text',**self.coords)['question']
        response=(await self.post('/questions/answer',question_id=question['question_id'],
            expected_revision=question['revision'],selected=[],custom='在下次边界使用此答案',answer_id='busy-answer')).json()
        self.assertEqual(response['delivery']['status'],'accepted')
        repeated=(await self.post('/questions/answer',question_id=question['question_id'],
            expected_revision=question['revision'],selected=[],custom='在下次边界使用此答案',answer_id='busy-answer')).json()
        self.assertTrue(repeated['duplicate'])
        self.assertEqual(response['delivery']['run_id'],repeated['delivery']['run_id'])
        token=self.engine.turn_coordinator.active_token(self.coords['profile_user_id'],self.coords['session_id'])
        controls=self.engine.turn_coordinator.drain(token)
        self.assertEqual(len(controls['steers']),1)
        steer=controls['steers'][0]
        self.assertIn('在下次边界使用此答案',steer.content)
        self.assertEqual(self.inbox.get(steer.receipt_item_id).status,'claimed')
        await self.queue.commit_claim(steer.receipt_item_id,claim_token=steer.receipt_claim_token)
        self.engine.release.set()
        await self.wait_for(lambda:self.inbox.get(first['run_id']).status=='committed')
        self.assertEqual(len(self.engine.inputs),1)


    async def test_maximum_domain_answer_keeps_full_event_without_relaxing_http_message_limit(self):
        options=[{'option_id':str(i),'label':str(i)+('甲'*990)} for i in range(20)]
        question=self.engine.question_service.publish('问'*4000,kind='multiple',options=options,
            allow_custom=True,**self.coords)['question']
        response=await self.post('/questions/answer',question_id=question['question_id'],
            expected_revision=question['revision'],selected=[str(i) for i in range(20)],
            custom='答'*8000,answer_id='maximum-answer')
        self.assertEqual(response.status_code,202,response.text)
        result=response.json()
        self.assertTrue(result['delivery']['ok'])
        await self.wait_for(self.engine.started.is_set)
        payload=self.engine.inputs[0]
        self.assertLess(len(payload['message']),24000)
        self.assertGreater(len(payload['memory_message']),24000)
        self.assertIn(options[-1]['label'],payload['memory_message'])
        self.assertIn('答'*8000,payload['memory_message'])
        reordered=(await self.post('/questions/answer',question_id=question['question_id'],
            expected_revision=question['revision'],selected=list(reversed([str(i) for i in range(20)])),
            custom='答'*8000,answer_id='maximum-answer')).json()
        self.assertTrue(reordered['duplicate'])
        self.assertTrue(reordered['delivery']['ok'])
        self.assertEqual(reordered['delivery']['run_id'],result['delivery']['run_id'])
        ordinary=await self.post('/messages',message='任'*24001,request_id='still-too-long')
        self.assertEqual(ordinary.status_code,400)

    async def test_queued_input_checkpoint_uses_execution_boundary_not_admission(self):
        goal=self.engine.goal_service.create('排队前',**self.coords)['goal']
        async with self.engine.turn_coordinator.hold(self.coords['profile_user_id'],self.coords['session_id'],
                actor_id=self.scope.actor,channel='desktop_pet',memory_domain=self.scope.character):
            receipt=(await self.post('/messages',message='等前轮完成',request_id='queued-checkpoint')).json()
            self.engine.goal_service.update(goal['goal_id'],goal['revision'],{'objective':'前轮刚更新'},**self.coords)
        await self.wait_for(self.engine.started.is_set)
        checkpoint=self.workbench.store.agent_view_run_event(**self.scope.view_coordinates(''),
            run_id=receipt['run_id'],event_key='boundary',kind='goal_checkpoint')
        self.assertEqual(checkpoint['goal']['objective'],'前轮刚更新')


from tests import test_agent_session_runtime as runtime_fixture
from dataclasses import replace


class BranchSharedLoopTests(unittest.TestCase):
    setUp = runtime_fixture.AgentSessionRuntimeTests.setUp
    wire_model = runtime_fixture.AgentSessionRuntimeTests.wire_model

    def test_reopened_store_and_manager_keep_branch_identity_and_provider_visible_snapshot(self):
        from companion_v01.store import MemoryStore
        from tests.test_memcore_retention_anchor_slice import _manager
        self.wire_model([{'role':'assistant','content':'Restored branch answer.'}])
        manager = self.engine.memcore_manager
        coords = dict(profile_user_id='original',session_id='original',character_pack_id='')
        system = manager._get_system(**coords,warm_index=False)
        core = manager._memcore_module
        for sid,text in [('past','REOPEN-PAST'),('edit','REOPEN-EDIT'),('future','REOPEN-FUTURE')]:
            opened = system.begin_turn(stimuli=[core.TimelineEntryInput(source_id=sid,
                kind='message.user',origin='user',turn_role='stimulus',semantic_text=text)])
            self.assertTrue(system.complete_turn(turn_id=opened.turn_id,semantic_text='reply '+text,
                provider_output_raw='reply').completed)
        original_rows = system.store.get_messages_by_time_range(namespace=system.namespace)
        original_namespace = system.namespace
        snapshot = capture_branch_prefix(manager,coordinates=coords,source_id='edit')
        branch_id, agent_id = 'reopen-branch', self.request.child_session_id
        self.engine.store.reserve_conversation_branch(**coords,request_id='reopen-request',
            branch_id=branch_id,fingerprint='immutable-request',source_agent_id='',
            event_id='message:edit',snapshot=snapshot)
        import_branch_prefix(manager,agent_id=agent_id,branch_id=branch_id,snapshot=snapshot)
        self.engine.store.update_conversation_branch(branch_id,**coords,agent_id=agent_id,
            status='ready',data={'source_id':'edit'})
        manager.close()
        self.engine.store = MemoryStore(self.root/'store')
        self.engine.memcore_manager = restored = _manager(self.temp.name)
        self.addCleanup(restored.close)
        row = self.engine.store.get_conversation_branch(**coords,request_id='reopen-request')
        self.assertEqual((row['branch_id'],row['agent_id'],row['source_agent_id']),
            (branch_id,agent_id,''))
        self.assertEqual(row['snapshot'],snapshot)
        for _ in range(2):
            import_branch_prefix(restored,agent_id=row['agent_id'],branch_id=row['branch_id'],snapshot=row['snapshot'])
        target = restored._get_system(profile_user_id=agent_id,session_id=agent_id,
            character_pack_id='',warm_index=False)
        rows = target.store.get_messages_by_time_range(namespace=target.namespace)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['source_id'],'past')
        self.assertEqual(rows[0]['kind'],'message.user')
        result = self.driver(replace(self.request,task='Independent edited task',
            sender_kind='human',sender_id='qq:101'),cancelled=lambda:False)
        self.assertEqual(result.status,'succeeded',result)
        self.assertEqual(len(self.wire_requests),1)
        actual = str(self.wire_requests[0])
        self.assertIn('REOPEN-PAST',actual)
        self.assertNotIn('REOPEN-EDIT',actual)
        self.assertNotIn('REOPEN-FUTURE',actual)
        original = restored._get_system(**coords,warm_index=False)
        self.assertEqual(original.namespace,original_namespace)
        self.assertNotEqual(original.namespace,target.namespace)
        self.assertEqual(original.store.get_messages_by_time_range(namespace=original.namespace),original_rows)
        self.assertEqual(len(self.engine.store.list_conversation_branches(**coords)),1)

    def test_snapshot_and_complete_large_answer_reach_real_provider_request(self):
        self.wire_model([{'role':'assistant','content':'已理解新分支和完整回答。'}])
        manager=self.engine.memcore_manager
        coords=dict(profile_user_id='original',session_id='original',character_pack_id='')
        system=manager._get_system(**coords,warm_index=False)
        core=manager._memcore_module
        for sid,text in [('past','唯一历史事实甲'),('edit','旧输入不能带入'),('future','未来事实禁止带入')]:
            opened=system.begin_turn(stimuli=[core.TimelineEntryInput(source_id=sid,kind='message.user',
                origin='user',turn_role='stimulus',semantic_text=text,payload={'message_id':sid})])
            self.assertTrue(system.complete_turn(turn_id=opened.turn_id,semantic_text='答复 '+text,
                provider_output_raw='reply').completed)
        snapshot=capture_branch_prefix(manager,coordinates=coords,message_id='edit')
        import_branch_prefix(manager,agent_id=self.request.child_session_id,branch_id='real-loop',snapshot=snapshot)
        full='完整回答原始选项：'+('选项标签长文本'*5000)+'\n自由答案末尾验证标记'
        request=replace(self.request,task='编辑后的新输入与回答',sender_kind='human',sender_id='qq:101',
            input_record={'content':full,'source_message_id':'large-answer','actor_stable_id':'qq:101'})
        result=self.driver(request,cancelled=lambda:False)
        self.assertEqual(result.status,'succeeded',result)
        self.assertTrue(self.wire_requests)
        actual=str(self.wire_requests[0])
        self.assertIn('唯一历史事实甲',actual)
        self.assertNotIn('旧输入不能带入',actual)
        self.assertNotIn('未来事实禁止带入',actual)
        for line in full.splitlines():
            self.assertIn(line,actual)
        self.assertEqual(len(system.store.get_messages_by_time_range(namespace=system.namespace)),6)
