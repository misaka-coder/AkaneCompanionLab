"""Authenticated prompts use the physical desk, not the mutable memory alias."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from companion_v01.jobs.store.service import HostJobStore
from tests import test_workbench_sessions as fixture


PATH = '/custom-prompts'
PREFERENCE = dict(title='格式与语言', text='请用中文，以短段落解释。', keep_on_compaction=False)


class WorkbenchPromptTests(unittest.IsolatedAsyncioTestCase):
    post = fixture.WorkbenchSessionTests.post
    get = fixture.WorkbenchSessionTests.get
    asyncTearDown = fixture.WorkbenchSessionTests.asyncTearDown

    async def asyncSetUp(self):
        await fixture.WorkbenchSessionTests.asyncSetUp(self)
        self.identity['real_user_id'] = 'master'
        self.scope = self.workbench.scope(self.identity)
        self.generation = Mock(return_value=7)
        self.engine.memcore_manager = SimpleNamespace(custom_prompt_generation=self.generation)

    async def state(self, **scope):
        result = await self.get(PATH, **scope)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers['cache-control'], 'no-store')
        return result.json()

    async def change(self, action, revision, want=200, **fields):
        result = await self.post(PATH, action=action, expected_revision=revision, **fields)
        self.assertEqual(result.status_code, want, result.text)
        return result.json()

    async def test_library_and_active_copies_independent_across_desks_and_agents(self):
        agent = (await self.post('/sessions', name='测试会话', request_id='test')).json()['agent_id']
        await self.change('save_template', 0, **PREFERENCE)
        template, = (await self.state(agent_id=agent))['templates']
        self.assertEqual(template['text'], PREFERENCE['text'])
        await self.change('apply', 0, **PREFERENCE, agent_id=agent)
        self.generation.assert_called_with(profile_user_id=agent, session_id=agent, character_pack_id='')
        item, = (await self.state(agent_id=agent))['active']
        self.assertNotEqual(item['id'], template['id'])
        await self.change('save_template', 1, id=template['id'], **{**PREFERENCE, 'text': 'edited library'})
        other = await self.state(user_id='desktop-other')
        self.assertEqual(other['templates'][0]['text'], 'edited library')
        self.assertEqual(other['active'], [])
        self.assertEqual((await self.state())['active'], [])
        self.assertEqual((await self.state(character_pack_id='other'))['templates'], [])
        await self.change('delete_template', 2, id=template['id'])
        unchanged = await self.state(agent_id=agent)
        self.assertEqual(unchanged['templates'], [])
        self.assertEqual(unchanged['active'], [item])
        self.assertEqual(unchanged['active_revision'], 1)
        # New service instance over the same database observes the exact activation.
        store = HostJobStore(self.store.database_path)
        self.assertEqual(store.custom_prompt_active(**self.scope.view_coordinates(agent), generation=7), [item])
        self.assertFalse(store.custom_prompt_scope_used(**self.scope.view_coordinates()))
        await self.change('end', 1, id=item['id'], agent_id=agent)
        self.assertTrue(store.custom_prompt_scope_used(**self.scope.view_coordinates(agent)))
        self.assertEqual((await self.state(agent_id=agent))['active'], [])
        self.assertEqual(self.engine.llm.requests, [])

    async def test_stage_two_expires_only_unchecked_and_edits_never_revive(self):
        self.workbench.material_identity = Mock(return_value=('private-owner', 'private-session'))
        await self.change('apply', 0, **PREFERENCE)
        await self.change('apply', 1, **{**PREFERENCE, 'title': 'keep', 'keep_on_compaction': True})
        self.generation.assert_called_with(profile_user_id='private-owner', session_id='private-session', character_pack_id='cecilia')
        temporary, kept = (await self.state())['active']
        self.assertEqual(self.store.custom_prompt_active(**self.scope.view_coordinates(), generation=6), [])
        self.generation.return_value = 8
        self.assertEqual((await self.state())['active'], [kept])
        await self.change('update', 2, 409, id=temporary['id'], **PREFERENCE)
        await self.change('update', 2, id=kept['id'], **{**PREFERENCE, 'text': 'updated'})
        item, = (await self.state())['active']
        self.assertEqual((item['id'], item['revision'], item['text']), (kept['id'], 3, 'updated'))
        self.generation.return_value = 7
        await self.change('apply', 3, 409, **PREFERENCE)
        self.generation.return_value = 9
        self.assertEqual((await self.state())['active'], [])

    async def test_authority_no_arbitrary_scope_or_cross_session(self):
        url = '/api/bots/one/workbench' + PATH
        self.assertEqual((await self.client.get(url, params=self.identity)).status_code, 401)
        self.assertEqual((await self.client.post(url, json={**self.identity, 'action':'apply'})).status_code, 401)
        for fields, status in [({'real_user_id':'stranger'}, 403), ({'user_id':'subagent_fake'}, 400),
                ({'user_id':'qq_private_1'}, 400), ({'user_id':'../bad'}, 400),
                ({'character_pack_id':'service:one:two'}, 400), ({'profile_user_id':'master'}, 400),
                ({'generation':100}, 400), ({'agent_id':'nonexistent'}, 404)]:
            with self.subTest(fields=fields):
                self.assertEqual((await self.get(PATH, **fields)).status_code, status)
        agent = (await self.post('/sessions', name='agent', request_id='agent')).json()['agent_id']
        await self.change('save_template', 0, 404, **PREFERENCE, agent_id=agent, user_id='other')
        self.engine.store.ensure_session(profile_user_id='master', session_id='desktop', character_pack_id='bound')
        await self.change('save_template', 0, 404, **PREFERENCE)

    async def test_cas_race_unknown_replay_and_limits(self):
        options = dict(action='apply', expected_revision=0, **PREFERENCE)
        a, b = await asyncio.gather(self.post(PATH, **options), self.post(PATH, **options))
        self.assertEqual(sorted([a.status_code, b.status_code]), [200, 409])
        self.assertEqual((await self.post(PATH, **options)).status_code, 409)
        snapshot = await self.state()
        self.assertEqual((snapshot['active_revision'], len(snapshot['active'])), (1, 1))
        for invalid in [{'keep_on_compaction':1}, {'text':' '}, {'text':'x'*4001}, {'title':'x'*81},
                {'generation':777}, {'id':'0'*32}]:
            with self.subTest(fields=list(invalid)):
                await self.change('apply', 1, 400, **{**PREFERENCE, **invalid})
        # Send JSON's ASCII escape literally; httpx's json= encoder itself
        # refuses to emit a lone surrogate before the ASGI route is reached.
        malformed = json.dumps({**self.identity, **options, 'expected_revision':1, 'text':'\ud800'})
        rejected = await self.client.post('/api/bots/one/workbench' + PATH, content=malformed,
            headers={**self.headers, 'Content-Type':'application/json'})
        self.assertEqual(rejected.status_code, 400)
        await self.change('apply', 1, **{**PREFERENCE,'text':'x'*4000})
        await self.change('apply', 2, 400, **{**PREFERENCE,'text':'x'*4000})
        for rev in range(2,8):
            await self.change('apply', rev, **PREFERENCE)
        await self.change('apply', 8, 400, **PREFERENCE)
        self.assertEqual((await self.state())['active_revision'], 8)

    async def test_unknown_generation_is_not_zero_or_evidence_of_expiry(self):
        self.generation.side_effect = RuntimeError('secret internal provider detail')
        await self.change('save_template', 0, **PREFERENCE)
        self.assertEqual((await self.state())['active'], [])  # Fresh empty selection needs no memory I/O.
        self.generation.assert_not_called()
        self.assertEqual((await self.change('apply', 0, 503, **PREFERENCE))['detail'], 'custom_prompt_generation_unavailable')
        self.generation.side_effect = None
        await self.change('apply', 0, **PREFERENCE)
        self.generation.side_effect = RuntimeError('no read')
        self.assertEqual((await self.get(PATH)).status_code, 503)
        self.generation.side_effect = None
        self.assertEqual(len((await self.state())['active']), 1)
