"""Explicit driver handoffs survive Job settlement; artifact storage is not sending."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.delivery.agent_replies import build_qq_agent_reply_sender
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.tools.protocol.invocation import NATIVE_TOOL_CALL_FIELD, NATIVE_OPENAI, TOOL_SOURCE_FIELD, TOOL_INVOCATION_ID_FIELD
from tests import test_subagent_engine as fixtures


def handoff(handle="gen_delivery", *, mode="file", kind="generated_file_ready", send=True):
    key = "file" if kind == "file_ready" else "generated_file"
    return {"type": kind, key: {"generated_handle": handle, "handle": "not-the-exact-handle"},
            "send_to_user": send, "delivery_mode": mode}


class SubagentFileDeliveryIntentTests(unittest.TestCase):
    setUp = fixtures.SubagentEngineTests.setUp

    def run_job(self, events, *, outcomes=None, allowed=True, final_only=False, publication_raises=False):
        owner = HostJobOwner(self.request.parent_profile_user_id, self.request.parent_session_id)
        store = HostJobStore(self.root / "file-jobs.db")
        background = BackgroundTaskRunner({"subagents": 1})
        self.addCleanup(background.close)
        runtime = build_subagent_runtime(engine=self.engine, store=store, background_tasks=background,
            completion_publisher=None, completion_work=None, conversation_ref_issuer=lambda _: "parent-ref")
        self.engine.job_store = store
        gateway = NapCatQQGateway()
        sends, lookups = [], []
        replies = list(outcomes or [{"ok": True}])
        self.transport_calls = []
        artifact_path = self.root / "result.wav"
        artifact_path.write_bytes(b"isolated transport fixture")

        def prepare(**kwargs):
            lookups.append(kwargs)
            self.assertEqual((kwargs["profile_user_id"], kwargs["session_id"]),
                             (owner.profile_user_id, owner.session_id))
            if not allowed:
                return {"ok": False, "reason": "managed_artifact_unavailable"}
            return {"ok": True, "files": [{"handle": kwargs["target"], "name": "result.wav",
                "absolute_path": str(artifact_path), "source_type": "generated", "source_id": "artifact-1",
                "generated_id": "artifact-1", "mime_type": "audio/wav"}]}

        original_send = gateway.send_generated_files

        def transport(context, file_events, **kwargs):
            sends.append(file_events)
            return original_send(context, file_events, **kwargs)

        def leaf_send(context, **kwargs):
            self.transport_calls.append(kwargs)
            result = replies.pop(0) if replies else {"ok": True}
            return dict(result)

        self.engine._get_generated_file_service = lambda: SimpleNamespace(send_file=prepare)
        self.enterContext(patch.object(gateway, "send_generated_files", side_effect=transport))
        self.enterContext(patch.object(gateway, "send_file", side_effect=leaf_send))
        self.enterContext(patch.object(gateway, "send_voice", side_effect=leaf_send))
        self.enterContext(patch.object(gateway, "send_reply", return_value={"ok": True}))
        self.engine.agent_reply_senders.register("qq", build_qq_agent_reply_sender(
            engine=self.engine, qq_gateway=gateway))
        context = QQMessageContext(should_respond=True, reason="test", user_id=10001, target_id=10001,
            profile_user_id=owner.profile_user_id, session_id=owner.session_id)
        if final_only:
            def stream(_payload):
                yield {"type": "final", "payload": {"speech": "", "tool_events": events,
                    "artifacts": [{"handle": "gen_registration_only"}]}}
            self.enterContext(patch.object(self.engine, "_process_turn_stream_inner", side_effect=stream))
        else:
            # Real shared tool loop and finalization repeat the same events in
            # final.tool_events; only the external producer is isolated.
            handler = self.engine.tool_handlers["web_search"]
            self.enterContext(patch.object(handler, "execute", return_value=ToolExecutionResult(
                tool_type="web_search", stream_events=events, followup_context="prepared")))
            self.engine.llm.responses = [fixtures.response({NATIVE_TOOL_CALL_FIELD: {
                "type": "web_search", "query": "fixture", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "prepare-file"}}), fixtures.response({"text": "Prepared."})]
        if publication_raises:
            self.enterContext(patch.object(self.engine, "publish_subagent_progress", side_effect=RuntimeError("offline")))
        admitted = runtime.submit(owner=owner, task=self.request.task, label="文件伙伴",
            working_directory=self.request.working_directory, allowed_tools=self.request.allowed_tools,
            model=self.request.model, execution_context={**self.request.execution_context, "client_mode": "qq_text"},
            conversation_ref="parent-ref", channel="qq_text", origin="dialogue",
            reply_delivery={"channel": "qq", "context": context.to_delivery_context()})
        self.assertTrue(admitted["ok"], admitted)
        self.assertTrue(background.wait_idle(lane="subagents", timeout=5))
        job = store.get(admitted["job_id"], owner=owner)
        self.assertEqual(job.status, "succeeded", job)
        return store, owner, job, sends, lookups

    def finish(self, store, owner, job):
        return asyncio.run(_dispatch_host_job_completion(self.engine, None, store.get(job.job_id, owner=owner)))

    def test_registration_and_artifacts_alone_do_not_authorize_delivery(self):
        store, owner, job, sends, lookups = self.run_job([handoff(send=False)], final_only=True)
        self.assertNotIn("deliveries", job.result)
        self.assertEqual(job.artifacts[0]["handle"], "gen_registration_only")
        self.assertTrue(self.finish(store, owner, job).ok)
        self.assertEqual((sends, lookups), ([], []))

    def test_successful_progress_and_repeated_final_do_not_resend(self):
        store, owner, job, sends, _ = self.run_job([handoff(mode="voice")])
        self.assertEqual(job.result["deliveries"], [{"handle": "gen_delivery", "delivery_mode": "voice", "name": ""}])
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0][0]["delivery_mode"], "voice")
        self.assertTrue(self.finish(store, owner, job).ok)
        self.assertTrue(self.finish(store, owner, job).ok)
        self.assertEqual(len(sends), 1)

    def test_explicit_progress_failure_is_retried_once_at_terminal(self):
        store, owner, job, sends, _ = self.run_job([handoff(kind="file_ready", mode="both")],
            outcomes=[{"ok": False, "reason": "fixture_rejected"}, {"ok": True}])
        self.assertEqual(len(sends), 1)
        self.assertFalse(job.checkpoint["agent_reply_delivery"]["file_receipts"]["gen_delivery"]["ok"])
        self.assertTrue(self.finish(store, owner, job).ok)
        self.assertTrue(self.finish(store, owner, job).ok)
        self.assertEqual(len(sends), 2)
        self.assertEqual(sends[1][0]["delivery_mode"], "both")

    def test_final_payload_explicit_events_are_kept_once_without_progress(self):
        event = handoff(mode="both")
        store, owner, job, sends, _ = self.run_job([event, event, handoff(send=False)], final_only=True)
        self.assertEqual(len(job.result["deliveries"]), 1)
        self.assertEqual(sends, [])
        self.assertTrue(self.finish(store, owner, job).ok)
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0][0]["delivery_mode"], "both")

    def test_same_handle_different_explicit_modes_survive_provider_normalization(self):
        store, owner, job, sends, _ = self.run_job([
            handoff(mode="file"), handoff(mode="voice"), handoff(mode="file")])
        self.assertEqual([(item["handle"], item["delivery_mode"]) for item in job.result["deliveries"]],
                         [("gen_delivery", "file"), ("gen_delivery", "voice")])
        self.assertEqual(len(self.transport_calls), 2)
        self.assertTrue(self.finish(store, owner, job).ok)
        self.assertTrue(self.finish(store, owner, job).ok)
        self.assertEqual(len(self.transport_calls), 2)

    def test_only_real_explicit_file_ready_event_types_authorize_delivery(self):
        implicit = handoff()
        implicit["send_to_user"] = 1
        store, owner, job, sends, _ = self.run_job([
            {**handoff(), "type": "file_unavailable"}, implicit, {"type": "file_ready", "send_to_user": True},
            {"type": "progress", "send_to_user": True, "file": {"handle": "gen_not_a_handoff"}}], final_only=True)
        self.assertNotIn("deliveries", job.result)
        self.assertTrue(self.finish(store, owner, job).ok)
        self.assertEqual(sends, [])

    def test_unknown_progress_is_preserved_without_repeating_transport(self):
        store, owner, job, sends, _ = self.run_job([handoff()], outcomes=[{
            "ok": False, "status": "unknown", "reason": "fixture_timeout", "code": "timeout"}])
        self.assertEqual(len(self.transport_calls), 1)
        self.assertFalse(self.finish(store, owner, job).ok)
        self.assertFalse(self.finish(store, owner, job).ok)
        self.assertEqual(len(self.transport_calls), 1)
        saved = store.get(job.job_id, owner=owner).delivery_receipt["agent_reply"]["file_receipts"]["gen_delivery"]
        self.assertEqual(saved["results"][0]["status"], "unknown")
        self.assertEqual(saved["results"][0]["source_id"], "artifact-1")

    def test_progress_publisher_exception_does_not_erase_explicit_intent(self):
        with self.assertLogs("akane.agent", level="ERROR"):
            store, owner, job, sends, _ = self.run_job([handoff()], publication_raises=True)
        self.assertEqual(len(job.result["deliveries"]), 1)
        self.assertEqual(sends, [])
        self.assertTrue(self.finish(store, owner, job).ok)
        self.assertEqual(len(sends), 1)

    def test_terminal_retry_cannot_prepare_a_handle_outside_parent_scope(self):
        store, owner, job, sends, lookups = self.run_job([handoff()], allowed=False)
        self.assertFalse(self.finish(store, owner, job).ok)
        self.assertEqual(sends, [])
        self.assertGreaterEqual(len(lookups), 2)
        receipt = store.get(job.job_id, owner=owner).delivery_receipt
        self.assertEqual(receipt["reason"], "managed_artifact_unavailable")

    def test_failed_cancelled_or_withdrawn_turn_has_no_terminal_intent(self):
        for payload, cancelled in (({"_transient_final_failure": True}, False),
                                   ({"status": "stopped"}, False), ({}, True),
                                   ({"_goal_continuation_skipped": True}, False)):
            with self.subTest(payload=payload, cancelled=cancelled):
                def stream(_input):
                    yield handoff()
                    yield {"type": "final", "payload": {**payload, "tool_events": [handoff()]}}
                with patch.object(self.engine, "_process_turn_stream_inner", side_effect=stream):
                    result = self.driver(self.request, cancelled=lambda: cancelled)
                self.assertEqual(result.deliveries, ())

    def test_revoked_completion_before_execution_does_not_enter_stream(self):
        store = HostJobStore(self.root / "withdrawn.db")
        self.engine.job_store = store
        request = replace(self.request, input_record={"_host_completion_job_ids": ["missing-job"]})
        with patch.object(self.engine, "_process_turn_stream_inner") as stream:
            result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.deliveries, ())
        stream.assert_not_called()

    def test_completion_revoked_during_execution_drops_terminal_intent(self):
        self.engine.job_store = SimpleNamespace(get=lambda *_args, **_kwargs: SimpleNamespace())
        request = replace(self.request, input_record={"_host_completion_job_ids": ["completion-job"]})

        def stream(_input):
            yield handoff()
            yield {"type": "final", "payload": {"tool_events": [handoff()]}}

        with patch.object(self.engine, "_process_turn_stream_inner", side_effect=stream), patch(
                "companion_v01.tools.results.continuation.job_followup", side_effect=[
                    SimpleNamespace(requires_model=True), SimpleNamespace(requires_model=False)]):
            result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.deliveries, ())


if __name__ == "__main__":
    unittest.main()
