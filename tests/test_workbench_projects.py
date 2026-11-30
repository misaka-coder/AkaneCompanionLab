"""Actual project/Jobs boundaries and run-frozen instructions, no external models."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests import test_workbench_sessions as fixtures
from tests import test_agent_session_runtime as agent_fixtures
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.tools.handlers.project_workspace import ManageProjectWorkspaceToolHandler
from companion_v01.tools.handlers.project_location import default_project_location
from companion_v01.agent.subagents.jobs import _request_from_job
from companion_v01.project_workspaces.instructions import read_project_instructions, project_rules_prompt
from companion_v01.project_workspaces.contracts import ProjectWorkspaceError


class WorkbenchProjectTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.WorkbenchSessionTests.asyncSetUp
    asyncTearDown = fixtures.WorkbenchSessionTests.asyncTearDown
    get = fixtures.WorkbenchSessionTests.get
    post = fixtures.WorkbenchSessionTests.post

    def catalog(self):
        service, scope = self.workbench.projects.service_scope(self.scope)
        first = service.create(scope=scope, display_name="原项目")
        second = service.create(scope=scope, display_name="新项目")
        service.select(scope=scope, workspace_id=first["workspace_id"])
        return service, scope, first, second

    async def test_create_bind_and_clear_preserve_parent_and_session_identity(self):
        service, scope, first, second = self.catalog()
        created=(await self.post("/sessions",name="开发",request_id="project-create",project_id=second["workspace_id"])).json()
        self.assertTrue(created["ok"],created)
        agent=created["agent_id"]
        context=(await self.get("/state",agent_id=agent)).json()["project_context"]
        self.assertEqual(context["working_directory"],second["working_directory"])
        self.assertEqual(service.current(scope=scope)["workspace_id"],first["workspace_id"])
        self.assertEqual(self.engine.llm.requests,[])
        self.assertEqual(service.current(scope=scope.for_agent(agent))['workspace_id'],second['workspace_id'])
        result=(await self.post("/projects",agent_id=agent,action="clear")).json()
        self.assertTrue(result["ok"],result)
        self.assertEqual(self.runtime.store.rebind_subagent_project_state(agent,owner=self.scope.owner)["working_directory"],"")
        self.assertEqual((await self.get("/state",agent_id=agent)).json()["project_context"]["working_directory"],str(service.execution_workspace_root))
        self.assertEqual(service.current(scope=scope)["workspace_id"],first["workspace_id"])

    async def test_session_list_projects_use_batched_metadata_without_history_or_directory_probes(self):
        service, scope, first, second = self.catalog()
        a = (await self.post('/sessions', name='甲', request_id='group-a', project_id=first['workspace_id'])).json()['agent_id']
        b = (await self.post('/sessions', name='乙', request_id='group-b', project_id=second['workspace_id'])).json()['agent_id']
        c = (await self.post('/sessions', name='空', request_id='group-c')).json()['agent_id']
        # Tool-side selection must outrank the older Jobs binding, as /state does.
        service.select(scope=scope.for_agent(a), workspace_id=second['workspace_id'])
        with patch.object(service, '_root_from_record', side_effect=AssertionError('filesystem probe')), \
             patch.object(self.store, 'subagent_session_record', side_effect=AssertionError('full history read')), \
             patch.object(service.store, 'get_project_workspace_selections', wraps=service.store.get_project_workspace_selections) as selections, \
             patch.object(service.store, 'list_project_workspaces', wraps=service.store.list_project_workspaces) as catalog:
            rows = {row['agent_id']: row for row in self.workbench.sessions.list(self.scope)['sessions']}
        self.assertEqual(selections.call_count, 1)
        self.assertEqual(catalog.call_count, 1)
        for agent in (a, b):
            self.assertEqual(rows[agent]['project_summary']['project_id'], second['workspace_id'])
            self.assertEqual(rows[agent]['project_summary']['name'], second['display_name'])
            self.assertEqual(rows[agent]['project_summary']['working_directory'], second['working_directory'])
            self.assertNotIn('project_binding', rows[agent])
            self.assertNotIn('checkpoint', rows[agent])
        self.assertFalse(rows[c]['project_summary']['bound'])
        plain = self.store.list_subagents(owner=self.scope.owner, character_pack_id=self.scope.character, channel='desktop_pet')
        self.assertTrue(all('project_binding' not in row for row in plain['agents']))
        self.assertEqual(self.engine.llm.requests, [])

    async def test_selection_metadata_batch_is_bounded_and_does_not_return_other_keys(self):
        service, scope, first, _ = self.catalog()
        store = service.store
        self.assertEqual(store.get_project_workspace_selections(selection_keys=[]), {})
        self.assertEqual(store.get_project_workspace_selections(selection_keys=['missing']), {})
        self.assertEqual(store.get_project_workspace_selections(selection_keys=[scope.selection_key] * 51),
            {scope.selection_key: first['workspace_id']})
        with self.assertRaisesRegex(ValueError, 'project_selection_batch_too_large'):
            store.get_project_workspace_selections(selection_keys=[str(i) for i in range(51)])

    async def test_session_list_deferred_clear_and_unavailable_are_distinct(self):
        service, scope, first, second = self.catalog()
        agent = (await self.post('/sessions', name='运行', request_id='group-run', project_id=first['workspace_id'])).json()['agent_id']
        with patch.object(self.runtime, '_schedule', return_value=True):
            sent = (await self.post('/messages', agent_id=agent, message='开始', request_id='group-start')).json()
            await self.post('/projects', agent_id=agent, action='select', project_id=second['workspace_id'])
            summary = self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']
            self.assertEqual(summary['project_id'], second['workspace_id'])
            self.assertTrue(summary['pending'])
            self.assertEqual(self.store.get(sent['run_id'], owner=self.scope.owner).payload['working_directory'], first['working_directory'])
            await self.post('/projects', agent_id=agent, action='clear')
            summary = self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']
            self.assertFalse(summary['bound'])
            self.assertTrue(summary['pending'])
        with patch.object(self.engine, '_get_project_workspace_service', return_value=None):
            summary = self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']
        self.assertFalse(summary['available'])
        self.assertNotIn('bound', summary)

    async def test_archiving_selection_does_not_revive_its_jobs_project_id(self):
        service, scope, first, _ = self.catalog()
        agent = (await self.post('/sessions', name='失效', request_id='group-missing', project_id=first['workspace_id'])).json()['agent_id']
        service.archive(scope=scope.for_agent(agent), workspace_id=first['workspace_id'])
        summary = self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']
        self.assertEqual(summary['project_id'], '')
        self.assertTrue(summary['available'])
        self.assertTrue(summary['bound'])
        self.assertEqual(summary['working_directory'], first['working_directory'])
        self.assertEqual(summary['error'], '')

    async def test_tool_close_preserves_agent_root_but_never_revives_selected_project(self):
        service, scope, first, second = self.catalog()
        agent = (await self.post('/sessions', name='工具关闭', request_id='tool-close', project_id=first['workspace_id'])).json()['agent_id']
        child_scope = scope.for_agent(agent)
        context = ToolExecutionContext(self.scope.profile, self.scope.session, 0, {}, client_mode='desktop_pet',
            request_context={'actor_stable_id': self.scope.actor, 'actor_profile_user_id': self.scope.profile},
            agent_session=AgentSessionScope(agent, '工具关闭', self.scope.profile, self.scope.session, self.scope.character,
                working_directory=first['working_directory']))
        manager = ManageProjectWorkspaceToolHandler(service=service)
        selected = manager.execute(call={'action': 'select', 'workspace_id': second['workspace_id']}, context=context)
        self.assertEqual(selected.stream_events[0]['status'], 'succeeded')
        self.assertEqual(default_project_location(service, context)['working_directory'], second['working_directory'])
        self.assertEqual(self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']['project_id'], second['workspace_id'])
        result = manager.execute(call={'action': 'close'}, context=context)
        self.assertEqual(result.stream_events[0]['status'], 'succeeded')
        self.assertNotIn('selection_known', result.followup_context)
        self.assertIsNone(service.current(scope=child_scope))
        self.assertEqual(service.store.get_project_workspace_selections(selection_keys=[child_scope.selection_key]),
                         {child_scope.selection_key: ''})
        self.assertEqual(default_project_location(service, context),
                         {'workspace_id': '', 'working_directory': first['working_directory']})
        summary = self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']
        snapshot = (await self.get('/state', agent_id=agent)).json()['project_context']
        for value in (summary, snapshot):
            self.assertEqual(value['project_id'], '')
            self.assertTrue(value['selection_known'])
            self.assertEqual(value['working_directory'], first['working_directory'])
        self.assertEqual(service.current(scope=scope)['workspace_id'], first['workspace_id'])
        # A new admitted dialogue still uses the Agent's bound root, not Q or
        # the parent's latest selection, and does not restore a catalog choice.
        service.select(scope=scope, workspace_id=second['workspace_id'])
        with patch.object(self.runtime, '_schedule', return_value=True):
            sent = (await self.post('/messages', agent_id=agent, message='继续', request_id='after-tool-close')).json()
        job = self.store.get(sent['run_id'], owner=self.scope.owner)
        self.assertEqual(_request_from_job(job).working_directory, first['working_directory'])
        self.assertIsNone(service.current(scope=child_scope))
        self.assertEqual(self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']['project_id'], '')

    async def test_legacy_absent_selection_is_unknown_not_inferred_closed_or_selected(self):
        service, scope, first, _ = self.catalog()
        created = self.workbench.sessions.create(self.scope, name='旧会话', request_id='legacy-selection',
                                                 working_directory=first['working_directory'])
        agent = created['agent_id']
        self.runtime.bind_project(agent, owner=self.scope.owner,
                                  working_directory=first['working_directory'], project_id=first['workspace_id'])
        summary = self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']
        snapshot = (await self.get('/state', agent_id=agent)).json()['project_context']
        for value in (summary, snapshot):
            self.assertEqual(value['project_id'], '')
            self.assertFalse(value['selection_known'])
            self.assertEqual(value['error'], 'project_selection_unknown')
            self.assertEqual(value['working_directory'], first['working_directory'])
        self.assertFalse(summary['available'])
        # Closing even a legacy absent row establishes an explicit empty choice.
        service.close(scope=scope.for_agent(agent))
        self.assertTrue(self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']['selection_known'])

    async def test_selection_clear_keeps_empty_fact_and_does_not_clear_a_newer_selection(self):
        service, scope, first, second = self.catalog()
        service.select(scope=scope, workspace_id=second['workspace_id'])
        service.store.clear_project_workspace_selection(selection_key=scope.selection_key, workspace_id=first['workspace_id'])
        self.assertEqual(service.current(scope=scope)['workspace_id'], second['workspace_id'])
        service.close(scope=scope)
        self.assertEqual(service.store.get_project_workspace_selection(selection_key=scope.selection_key), '')
        self.assertEqual(service.store.get_project_workspace_selections(selection_keys=[scope.selection_key]), {scope.selection_key: ''})
        service.select(scope=scope, workspace_id=first['workspace_id'])
        self.assertEqual(service.current(scope=scope)['workspace_id'], first['workspace_id'])

    async def test_close_observing_empty_does_not_clear_concurrent_selection(self):
        service, scope, _, second = self.catalog()
        service.close(scope=scope)
        original_read = service.store.get_project_workspace_selection
        for absent in (False, True):
            with self.subTest(absent=absent):
                service.close(scope=scope)
                if absent:
                    with service.store._connect() as conn:
                        conn.execute('DELETE FROM project_workspace_selections WHERE selection_key = ?', (scope.selection_key,))

                def select_after_empty_read(*, selection_key):
                    observed = original_read(selection_key=selection_key)
                    self.assertEqual(observed, '')
                    service.store.set_project_workspace_selection(selection_key=selection_key, workspace_id=second['workspace_id'])
                    return observed

                with patch.object(service.store, 'get_project_workspace_selection', side_effect=select_after_empty_read):
                    result = service.close(scope=scope)
                self.assertFalse(result['closed'])
                self.assertEqual(service.current(scope=scope)['workspace_id'], second['workspace_id'])
        # Existing explicit unconditional-clear callers retain their semantics.
        service.store.clear_project_workspace_selection(selection_key=scope.selection_key)
        self.assertIsNone(service.current(scope=scope))

    async def test_closed_selection_keeps_missing_bound_directory_failure_visible(self):
        service, scope, first, _ = self.catalog()
        agent = (await self.post('/sessions', name='失效根', request_id='closed-missing', project_id=first['workspace_id'])).json()['agent_id']
        service.close(scope=scope.for_agent(agent))
        Path(first['working_directory']).rmdir()
        snapshot = (await self.get('/state', agent_id=agent)).json()['project_context']
        self.assertEqual(snapshot['project_id'], '')
        self.assertEqual(snapshot['working_directory'], first['working_directory'])
        self.assertEqual(snapshot['error'], 'workspace_missing')

    async def test_active_switch_does_not_rebind_open_or_recovered_request(self):
        service, scope, first, second=self.catalog()
        agent=(await self.post("/sessions",name="开发",request_id="active-project",project_id=first["workspace_id"])).json()["agent_id"]
        with patch.object(self.runtime,"_schedule",return_value=True):
            initial=(await self.post("/messages",agent_id=agent,message="开始",request_id="first-task")).json()
            self.assertTrue(initial["ok"],initial)
            job_id=initial["run_id"]
            changed=(await self.post("/projects",agent_id=agent,action="select",project_id=second["workspace_id"])).json()
            self.assertEqual(changed["status"],"deferred")
            current=self.store.get(job_id,owner=self.scope.owner)
            self.assertEqual(_request_from_job(current).working_directory,first["working_directory"])
            with patch.object(self.store, "subagent_session_record", side_effect=AssertionError("full history read")):
                context=(await self.get("/state",agent_id=agent)).json()["project_context"]
            self.assertEqual(context["running_directory"],first["working_directory"])
            self.assertEqual(context["working_directory"],second["working_directory"])
            self.assertEqual(context['project_id'],second['workspace_id'])
            self.assertTrue(context["pending"])
            steered=(await self.post("/messages",agent_id=agent,message="再查一处",request_id="interjection")).json()
            self.assertEqual(steered["run_id"],job_id)
            self.store.acknowledge_subagent_inputs(job_id, owner=self.scope.owner,
                source_ids=[item["source_id"] for item in self.store.subagent_inputs(job_id, owner=self.scope.owner)])
            self.assertTrue(self.store.seal_subagent_inputs(job_id,owner=self.scope.owner))
            following=(await self.post("/messages",agent_id=agent,message="下一轮",request_id="next-task")).json()
            self.assertNotEqual(following["run_id"],job_id)
            self.assertEqual(_request_from_job(self.store.get(following["run_id"],owner=self.scope.owner)).working_directory,second["working_directory"])
        self.assertEqual(service.current(scope=scope)["workspace_id"],first["workspace_id"])

    async def test_rules_snapshot_is_run_scoped_and_does_not_change_on_disk_refresh(self):
        _,_,first,_=self.catalog()
        agent=(await self.post("/sessions",name="规则",request_id="rules-agent",project_id=first["workspace_id"])).json()["agent_id"]
        with patch.object(self.runtime,"_schedule",return_value=True):
            run=(await self.post("/messages",agent_id=agent,message="执行",request_id="rules-run")).json()["run_id"]
        path=Path(first["working_directory"])/"AGENTS.md"
        path.write_text("先读地图\n",encoding="utf-8")
        before=read_project_instructions(first["working_directory"])
        saved=self.store.subagent_project_instructions(run,owner=self.scope.owner,snapshot=before)
        path.write_text("新版本约定\n",encoding="utf-8")
        again=self.store.subagent_project_instructions(run,owner=self.scope.owner,snapshot=read_project_instructions(first["working_directory"]))
        self.assertEqual(project_rules_prompt(saved),project_rules_prompt(again))
        self.assertEqual(self.store.subagent_project_instructions(run,owner=self.scope.owner),before)
        self.assertIn("新版本",read_project_instructions(first["working_directory"])["text"])

    async def test_unknown_agent_and_project_fail_before_any_selection_changes(self):
        service,scope,first,_=self.catalog()
        rejected=await self.post("/sessions",name="错误",request_id="bad-project",project_id="proj_"+"0"*32)
        self.assertEqual(rejected.status_code,400)
        self.assertEqual((await self.get("/sessions")).json()["sessions"],[])
        self.assertEqual((await self.get("/projects",agent_id="missing")).status_code,400)
        self.assertEqual(service.current(scope=scope)["workspace_id"],first["workspace_id"])

    async def test_open_local_folder_keeps_parent_selection_and_rejects_missing_directory(self):
        service,scope,first,_=self.catalog()
        folder=self.root/'local-project'
        folder.mkdir()
        created=(await self.post('/sessions',name='本机目录',request_id='local-folder',path=str(folder))).json()
        self.assertTrue(created['ok'],created)
        context=(await self.get('/state',agent_id=created['agent_id'])).json()['project_context']
        self.assertEqual(context['working_directory'],str(folder.resolve()))
        self.assertTrue(context['project_id'])
        self.assertEqual(service.current(scope=scope)['workspace_id'],first['workspace_id'])
        rejected=await self.post('/sessions',name='无效目录',request_id='bad-folder',path=str(folder/'missing'))
        self.assertEqual(rejected.status_code,400)
        self.assertEqual(len((await self.get('/sessions')).json()['sessions']),1)

    async def test_private_character_alias_does_not_change_the_agents_real_project_owner(self):
        from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy
        self.identity['real_user_id']='master'
        self.engine.owner_private_policy=OwnerPrivateSessionPolicy(enabled=True,master_qq='123',references=self.refs,
            manager=None,store=self.engine.store)
        self.scope=self.workbench.scope(self.identity)
        service, role_scope=self.workbench.projects.service_scope(self.scope)
        _, working_scope=self.workbench.projects.service_scope(self.scope,working=True)
        self.assertNotEqual(role_scope.owner_kind,working_scope.owner_kind)
        with self.engine.owner_private_policy.scope({**self.identity,'client_mode':'desktop_pet',
                '_memory_desktop_ref':self.scope.conversation_ref},character=self.scope.character):
            self.assertEqual(self.workbench.projects.service_scope(self.scope,working=True)[1],working_scope)
        character_project=service.create(scope=role_scope,display_name='角色项目')
        working_project=service.create(scope=working_scope,display_name='开发项目')
        page=(await self.get('/projects',working=True)).json()
        self.assertEqual([p['workspace_id'] for p in page['workspaces']],[working_project['workspace_id']])
        agent=(await self.post('/sessions',name='开发',request_id='private-project',project_id=working_project['workspace_id'])).json()['agent_id']
        changed=(await self.post('/projects',agent_id=agent,action='select',project_id=working_project['workspace_id'])).json()
        self.assertTrue(changed['ok'],changed)
        with patch.object(self.runtime,'_schedule',return_value=True):
            sent=(await self.post('/messages',agent_id=agent,message='继续开发',request_id='private-project-task')).json()
        self.assertTrue(sent['ok'],sent)
        self.assertEqual(service.current(scope=working_scope.for_agent(agent))['workspace_id'],working_project['workspace_id'])
        self.assertEqual(service.current(scope=role_scope)['workspace_id'],character_project['workspace_id'])
        self.assertEqual((await self.get('/state',agent_id=agent)).json()['project_context']['working_directory'],working_project['working_directory'])
        summary = self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']
        self.assertEqual(summary['project_id'], working_project['workspace_id'])
        self.assertEqual(summary['name'], working_project['display_name'])

    async def test_spawn_subagent_inherits_selected_project_or_marks_explicit_unbound(self):
        from companion_v01.tools.handlers.subagent import SpawnSubagentToolHandler
        service, scope, first, second = self.catalog()
        self.engine.tool_handlers = {
            'manage_project_workspace': ManageProjectWorkspaceToolHandler(service=service),
        }
        parent = (await self.post('/sessions', name='主助手', request_id='spawn-parent', project_id=second['workspace_id'])).json()['agent_id']
        spawn = SpawnSubagentToolHandler(
            engine=self.engine,
            runtime=self.runtime,
            conversation_ref_issuer=self.refs.issue,
        )

        parent_ctx = ToolExecutionContext(
            profile_user_id=self.scope.profile,
            session_id=self.scope.session,
            character_pack_id=self.scope.character,
            client_mode='desktop_pet',
            now_ts=1700000000,
            visual_payload={},
            current_user_source_id='src-spawn-1',
            invocation_id='inv-spawn-1',
            request_context={
                'actor_stable_id': self.scope.actor,
                'actor_profile_user_id': self.scope.profile,
                '_memory_desktop_ref': self.scope.conversation_ref,
            },
            agent_session=AgentSessionScope(
                agent_id=parent,
                label='主助手',
                parent_profile_user_id=self.scope.profile,
                parent_session_id=self.scope.session,
                parent_character_pack_id=self.scope.character,
                conversation_ref=self.scope.conversation_ref,
            ),
        )
        created_bound = spawn.execute(call={'type': 'spawn_subagent', 'label': '后端子代理'}, context=parent_ctx)
        self.assertFalse(created_bound.capability_result.is_error, created_bound.followup_context)
        child_bound_id = created_bound.capability_result.value['agent_id']

        unbound_parent = (await self.post('/sessions', name='空闲助手', request_id='spawn-unbound-parent')).json()['agent_id']
        unbound_ctx = ToolExecutionContext(
            profile_user_id=self.scope.profile,
            session_id=self.scope.session,
            character_pack_id=self.scope.character,
            client_mode='desktop_pet',
            now_ts=1700000001,
            visual_payload={},
            current_user_source_id='src-spawn-2',
            invocation_id='inv-spawn-2',
            request_context={
                'actor_stable_id': self.scope.actor,
                'actor_profile_user_id': self.scope.profile,
                '_memory_desktop_ref': self.scope.conversation_ref,
            },
            agent_session=AgentSessionScope(
                agent_id=unbound_parent,
                label='空闲助手',
                parent_profile_user_id=self.scope.profile,
                parent_session_id=self.scope.session,
                parent_character_pack_id=self.scope.character,
                conversation_ref=self.scope.conversation_ref,
            ),
        )
        created_unbound = spawn.execute(call={'type': 'spawn_subagent', 'label': '临时子代理'}, context=unbound_ctx)
        self.assertFalse(created_unbound.capability_result.is_error, created_unbound.followup_context)
        child_unbound_id = created_unbound.capability_result.value['agent_id']

        listed = {item['agent_id']: item['project_summary'] for item in self.workbench.sessions.list(self.scope)['sessions']}
        bound_summary = listed[child_bound_id]
        self.assertTrue(bound_summary['available'], bound_summary)
        self.assertTrue(bound_summary['selection_known'], bound_summary)
        self.assertEqual(bound_summary['project_id'], second['workspace_id'])
        self.assertEqual(bound_summary['name'], second['display_name'])
        self.assertEqual(bound_summary['error'], '')

        unbound_summary = listed[child_unbound_id]
        self.assertTrue(unbound_summary['available'], unbound_summary)
        self.assertTrue(unbound_summary['selection_known'], unbound_summary)
        self.assertFalse(unbound_summary['bound'], unbound_summary)
        self.assertEqual(unbound_summary['project_id'], '')
        self.assertEqual(unbound_summary['error'], '')

        # Rebinding child manually and replaying the exact idempotent spawn call must not overwrite child's selection.
        service.select(scope=scope.for_agent(child_bound_id), workspace_id=first['workspace_id'])
        replayed = spawn.execute(call={'type': 'spawn_subagent', 'label': '后端子代理'}, context=parent_ctx)
        self.assertTrue(replayed.capability_result.value.get('duplicate'))
        self.assertEqual(service.current(scope=scope.for_agent(child_bound_id))['workspace_id'], first['workspace_id'])


class ProjectRulesReadingTests(unittest.TestCase):
    def test_missing_rules_no_timestamp_and_strict_text_budget(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            self.assertEqual(project_rules_prompt(read_project_instructions(temp)),"")
            path=root/"AGENTS.md"
            path.write_bytes(b'\xef\xbb\xbfFollow project rules.\r\n')
            value=read_project_instructions(temp)
            self.assertEqual(value["text"],"Follow project rules.\n")
            self.assertEqual(value,read_project_instructions(temp))
            path.write_bytes(b'x'*(64*1024+1))
            with self.assertRaisesRegex(ProjectWorkspaceError,"project_rules_too_large"):read_project_instructions(temp)
            path.write_bytes(b'\xff\xfe')
            with self.assertRaisesRegex(ProjectWorkspaceError,"project_rules_not_utf8"):read_project_instructions(temp)


class ProjectRulesWireTests(unittest.TestCase):
    setUp = agent_fixtures.AgentSessionRuntimeTests.setUp
    wire_model = agent_fixtures.AgentSessionRuntimeTests.wire_model
    wire_jobs = agent_fixtures.AgentSessionRuntimeTests.wire_jobs
    submit = agent_fixtures.AgentSessionRuntimeTests.submit

    def test_recovered_run_uses_persisted_rules_without_rereading_disk(self):
        self.wire_model([{'role':'assistant','content':'Recovered.'}])
        self.wire_jobs()
        path = self.root / 'AGENTS.md'
        path.write_text('RECOVER_OLD_RULES',encoding='utf-8')
        with patch.object(self.runtime,'_schedule',return_value=True):
            receipt = self.submit(idempotency_key='recover-rules')
        self.jobs.subagent_project_instructions(receipt['job_id'],owner=self.owner,
            snapshot=read_project_instructions(str(self.root)))
        path.write_text('NEW_RULES_FOR_NEXT_RUN',encoding='utf-8')
        restored = _request_from_job(self.jobs.get(receipt['job_id'],owner=self.owner))
        with patch('companion_v01.project_workspaces.instructions.read_project_instructions') as reader:
            result = self.driver(restored,cancelled=lambda:False)
        self.assertEqual(result.status,'succeeded',result)
        reader.assert_not_called()
        self.assertIn('RECOVER_OLD_RULES',str(self.wire_requests))
        self.assertNotIn('NEW_RULES_FOR_NEXT_RUN',str(self.wire_requests))

    def test_unreadable_rules_fail_before_any_model_request(self):
        self.wire_model([])
        (self.root/'AGENTS.md').write_bytes(b'\xff\xfe')
        result = self.driver(self.request,cancelled=lambda:False)
        self.assertEqual(result.status,'failed')
        self.assertEqual(result.reason,'project_rules_not_utf8')
        self.assertEqual(self.wire_requests,[])

    def test_rule_edit_mid_tools_keeps_exact_request_prefix_and_next_run_refreshes(self):
        path = self.root / "AGENTS.md"
        path.write_text("CACHE_RULE_V1: read the map first.", encoding="utf-8")
        self.wire_model([agent_fixtures.native("web_search", {"query": "first"}, "one"),
            agent_fixtures.native("web_search", {"query": "second"}, "two"),
            {"role": "assistant", "content": "Checked."}, {"role": "assistant", "content": "Next run."}])
        def execute(**kwargs):
            path.write_text("CACHE_RULE_V2: updated for the next run.", encoding="utf-8")
            return ToolExecutionResult(tool_type="web_search", followup_context="Original tool result.")
        self.engine.tool_handlers["web_search"].execute = execute
        result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(len(self.wire_requests), 3)
        original = self.wire_requests[0]["messages"]
        self.assertIn("CACHE_RULE_V1", str(original))
        for request in self.wire_requests[:3]:
            self.assertEqual(request["messages"][:len(original)], original)
            self.assertEqual(str(request["messages"]).count("CACHE_RULE_V1"), 1)
            self.assertNotIn("CACHE_RULE_V2", str(request["messages"]))
        self.assertEqual(self.driver(self.request, cancelled=lambda: False).status, "succeeded")
        self.assertIn("CACHE_RULE_V2", str(self.wire_requests[-1]["messages"]))
        self.assertNotIn("CACHE_RULE_V1", str(self.wire_requests[-1]["messages"]))
