"""Streaming display deltas must not rewrite the durable public process log per token."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import time
import unittest
from unittest.mock import Mock, patch

from companion_v01.agent.completions.dispatch import publish_subagent_progress
from companion_v01.agent.subagents.driver import EngineSubagentDriver
from companion_v01.agent.subagents.contracts import SubagentStartRequest
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.observations import observation_scope
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.model_runtime.runtime import LLMRuntime


def chunk(text):
    return NS(choices=[NS(delta=NS(content=text, reasoning_content=''))], usage=None)


def make_runtime():
    runtime = LLMRuntime.__new__(LLMRuntime)
    runtime._build_completion_kwargs = lambda **_: {'model': 'local'}
    runtime._observe_completion_request = lambda **_: None
    runtime._persistent_turn_messages_from_payload = lambda **_: []
    runtime._record_cache_metrics = lambda *a, **k: None
    runtime._record_metric = lambda *a, **k: None
    runtime._capture_runtime_error = lambda *a, **k: None
    runtime._close_stream = lambda _: None
    return runtime


class BodyStreamDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        self.store = HostJobStore(Path(self.temp) / 'jobs.db')
        self.owner = HostJobOwner('owner', 'parent')
        created = self.store.create(owner=self.owner, capability_source='subagent', capability_id='test.agent',
            payload={'child_session_id': 'child'}, idempotency_key='run', argument_fingerprint='run')
        self.run_id = created['job_id']
        self.store.claim(self.run_id, worker_id='fixture')
        self.runtime = NS(store=self.store, record_progress=Mock(side_effect=lambda **kwargs:
            self.store.append_subagent_progress(kwargs['run_id'], owner=kwargs['owner'], event=kwargs['event'])))
        self.engine = NS(host_subagent_jobs=self.runtime)
        self.engine.publish_subagent_progress = lambda **kwargs: publish_subagent_progress(self.engine, **kwargs)
        self.driver = EngineSubagentDriver(self.engine)
        self.request = SubagentStartRequest(task='test', child_session_id='child',
            parent_profile_user_id='owner', parent_session_id='parent', run_id=self.run_id, execution_epoch=1)

    def test_incremental_only_events_do_not_read_or_rewrite_job(self):
        with patch.object(self.store, 'get', wraps=self.store.get) as reads:
            for kind in ('speech_chunk', 'speech_unit_text', 'voice_segment', 'voice_unit_end'):
                result = self.driver._publish(self.request, {'type': kind, 'text': 'visible text', 'progress_id': kind})
                self.assertEqual(result['status'], 'ignored')
                self.assertNotIn('delivery_ok', result)
            self.assertEqual(reads.call_count, 0)
        self.runtime.record_progress.assert_not_called()

    def test_plain_body_observed_intact_before_terminal_without_per_chunk_checkpoint(self):
        runtime = make_runtime()
        source = '正文连续输出' * 600
        parts = [source[i:i+18] for i in range(0, len(source), 18)]
        observed = []
        runtime._create_completion = lambda **_: iter(chunk(text=part) for part in parts)
        received = []
        started = time.perf_counter()
        with observation_scope(lambda *event: observed.append(event)), patch.object(self.store, 'get', wraps=self.store.get) as reads:
            for i, event in enumerate(runtime._stream_chat_json(bundle=NS(model='local'),system_prompt='',user_prompt='',
                    fallback={}, temperature=0,prompt_cache_key='test',plain_output=True)):
                if event.get('type') == 'speech_chunk':
                    received.append(event['text'])
                self.driver._publish(self.request, {**event, 'progress_id': str(i), 'execution_epoch': 1})
            read_count = reads.call_count
        self.assertEqual(''.join(received), source)
        visible = ''.join(data['text'] for kind, data, *_ in observed if kind == 'model_delta' and data['kind'] == 'text')
        self.assertEqual(visible, source)
        self.assertEqual(observed[-1][0], 'model_end')
        progress = self.store.subagent_progress(self.run_id, owner=self.owner)
        self.assertTrue(any(event['type'] == 'progress' for event in progress))
        self.assertFalse(any(event['type'] == 'speech_chunk' for event in progress))
        self.assertLess(read_count, len(parts) // 2)
        print(f'body-stream chunks={len(parts)} reads={read_count} checkpoint_writes={self.runtime.record_progress.call_count} seconds={time.perf_counter()-started:.4f}')

    def test_semantic_events_and_epoch_checks_are_not_dropped(self):
        for i, kind in enumerate(('progress', 'assistant_stage_decision', 'final', 'turn_stopped', 'file_ready')):
            self.engine.publish_subagent_progress(agent_id='child', run_id=self.run_id, owner=self.owner,
                event={'type':kind, 'text':'semantic event', 'progress_id':str(i), 'execution_epoch':1})
        self.assertEqual(self.runtime.record_progress.call_count, 5)
        result = self.engine.publish_subagent_progress(agent_id='child', run_id=self.run_id, owner=self.owner,
            event={'type':'progress','text':'old worker','execution_epoch':2})
        self.assertEqual(result['reason'], 'agent_progress_execution_epoch_mismatch')
        self.assertEqual(self.runtime.record_progress.call_count, 5)


if __name__ == '__main__':
    unittest.main()
