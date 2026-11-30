"""Late results are real stimuli, not another request to repeat the last answer."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from companion_v01.agent.completions.continuation import prepare_completion_turn
from companion_v01.channels.protocol import ClientMode
from companion_v01.conversation.job_completions import completion_batch_key, completion_metadata, host_job_completion_request
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.results import stored_tool_result
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.completions.delivery import record_completion_delivery
from companion_v01.replies.normalization import _project_reply_surface, _apply_display_and_silence
from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
from companion_v01.tools.contracts import ToolExecutionResult
from tests.test_qq_voice_delivery import FakeQQGateway


class CompletionDeltaFollowupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.jobs = HostJobStore(self.root / "jobs.db")
        self.inbox = SessionInboxStore(self.root / "inbox.db")
        self.owner = HostJobOwner("master", "conversation")
        self.engine = SimpleNamespace(job_store=self.jobs)

    def put(self, number, *, managed=True, failed=False):
        created = self.jobs.create(owner=self.owner, capability_source="tool", capability_id="browse_memory",
            payload={"managed_invocation": True} if managed else {}, idempotency_key=f"call-{number}",
            argument_fingerprint=f"args-{number}", character_pack_id="cecilia", channel="qq_text",
            delivery_target="ref", turn_id="origin-1", tool_call_id=f"call-{number}",
            completion_mode="agent", memory_mode="timeline")
        self.assertTrue(created["ok"], created)
        job_id = created["job_id"]
        claimed = self.jobs.claim(job_id, worker_id="fixture")
        if failed:
            settled = self.jobs.fail(job_id, claim_token=claimed["claim_token"], error="fixture_lookup_failed", retryable=False)
        else:
            settled = self.jobs.succeed(job_id, claim_token=claimed["claim_token"], result_summary=f"terminal-{number}-END",
                result=stored_tool_result(ToolExecutionResult(tool_type="browse_memory", followup_context=f"terminal-{number}-END")))
        self.assertTrue(settled["ok"], settled)
        job = self.jobs.get(job_id, owner=self.owner)
        request = host_job_completion_request(job)
        payload = {"message": request.message, "memory_message": request.message, "timestamp": 100 + number,
            "client_mode": "qq_text", "turn_kind": "plugin_event", "character_pack_id": "cecilia",
            "extra_context": "existing-context", "memory_idempotency_key": request.idempotency_key,
            "plugin_external_event": {"event_type": request.event_type, "source": request.source, "data": dict(request.data)}}
        inserted = self.inbox.enqueue(session_key="master\0conversation", profile_user_id="master",
            session_id="conversation", source="qq", kind="turn", source_event_id=request.idempotency_key,
            payload={"turn_payload": payload, "host_completion": completion_metadata(request,
                {"channel": "qq", "profile": "master", "session": "conversation", "character": "cecilia"})})
        return job, self.inbox.get(inserted["item_id"])

    def test_managed_single_result_keeps_delta_guidance_after_message_replacement(self):
        job, item = self.put(1)
        turn = prepare_completion_turn(self.engine, [item])
        self.assertIsNone(turn.prepared_frame)
        self.assertIn("terminal-1-END", turn.payload["message"])
        self.assertEqual(turn.payload["message"], turn.payload["memory_message"])
        self.assertEqual(turn.payload["_host_completion_job_ids"], [job.job_id])
        context = turn.payload["extra_context"]
        for marker in ("existing-context", "后台完成续接", "原回合答复", "新增事实", "空 speech", "origin-1", "实际回执"):
            self.assertIn(marker, context)
        self.assertEqual(self.jobs.get(job.job_id, owner=self.owner).model_consumed_by, "")

    def test_batched_results_remain_distinct_without_fabricating_consumption(self):
        first, one = self.put(1)
        second, two = self.put(2)
        claim = self.inbox.claim_next("master\0conversation", worker_id="fixture", batch_key=completion_batch_key)
        self.assertEqual(len(claim["items"]), 2)
        turn = prepare_completion_turn(self.engine, claim["items"])
        for marker in ("terminal-1-END", "terminal-2-END"):
            self.assertIn(marker, turn.payload["message"])
        self.assertIn("origin-1", turn.payload["extra_context"])
        self.assertEqual(turn.payload["extra_context"].count("【后台完成续接】"), 1)
        self.assertEqual(turn.model_job_ids, frozenset((first.job_id, second.job_id)))
        for job in (first, second):
            self.assertEqual(self.jobs.get(job.job_id, owner=self.owner).model_consumed_by, "")

    def test_failed_or_nonmanaged_result_is_not_suppressed_by_delta_guidance(self):
        for number, managed in ((1, True), (2, False)):
            with self.subTest(managed=managed):
                job, item = self.put(number, managed=managed, failed=True)
                turn = prepare_completion_turn(self.engine, [item])
                self.assertIsNone(turn.prepared_frame)
                self.assertIn("fixture_lookup_failed", turn.payload["message"])
                self.assertIn("失败", turn.payload["extra_context"])
                self.assertIn(job.job_id, turn.model_job_ids)

    def test_consumed_completion_does_not_start_a_model_just_for_delta_guidance(self):
        job, item = self.put(1)
        self.jobs.consume_model_completion(job, consumed_by="actual-provider-turn")
        turn = prepare_completion_turn(self.engine, [item])
        self.assertEqual(turn.model_job_ids, frozenset())
        self.assertTrue(turn.prepared_frame["_deliberate_silence"])
        self.assertNotIn("后台完成续接", turn.payload["extra_context"])

    def test_explicit_qq_silence_sends_nothing_and_settles_completion(self):
        job, item = self.put(1)
        turn = prepare_completion_turn(self.engine, [item])
        _, frame, silent = _project_reply_surface({"speech": "", "emotion": "neutral"},
            client_context=SimpleNamespace(effective_mode=ClientMode.QQ_TEXT, has_capability=lambda _: False),
            allow_deliberate_silence=False)
        self.assertTrue(silent)
        _apply_display_and_silence(frame, explicit_silence=silent)
        frame["tool_events"] = []
        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(engine=SimpleNamespace(), qq_gateway=gateway,
            context=SimpleNamespace(session_id="conversation", profile_user_id="master", reply_mode="text", is_group=False),
            turn_payload=turn.payload, prepared_frame=frame,
            config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True))
        self.assertEqual(gateway.text_sends, [])
        self.assertEqual(result["send_result"]["reason"], "model_silence")
        # This fixture supplied a prepared frame, not a request observer. Even
        # successful silence/delivery cannot manufacture model consumption.
        self.assertEqual(self.jobs.get(job.job_id, owner=self.owner).model_consumed_by, "")
        record_completion_delivery(self.engine, [item], ok=True, model_status="completed", delivery_status="skipped")
        saved = self.jobs.get(job.job_id, owner=self.owner)
        self.assertEqual(saved.model_consumed_by, "")
        self.assertEqual(saved.delivery_receipt["model_status"], "completed")


if __name__ == "__main__":
    unittest.main()
