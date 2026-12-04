"""Project identity comes from the fork intent, never the parent's latest choice."""
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from tests import test_workbench_branches as branch_fixtures


class WorkbenchBranchProjectTests(IsolatedAsyncioTestCase):
    asyncSetUp = branch_fixtures.WorkbenchBranchTests.asyncSetUp
    asyncTearDown = branch_fixtures.WorkbenchBranchTests.asyncTearDown
    source = branch_fixtures.WorkbenchBranchTests.source
    get = branch_fixtures.WorkbenchBranchTests.get
    post = branch_fixtures.WorkbenchBranchTests.post

    async def test_both_branch_modes_freeze_selection_before_retry(self):
        service, scope = self.workbench.projects.service_scope(self.scope)
        a = service.create(scope=scope, display_name='A')
        b = service.create(scope=scope, display_name='B')
        event = f'event:{self.source()}'
        for mode in ('fork_after', 'edit'):
            with self.subTest(mode=mode):
                service.select(scope=scope, workspace_id=a['workspace_id'])
                body = dict(event_id=event, request_id=mode)
                if mode == 'edit':
                    body.update(text='branch')
                else:
                    body.update(mode=mode)
                with patch.object(self.runtime, 'register', return_value={'ok': False, 'reason': 'try_again'}):
                    self.assertFalse((await self.post('/branches', **body)).is_success)
                service.select(scope=scope, workspace_id=b['workspace_id'])
                result = await self.post('/branches', **body)
                self.assertTrue(result.is_success, result.text)
                agent = result.json()['agent_id']
                target = scope.for_agent(agent)
                self.assertEqual(service.current(scope=target)['workspace_id'], a['workspace_id'])
                state = (await self.get('/state', agent_id=agent)).json()['project_context']
                self.assertEqual(state['working_directory'], a['working_directory'])
                self.assertEqual(state['project_id'], a['workspace_id'])
                self.assertEqual(service.current(scope=scope)['workspace_id'], b['workspace_id'])
                service.close(scope=target)
                replay = (await self.post('/branches', **body)).json()
                self.assertEqual(replay['agent_id'], agent)
                self.assertIsNone(service.current(scope=target))

    async def test_fork_of_unbound_role_keeps_explicit_empty_selection_without_binding_default_root(self):
        service, scope = self.workbench.projects.service_scope(self.scope)
        result = await self.post('/branches', mode='fork_after', event_id=f'event:{self.source()}', request_id='unbound')
        self.assertTrue(result.is_success, result.text)
        agent = result.json()['agent_id']
        key = scope.for_agent(agent).selection_key
        self.assertEqual(service.store.get_project_workspace_selections(selection_keys=[key]), {key: ''})
        summary = self.workbench.sessions.list(self.scope)['sessions'][0]['project_summary']
        self.assertFalse(summary['bound'])
        self.assertTrue(summary['selection_known'])

    def old_fork(self, key, directory, *, bound=None, mode='fork_after', coordinates=None, **fields):
        created = self.workbench.sessions.create(self.scope, name=key, request_id=key,
            working_directory=directory if bound is None else bound)
        agent = created['agent_id']
        coordinates = coordinates or self.workbench.branches.coordinates(self.scope)
        self.engine.store.reserve_conversation_branch(**coordinates, request_id=key, branch_id=key,
            fingerprint=key, source_agent_id='', event_id='event:12',
            snapshot={'mode': mode, 'directory': directory, **fields})
        self.engine.store.update_conversation_branch(key, **coordinates, agent_id=agent, status='ready', data={'mode': mode})
        return agent

    async def test_legacy_fork_repairs_real_selection_from_owned_root_not_parent(self):
        service, scope = self.workbench.projects.service_scope(self.scope)
        host = self.root / 'original-project'
        host.mkdir()
        a = service.bind_existing(scope=scope, host_directory=host)
        b = service.create(scope=scope, display_name='B')
        cwd = a['working_directory']
        agents = {key: self.old_fork(key, cwd) for key in ('sidebar', 'state', 'closed', 'rebound')}
        service.close(scope=scope.for_agent(agents['closed']))
        service.select(scope=scope.for_agent(agents['rebound']), workspace_id=b['workspace_id'])
        state = (await self.get('/state', agent_id=agents['state'])).json()['project_context']
        self.assertEqual(state['project_id'], a['workspace_id'])
        service.select(scope=scope, workspace_id=b['workspace_id'])
        with patch.object(service, '_root_from_record', side_effect=AssertionError('directory probe')):
            rows = {s['agent_id']: s['project_summary'] for s in self.workbench.sessions.list(self.scope)['sessions']}
        for key, expected in [('sidebar', a), ('state', a), ('rebound', b)]:
            self.assertEqual(rows[agents[key]]['project_id'], expected['workspace_id'])
            self.assertEqual(service.current(scope=scope.for_agent(agents[key]))['workspace_id'], expected['workspace_id'])
        self.assertEqual(rows[agents['closed']]['project_id'], '')
        self.assertTrue(rows[agents['closed']]['selection_known'])
        self.assertEqual(service.current(scope=scope)['workspace_id'], b['workspace_id'])

    async def test_no_backfill_without_matching_route_and_unique_active_owned_root(self):
        service, scope = self.workbench.projects.service_scope(self.scope)
        a = service.create(scope=scope, display_name='A')
        other = service.scope_for(profile_user_id='other', session_id='other', client_mode='desktop_pet')
        foreign = service.create(scope=other, display_name='Foreign')
        archived = service.create(scope=scope, display_name='Archived')
        service.archive(scope=scope, workspace_id=archived['workspace_id'])
        cwd = a['working_directory']
        self.old_fork('wrong-character', cwd, coordinates={**self.workbench.branches.coordinates(self.scope), 'character_pack_id':'other'})
        self.old_fork('foreign', foreign['working_directory'])
        self.old_fork('archived', archived['working_directory'])
        self.old_fork('changed-binding', cwd, bound=foreign['working_directory'])
        self.old_fork('other-mode', cwd, mode='native_prefix')
        self.old_fork('known-format-with-unknown-selection', cwd, project_id=None)
        self.old_fork('subdirectory', cwd + '/nested')
        rows = self.workbench.sessions.list(self.scope)['sessions']
        self.assertEqual(len(rows), 7)
        for item in rows:
            self.assertFalse(item['project_summary']['selection_known'], item)
            self.assertIsNone(service.current(scope=scope.for_agent(item['agent_id'])))
