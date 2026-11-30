"""Claim epochs isolate recovered delivery cursors without losing old receipts.

Real Jobs checkpoint/view storage and QQ delivery run against temporary stores
and a local transport substitute. Claim scheduling/CAS is tested by its owner;
only the lookup's current claim epoch is controlled at this delivery boundary.
"""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from companion_v01.agent.completions.dispatch import (
    _delivery_context, _send_agent_output, publish_subagent_progress,
)
from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.channels.desktop.workbench.sessions import WorkbenchScope
from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.delivery.agent_replies import build_qq_agent_reply_sender
from companion_v01.channels.qq.delivery.stream import QQTextReplyStream
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore


class AgentRecoveryDeliveryIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = HostJobStore(Path(self.temp.name) / "jobs.db")
        self.owner = HostJobOwner("master", "parent")
        self.config = SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True, QQ_STREAM_IMMEDIATE_SEGMENTS=0)
        self.context = QQMessageContext(should_respond=True, reason="test", user_id=10001, target_id=10001,
            profile_user_id="master", session_id="parent", reply_mode="text")
        self.gateway = NapCatQQGateway()
        self.sends = []
        self.transport_results = []

        def transport(action, params, *, timeout):
            self.assertEqual(action, "send_private_msg")
            self.sends.append("".join(item["data"]["text"] for item in params["message"]
                                      if item["type"] == "text"))
            return self.transport_results.pop(0) if self.transport_results else {
                "ok": True, "status": "sent", "data": {"message_id": len(self.sends)}}

        self.enterContext(patch.object(self.gateway, "_call_and_track_outbound", side_effect=transport))
        self.enterContext(patch("config.QQ_REPLY_SEGMENT_DELAY_SECONDS", 0))
        self.sender = build_qq_agent_reply_sender(engine=None, qq_gateway=self.gateway, config_module=self.config)
        self.prior = {}

    def send(self, *, epoch=1, sequence=None, text="", kind="speech_segment", deliveries=None):
        context = {**self.context.to_delivery_context(), "_agent_execution_epoch": epoch}
        event = None if sequence is None else {"type": kind, "text": text,
            "execution_epoch": epoch, "delivery_sequence": sequence}
        self.prior = self.sender(delivery_context=context, text=text if event is None else "",
            stream_event=event, deliveries=deliveries, prior_delivery=self.prior)
        self.prior = json.loads(json.dumps(self.prior))
        return self.prior

    def test_epoch_two_sequence_zero_follows_legacy_nine_and_old_or_duplicate_is_no_send(self):
        old = self.send(sequence=9, text="第一轮正文。")
        self.assertEqual(old["stream"]["last_sequence"], 9)
        self.assertNotIn("sequence_identity_version", old["stream"])
        recovered = self.send(epoch=2, sequence=0, text="恢复后正文。")
        self.assertEqual(self.sends, ["第一轮正文", "恢复后正文"])
        self.assertEqual(recovered["stream"]["sequence_identity_version"], 2)
        self.assertEqual(recovered["stream"]["execution_epoch"], 2)
        self.assertEqual(recovered["stream"]["last_sequence"], 0)
        baseline = json.loads(json.dumps(recovered))
        self.send(epoch=2, sequence=0, text="重复事件不得发送。", deliveries=[{"handle": "gen_duplicate"}])
        self.send(epoch=1, sequence=100, text="旧轮迟到不得发送。", deliveries=[{"handle": "gen_late"}])
        self.assertEqual(self.sends, ["第一轮正文", "恢复后正文"])
        self.assertEqual(self.prior["stream"], baseline["stream"])
        self.assertEqual(self.prior["file_receipts"], baseline["file_receipts"])

    def test_recovery_preserves_sent_unknown_tool_receipts_and_file_dedup(self):
        self.transport_results = [{"ok": False, "status": "execution_unknown", "reason": "timeout"}]
        first = self.send(sequence=8, text="发送结果未知。")
        self.assertFalse(first["ok"])
        self.send(sequence=9, text="已确认发送。")
        self.prior["stream"]["tool_delivered"] = {"tool-message": "工具已发送的文字。"}
        self.prior["file_receipts"] = {
            "gen_sent": {"ok": True, "status": "sent", "delivery_mode": "file"},
            "gen_unknown": {"ok": False, "status": "unknown", "reason": "timeout"},
        }
        receipts = json.loads(json.dumps(self.prior["stream"]["results"]))
        files = json.loads(json.dumps(self.prior["file_receipts"]))
        result = self.send(epoch=2, sequence=0, kind="assistant_stage_decision", deliveries=[
            {"handle": "gen_sent", "delivery_mode": "file"}, {"handle": "gen_unknown"}])
        self.assertEqual(result["stream"]["results"], receipts)
        self.assertEqual(result["stream"]["streamed"], ["已确认发送。"])
        self.assertEqual(result["stream"]["tool_delivered"], {"tool-message": "工具已发送的文字。"})
        self.assertEqual(result["file_receipts"], files)
        self.assertFalse(result["ok"], "Old unknown must remain unresolved after a new epoch")
        self.send(epoch=2, text="工具已发送的文字。发送结果未知。已确认发送。新的尾句。")
        self.assertEqual(self.sends, ["发送结果未知", "已确认发送", "新的尾句"])

    def test_recovery_does_not_replay_old_preface(self):
        self.send(sequence=9, text="先前已经说明。")
        self.send(epoch=2, sequence=0, text="先前已经说明。新增的说明。")
        self.assertEqual(self.sends, ["先前已经说明", "新增的说明"])

    def test_real_tool_text_receipt_survives_epoch_and_is_not_replayed_as_progress(self):
        self.prior = self.sender(delivery_context=self.context.to_delivery_context(), text="",
            stream_event={"type": "qq_visible_action_receipt", "execution_epoch": 1,
                "delivery_sequence": 9, "ok": True, "status": "success", "message_id": "tool-ack",
                "current_conversation_text": "工具已经发送。"})
        self.assertEqual(self.sends, [])  # This receipt observes an earlier send, not a new tool call.
        self.send(epoch=2, sequence=0, text="工具已经发送。恢复新说明。")
        self.assertEqual(self.sends, ["恢复新说明"])
        self.assertEqual(self.prior["stream"]["tool_delivered"], {"tool-ack": "工具已经发送。"})

    def test_disabled_stream_final_receipt_indexes_are_namespaced_and_preserved(self):
        self.config.QQ_STREAM_REPLIES_ENABLED = False
        self.send(text="旧终局正文。")
        old_receipts = json.loads(json.dumps(self.prior["text_receipts"]))
        self.send(epoch=2, text="旧终局正文。恢复新终局。")
        self.assertEqual(self.sends, ["旧终局正文", "恢复新终局"])
        self.assertEqual(self.prior["text_receipts"][:len(old_receipts)], old_receipts)
        self.assertEqual(self.prior["stream"]["text_receipt_start"], len(old_receipts))
        self.send(epoch=2, text="旧终局正文。恢复新终局。")
        self.assertEqual(self.sends, ["旧终局正文", "恢复新终局"])

    def test_legacy_unidentified_unknown_final_is_not_retried_after_recovery(self):
        old_receipts = [{"ok": False, "status": "unknown", "reason": "timeout"}]
        self.prior = {"text_receipts": list(old_receipts)}
        result = self.send(epoch=2, text="不能猜旧未知正文。")
        self.assertFalse(result["ok"])
        self.assertEqual(self.sends, [])
        self.assertEqual(result["text_receipts"], old_receipts)

    def test_stream_legacy_snapshot_and_plain_sequence_dedup_remain_unchanged(self):
        stream = QQTextReplyStream(qq_gateway=self.gateway, context=self.context,
            config_module=self.config, state={"last_sequence": 9})
        self.assertFalse(stream.consume({"type": "speech_segment", "delivery_sequence": 0, "text": "不要发"}))
        self.assertTrue(stream.consume({"type": "speech_segment", "delivery_sequence": 10, "text": "仍用旧序号。"}))
        self.assertEqual(self.sends, ["仍用旧序号"])
        self.assertNotIn("execution_epoch", stream.snapshot())

    def create_job(self):
        delivery = {"channel": "qq_text", "context": self.context.to_delivery_context()}
        created = self.store.create(owner=self.owner, capability_source="subagent", capability_id="test.agent",
            payload={"child_session_id": "child", "reply_delivery": delivery},
            idempotency_key="test-run", argument_fingerprint="test-run")
        self.run_id = created["job_id"]
        self.store.claim(self.run_id, worker_id="fixture")
        self.attempts = 1
        get = self.store.get
        self.enterContext(patch.object(self.store, "get", side_effect=lambda *args, **kwargs:
            replace(get(*args, **kwargs), attempts=self.attempts)))
        runtime = SimpleNamespace(store=self.store, record_progress=Mock(side_effect=lambda **kwargs:
            self.store.append_subagent_progress(kwargs["run_id"], owner=kwargs["owner"], event=kwargs["event"])))
        self.engine = SimpleNamespace(host_subagent_jobs=runtime,
            agent_reply_senders={"qq_text": self.sender})

    def publish(self, epoch, sequence, text):
        return publish_subagent_progress(self.engine, agent_id="child", run_id=self.run_id, owner=self.owner,
            event={"type": "progress", "text": text, "execution_epoch": epoch,
                "progress_id": str(sequence) if epoch == 1 else f"recovery-v2:{epoch}:{sequence}",
                "delivery_sequence": sequence})

    def test_dispatch_checkpoint_restoration_rejects_stale_progress_before_record_and_send(self):
        self.create_job()
        self.assertTrue(self.publish(1, 9, "旧轮第九句。")["delivery_ok"])
        self.attempts = 2
        self.assertTrue(self.publish(2, 0, "恢复从零开始。")["delivery_ok"])
        calls = self.engine.host_subagent_jobs.record_progress.call_count
        self.assertEqual(self.publish(1, 10, "旧轮晚到。")["reason"], "agent_progress_execution_epoch_mismatch")
        self.assertEqual(self.engine.host_subagent_jobs.record_progress.call_count, calls)
        self.assertTrue(self.publish(2, 0, "恢复从零开始。")["duplicate"])
        self.assertEqual(self.sends, ["旧轮第九句", "恢复从零开始"])
        checkpoint = self.store.get(self.run_id, owner=self.owner).checkpoint["agent_reply_delivery"]
        reopened = HostJobStore(Path(self.temp.name) / "jobs.db").get(self.run_id, owner=self.owner)
        self.assertEqual(reopened.checkpoint["agent_reply_delivery"], checkpoint)
        self.assertEqual(checkpoint["stream"]["execution_epoch"], 2)

    def test_delivery_context_preserves_legacy_keys_and_versions_recovered_claim(self):
        job = SimpleNamespace(payload={"child_session_id": "child"}, job_id="run", recovery_epoch=0, attempts=1)
        self.assertEqual(_delivery_context(job, {})["_agent_run_epoch"], 0)
        job.attempts = 2
        job.recovery_epoch = 73  # Lease-loss count is not an execution identity.
        context = _delivery_context(job, {})
        self.assertEqual(context["_agent_run_epoch"], "v2:2")
        self.assertEqual(context["_agent_execution_epoch"], 2)

    def test_completed_legacy_receipt_does_not_call_sender_even_after_recovery(self):
        sender = Mock()
        sender.repair_material_projection = None
        job = SimpleNamespace(checkpoint={}, delivery_receipt={"stage": "delivery", "status": "completed"},
            channel="qq_text", status="succeeded")
        engine = SimpleNamespace(agent_reply_senders={"qq_text": sender})
        result = asyncio.run(_send_agent_output(engine, job,
            delivery={"channel": "qq_text"}, text="不得重送", deliveries=[]))
        self.assertTrue(result.ok)
        sender.assert_not_called()

    def test_desktop_observer_and_text_keys_do_not_collide_and_file_identity_does_not_reset(self):
        self.create_job()
        service = SimpleNamespace(store=self.store)
        service.record = lambda *args: DesktopWorkbench.record(service, *args)
        service.observer = lambda *args, **kwargs: DesktopWorkbench.observer(service, *args, **kwargs)
        service.history_boundary = Mock()
        service.goal_checkpoint = Mock()
        scope = WorkbenchScope("master", "parent", "cecilia", "ref")
        agent_scope = SimpleNamespace(parent_profile_user_id="master", parent_session_id="parent",
            parent_character_pack_id="cecilia", conversation_ref="ref", agent_id="child")
        request = SimpleNamespace(execution_context={"client_mode": "desktop_pet"}, run_id=self.run_id,
            execution_epoch=1)
        old_sink = DesktopWorkbench.agent_observer(service, request, agent_scope)
        old_sink("model_start", {"request": "old"}, "")
        sender = build_workbench_reply_sender(service)
        delivery = {"context": {"profile": "master", "session": "parent", "character": "cecilia"}}
        def desktop_send(epoch, text, prior):
            job = self.store.get(self.run_id, owner=self.owner)
            return sender(delivery_context=_delivery_context(job, delivery), text="", status="running",
                prior_delivery=prior, deliveries=[{"handle": "gen_001", "delivery_mode": "file"}],
                stream_event={"type": "speech_segment", "text": text, "delivery_sequence": 0,
                              "execution_epoch": epoch})
        prior = desktop_send(1, "旧轮", {})
        self.attempts = 2
        self.assertIsNone(DesktopWorkbench.agent_observer(service, request, agent_scope))
        request.execution_epoch = 2
        new_sink = DesktopWorkbench.agent_observer(service, request, agent_scope)
        new_sink("model_start", {"request": "new"}, "")
        old_sink("model_end", {"request": "late-old"}, "")
        final = desktop_send(2, "新轮", prior)
        desktop_send(2, "新轮", final)
        rows = self.store.agent_view_events(**scope.view_coordinates("child"))["events"]
        self.assertEqual(len([row for row in rows if row["type"] == "model_start"]), 2)
        self.assertEqual(len([row for row in rows if row["type"] == "model_end"]), 0)
        self.assertEqual(len([row for row in rows if row["type"] == "speech_segment"]), 2)
        self.assertEqual(len([row for row in rows if row["type"] == "file_ready"]), 1)
        self.assertEqual(final["file_receipts"], prior["file_receipts"])
        with self.store._connect() as connection:
            keys = {row["event_key"] for row in connection.execute("SELECT event_key FROM agent_view_events")}
        self.assertIn("observation:0:0", keys)
        self.assertIn("observation:v2:2:0", keys)
        self.assertIn("epoch:0:stream:0", keys)
        self.assertIn("epoch:v2:2:stream:0", keys)


if __name__ == "__main__":
    unittest.main()
