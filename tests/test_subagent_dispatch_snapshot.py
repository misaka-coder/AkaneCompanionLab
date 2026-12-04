"""Registration/retry and signed-scope boundaries for native dispatch snapshots."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.memcore_integration.dispatch_snapshot import (DispatchSnapshot, UnavailableSnapshot,
    prepare_dispatch_snapshots, publish_dispatch_snapshot)
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.subagent import SpawnSubagentToolHandler
from companion_v01.tools.protocol.invocation import TOOL_SOURCE_FIELD, NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD
from tests.test_memcore_retention_anchor_slice import _manager


class DispatchAdmissionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.manager = _manager(tmp.name); self.addCleanup(self.manager.close)
        self.refs = ConversationReferenceAuthority(root / 'key', instance_id='tests')
        self.engine = SimpleNamespace(owner_private_policy=SimpleNamespace(references=self.refs), memcore_manager=self.manager)
        self.runtime = HostSubagentJobRuntime(store=HostJobStore(root/'jobs.db'),providers=None,provider_name='test',background_tasks=Mock())
        self.coordinates = dict(profile_user_id='master', session_id='isolated-chat',character_pack_id='role')
        self.call = {'type':'spawn_subagent','inherit_context':True,TOOL_SOURCE_FIELD:NATIVE_OPENAI,TOOL_INVOCATION_ID_FIELD:'invoke'}
        self.storeargs = dict(owner=HostJobOwner('master','isolated-chat'),channel='desktop_pet', character_pack_id='role')
        self.reg = dict(**self.storeargs, idempotency_key='stable',actor_id='desktop:master',label='child',conversation_ref=self.refs.issue_desktop(**self.coordinates))

    def _open(self, coordinates):
        return self.manager.begin_input_turn({'source_id':'root-input','role':'user','content':'BEFORE','timestamp':1}, **coordinates)['turn_id']

    def _prepare(self, **overrides):
        args = dict(client_mode='desktop_pet', coordinates=self.coordinates, request_context={'_memory_desktop_ref':self.reg['conversation_ref']},agent_session=None,input_source_id='root-input',turn_id='unknown')
        return prepare_dispatch_snapshots(self.engine, [self.call], **{**args, **overrides})['invoke']

    def test_requires_native_verified_isolated_turn_and_never_imports_into_existing_session(self):
        for parent in (dict(self.coordinates,session_id='master'), dict(self.coordinates,session_id='qq_group_shared_1')):
            proof = self.refs.issue_desktop(**parent)
            cut = self._prepare(coordinates=parent,request_context={'_memory_desktop_ref':proof})
            self.assertEqual(cut.reason,'subagent_snapshot_scope_unsupported')
        for extra in ({'client_mode':'qq_text'}, {'request_context':{'_memory_desktop_ref':'fake'}}, {'coordinates':dict(self.coordinates,character_pack_id='other')}):
            self.assertEqual(self._prepare(**extra).reason,'subagent_snapshot_scope_unsupported')
        self.assertEqual(self._prepare().reason,'subagent_snapshot_boundary_unavailable')
        handler = SpawnSubagentToolHandler(engine=self.engine,runtime=self.runtime,conversation_ref_issuer=self.refs.issue)
        ctx = ToolExecutionContext(**self.coordinates, now_ts=1, visual_payload={}, invocation_id='invoke', client_mode='desktop_pet')
        for extra, reason in (({'agent_id':'existing'},'subagent_snapshot_requires_new_agent'), ({},'subagent_snapshot_boundary_unavailable')):
            failed = handler.execute(call={**self.call,**extra,'task':'Do not deliver'},context=ctx)
            self.assertTrue(failed.capability_result.is_error)
            self.assertEqual(failed.capability_result.reason,reason)
        self.assertIsNone(handler.normalize_call({**self.call,'inherit_context':'yes'}))
        self.assertFalse(self.runtime.store.list_subagents(**self.storeargs)['agents'])
        self.runtime.background_tasks.assert_not_called()

    def test_working_agent_uses_its_own_namespace_not_the_parent_coordinates(self):
        source = AgentSessionScope('subagent_'+'f'*32,'source','master','master','role',conversation_ref=self.refs.issue_desktop(profile_user_id='master',session_id='master',character_pack_id='role'))
        turn = self._open(source.memory_coordinates)
        cut = self._prepare(coordinates=source.memory_coordinates, agent_session=source, turn_id=turn)
        self.assertIsInstance(cut,DispatchSnapshot)
        self.assertEqual(cut.boundary.namespace.user_id,source.agent_id)

    def test_failed_capture_creates_no_registration_and_crash_retry_reuses_only_verified_snapshot(self):
        cut = self._prepare(turn_id=self._open(self.coordinates)); self.assertIsInstance(cut, DispatchSnapshot)
        def publish(agent_id, existing):
            publish_dispatch_snapshot(self.manager, agent_id=agent_id,snapshot=cut,existing=existing)
        def register(fn):
            return self.runtime.register(**self.reg,snapshot_id=cut.identity,initialize_snapshot=fn)
        def fail(*args): raise RuntimeError('injected')
        self.assertFalse(register(fail)['ok'])
        self.assertFalse(self.runtime.store.list_subagents(**self.storeargs)['agents'])
        with patch.object(self.runtime.store,'create',return_value={'ok':False,'reason':'store_unavailable'}):
            self.assertFalse(register(publish)['ok'])
        self.assertFalse(self.runtime.store.list_subagents(**self.storeargs)['agents'])
        with patch('memcore.dispatch_snapshot.copy_dispatch_boundary',side_effect=AssertionError('must not copy again')):
            recovered = register(publish); duplicate = register(publish)
        self.assertTrue(recovered['ok'], recovered); self.assertTrue(duplicate['duplicate'])
        self.assertEqual(duplicate['agent_id'],recovered['agent_id'])
        from companion_v01.memcore_integration.dispatch_snapshot import verify_dispatch_snapshot
        identity = self.runtime.store.registration_snapshot_id(recovered['agent_id'],owner=self.storeargs['owner'])
        self.assertEqual(identity,cut.identity)
        key = (recovered['agent_id'], recovered['agent_id'], '')
        self.manager._branch_paths(key)[0].unlink()
        with self.assertRaises(OSError):
            verify_dispatch_snapshot(self.manager, recovered['agent_id'], identity)
        self.assertFalse(register(publish)['ok'])
        self.assertFalse(self.runtime.register(**self.reg)['ok'])  # Same key cannot silently switch mode.
        self.runtime.background_tasks.submit.assert_not_called()
