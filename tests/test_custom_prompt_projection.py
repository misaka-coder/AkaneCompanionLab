"""Real workbench selection ledger, MemCore sources and provider projection boundaries."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace as NS

from companion_v01.agent.contracts import AgentSessionScope, AgentSessionConfig
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.memcore_integration import MemcoreManager
from companion_v01.memcore_integration.projection.tool_instructions import CUSTOM_PROMPT_PREFIX
from companion_v01.prompts.contracts import ContextRequest
from companion_v01.prompts.context.custom_prompts import requested_preferences
from companion_v01.prompts.context.memory_projection import _read_provider_history


class CustomPromptProjectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'memory.db'
        self.store = HostJobStore(Path(tmp.name) / 'jobs.db')
        self.coords = dict(profile_user_id='master', session_id='desk1', character_pack_id='cecilia')
        self.scope = dict(owner=HostJobOwner('master', 'desk1'), character_pack_id='cecilia',
                          channel='desktop_pet', agent_id='')
        self._start()

    def _start(self):
        self.manager = MemcoreManager(backend='memcore', storage_path=self.path, visible_scope='conversation',
                                     enable_flavor=False, shadow_compare=False, llm=None, embedding_provider=None)
        self.addCleanup(self.manager.close)
        self.engine = NS(job_store=self.store, memcore_manager=self.manager,
                         llm=NS(chat_provider_protocol=lambda **kw: 'openai_chat'))

    def begin(self, source, coords=None):
        result = self.manager.begin_input_turn({'source_id': source, 'content': 'real message', 'timestamp': 1700000000},
                                               **(coords or self.coords))
        self.assertTrue(result['ok'], result)
        return result['turn_id']

    def request(self, source='u1', *, mode=ClientMode.DESKTOP_PET, coords=None, agent=None):
        return ContextRequest(**(coords or self.coords), user_message='real message', recent_raw=[],
            confirmed_snippets=[], now_ts=1700000000, current_user_source_id=source,
            current_input_transient=not source, client_context=ClientProtocolContext(effective_mode=mode),
            request_projection_state={'_agent_config': agent} if agent else {})

    def read(self, req):
        p = _read_provider_history(self.engine, req, current_source_id=req.current_user_source_id,
                                   excluded_prompt_sources=set())
        self.assertTrue(p['ok'], p)
        return p

    @staticmethod
    def blocks(projection):
        return [m['content'] for m in [*projection['history_turns'], *projection['active_turn_messages']]
                if str(m.get('content', '')).startswith('【书桌自定义提示更新')]

    def change(self, *, action='apply', title='我的排版', text='短句为主', keep=False, revision=0, id=None, agent_id=''):
        fields = {} if action == 'end' else dict(title=title, text=text, keep_on_compaction=keep)
        if id:
            fields['id'] = id
        self.store.change_custom_prompts(**{**self.scope, 'agent_id': agent_id}, generation=0, action=action,
                                         expected_revision=revision, fields=fields)

    def bump(self, *, history):
        from memcore.store import generations
        system = self.manager._get_system(**self.coords)
        db = system.store._db
        with db._lock:
            bump = (generations._increment_compaction_generation_locked if history else
                    generations._increment_projection_generation_locked)
            bump(db, system.namespace)
            db._conn.commit()

    def test_tail_revisions_idempotence_restart_and_generation(self):
        turn = self.begin('u1')
        req = self.request()
        with patch.object(self.manager, '_reconcile_custom_prompts', side_effect=AssertionError('unused')):
            self.assertFalse(self.blocks(self.read(req)))
        self.change(keep=True)
        self.change(keep=False, revision=1, text='仅限这段对话')
        first = self.read(req)
        self.assertEqual(first['active_turn_messages'][0]['role'], 'user')
        self.assertIn('real message', first['current_message']['content'])
        block, = self.blocks(first)
        self.assertIn('短句为主', block)
        self.assertIn('仅限这段对话', block)
        self.assertEqual(first['active_turn_messages'], self.read(req)['active_turn_messages'])
        self.bump(history=False)
        self.assertEqual(self.blocks(self.read(req)), [block])
        self.assertTrue(self.manager.complete_input_turn(turn_id=turn,
            assistant_record={'source_id': 'a1', 'content': 'plain reply'}, memory_metadata=None, **self.coords)['ok'])
        self.manager.close()
        self._start()
        self.begin('u2')
        req = self.request('u2')
        self.assertEqual(self.blocks(self.read(req)), [block])
        active = self.store.custom_prompt_active(**self.scope, generation=0)
        self.change(id=active[0]['id'], action='update', revision=2, text='保留新指示', keep=True)
        updated = self.blocks(self.read(req))
        self.assertEqual(len(updated), 2)
        self.assertIn('替换', updated[-1])
        self.assertIn('保留新指示', updated[-1])
        self.assertNotIn('仅限这段对话', updated[-1])
        self.bump(history=True)
        renewed = self.read(req)
        fresh, = self.blocks(renewed)
        self.assertIn('保留新指示', fresh)
        self.assertNotIn('仅限这段对话', fresh)
        self.assertEqual(len(renewed['request_background_source_groups']), 2)
        self.assertEqual(len(self.store.custom_prompt_active(**self.scope, generation=1)), 1)
        self.assertEqual(self.blocks(self.read(req)), [fresh])
        self.store.change_custom_prompts(**self.scope, generation=1, action='end', expected_revision=3,
                                         fields={'id': active[0]['id']})
        ended = self.blocks(self.read(req))
        self.assertEqual(len(ended), 2)
        self.assertIn('结束', ended[-1])
        self.assertNotIn('保留新指示', ended[-1])
        self.assertEqual(self.blocks(self.read(req)), ended)
        self.bump(history=True)
        self.assertEqual(self.blocks(self.read(req)), [])

    def test_branch_and_physical_owner_isolation(self):
        turn = self.begin('u1')
        self.change(text='parent-secret')
        self.assertIn('parent-secret', self.blocks(self.read(self.request()))[0])
        # Same actual memory coordinates (e.g. owner's shared QQ/desktop history).
        with patch.object(self.store, 'custom_prompt_scope_used', side_effect=AssertionError('QQ never consults desk')):
            self.assertFalse(self.blocks(self.read(self.request(mode=ClientMode.QQ_TEXT))))
        self.assertTrue(self.manager.complete_input_turn(turn_id=turn,
            assistant_record={'source_id':'a1', 'content':'plain reply'}, memory_metadata=None, **self.coords)['ok'])
        self.begin('fork-point')
        agent = AgentSessionScope('subagent_branch', 'writer', 'master', 'desk1', 'cecilia')
        child = agent.memory_coordinates
        self.assertEqual(self.manager.custom_prompt_generation(**child), 0)
        self.assertNotIn(('subagent_branch','subagent_branch',''), self.manager._systems)
        self.manager.fork_memory_before_input(source_coordinates=self.coords, agent_id=agent.agent_id, source_id='fork-point')
        self.begin('child-u', child)
        config = AgentSessionConfig(agent, None, None, '')
        req = self.request('child-u', coords=child, agent=config)
        before = self.read(req)
        self.assertFalse(self.blocks(before))
        self.assertTrue(any(s.startswith(CUSTOM_PROMPT_PREFIX)
                            for group in before['request_background_source_groups'] for s in group))
        self.change(agent_id=agent.agent_id, text='child-only')
        own = self.blocks(self.read(req))
        self.assertEqual(len(own), 1)
        self.assertIn('child-only', own[0])
        self.assertNotIn('parent-secret', own[0])
        self.assertNotIn('child-only', ''.join(self.blocks(self.read(self.request('fork-point')))))
        self.assertIsNone(requested_preferences(self.engine, self.request('child-u', agent=config)))

    def test_transient_without_open_turn_uses_ephemeral_tail_only(self):
        self.change(text='readable once')
        result = self.read(self.request(''))
        self.assertFalse(self.blocks(result))
        self.assertIn('readable once', result['custom_prompt_tail'])
        self.begin('u1')
        result = self.read(self.request())
        self.assertNotIn('custom_prompt_tail', result)
        self.assertIn('readable once', self.blocks(result)[0])
