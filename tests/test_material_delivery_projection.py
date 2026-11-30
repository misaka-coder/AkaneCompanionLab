"""Real QQ sender/coordinator + temporary material/Jobs stores; no external sends."""
import asyncio
import copy
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.delivery.agent_replies import build_qq_agent_reply_sender
from companion_v01.channels.qq.delivery.material_projection import project_qq_file_receipts
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.handlers.generated_media import SendFileToolHandler
from tests import test_workspace_artifact_handoff as fixtures
from tests.test_agent_messages import _Engine, _HoldingBackgroundTasks


class MaterialDeliveryProjectionTests(unittest.TestCase):
    def setUp(self):
        fixtures.WorkspaceArtifactHandoffTests.setUp(self)
        self.materials = self.h.generated_service
        self.qq = QQMessageContext(should_respond=True, reason="test", user_id=10001, target_id=10001,
                                  profile_user_id="alice", session_id="s1")
        self.engine = SimpleNamespace(_get_generated_file_service=lambda: self.materials)
        self.gateway = NapCatQQGateway()
        self.sender = build_qq_agent_reply_sender(engine=self.engine, qq_gateway=self.gateway)
        for method in ("send_file", "send_voice", "send_reply", "send_image"):
            mock = self.enterContext(patch.object(self.gateway, method, return_value={"ok": True, "status": "sent", "message_id": "ack"}))
            setattr(self, method, mock)
        # A broken fixture must not reach a configured production transport.
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("external HTTP forbidden")))

    def prepare(self, name="report.md"):
        (self.project / name).write_bytes(b"fixture-content")
        handler = SendFileToolHandler(generated_file_service=self.materials, project_workspace_service=self.service)
        result = handler.execute(call=handler.normalize_call({"type": "send_file", "path": name}), context=self.context)
        return next(dict(event["file"]) for event in result.stream_events if event["type"] == "file_ready")

    def send(self, item, prior=None):
        return self.sender(delivery_context=self.qq.to_delivery_context(), text="", deliveries=[item], prior_delivery=prior)

    def receipt(self, result, item):
        return result["file_receipts"][item["handle"]]["results"][0]

    def inspect(self, item):
        result = self.materials.inspect_generated_file(profile_user_id="alice", session_id="s1", target=item["handle"], section="summary")
        self.assertTrue(result["ok"], result)
        return result

    def assert_display(self, item, status, leaves=None):
        result = self.inspect(item)
        self.assertEqual(result["generated"]["delivery_status"], status)
        self.assertIn("发送：" + status, result["inspection"]["content"])
        prompt = self.materials.build_prompt_context(profile_user_id="alice", session_id="s1", limit=20)
        self.assertIn("发送：" + status, prompt)
        self.assertNotIn("_delivery_projection", json.dumps(result, ensure_ascii=False))
        self.assertNotIn('"token"', json.dumps(result))
        if leaves is not None:
            self.assertEqual(result["generated"]["delivery_projection"]["leaves"], leaves)
        return result

    def test_sent_failed_unknown_and_queued_are_not_flattened(self):
        for state in ("sent", "failed", "unknown", "queued"):
            with self.subTest(state=state):
                item = self.prepare(state + ".md")
                self.send_file.return_value = {"ok": state == "sent", "status": state, "reason": "fixture"}
                result = self.send(item)
                self.assert_display(item, state, {"file": state})
                calls = self.send_file.call_count
                if state != "failed":
                    self.send(item, result)
                    self.assertEqual(self.send_file.call_count, calls)
                    self.assert_display(item, state)

    def test_both_partial_keeps_voice_and_unknown_file_without_repeating_either(self):
        item = {**self.prepare("voice.wav"), "delivery_mode": "both"}
        self.send_file.return_value = {"ok": False, "status": "unknown", "reason": "timeout"}
        result = self.send(item)
        self.assertEqual(result["status"], "partial")
        self.assert_display(item, "partial", {"file": "unknown", "voice": "sent"})
        self.send(item, result)
        self.assertEqual((self.send_file.call_count, self.send_voice.call_count), (1, 1))

    def test_failed_leaf_retry_uses_new_observation_without_repeating_success(self):
        item = {**self.prepare("retry.wav"), "delivery_mode": "both"}
        self.send_file.side_effect = [{"ok": False, "status": "failed"}, {"ok": True, "status": "sent"}]
        first = self.send(item)
        second = self.send(item, first)
        self.assertNotEqual(self.receipt(first, item)["material_projection"], self.receipt(second, item)["material_projection"])
        self.assert_display(item, "sent", {"file": "sent", "voice": "sent"})
        self.assertEqual((self.send_file.call_count, self.send_voice.call_count), (2, 1))

    def test_multi_file_batch_has_individual_material_results(self):
        items = [self.prepare(f"batch-{n}.md") for n in range(3)]
        self.send_file.side_effect = [{"ok": True}, {"ok": False, "status": "failed"}, {"ok": False, "status": "unknown"}]
        result = self.sender(delivery_context=self.qq.to_delivery_context(), text="", deliveries=items)
        self.assertEqual(result["status"], "partial")
        for item, state in zip(items, ("sent", "failed", "unknown")):
            self.assert_display(item, state)
        self.assertEqual(self.send_file.call_count, 3)

    def test_preparing_again_does_not_reset_last_observation(self):
        item = self.prepare()
        result = self.send(item)
        before = self.inspect(item)["generated"]
        for _ in range(2):
            self.materials.send_file(profile_user_id="alice", session_id="s1", target=item["handle"])
        self.assertEqual(self.inspect(item)["generated"]["delivery_projection"], before["delivery_projection"])
        self.send(item, result)
        self.assert_display(item, "sent")
        self.assertEqual(self.send_file.call_count, 1)

    def test_old_failed_or_unknown_callback_cannot_replace_new_sent(self):
        for old_status in ("failed", "unknown"):
            with self.subTest(old_status=old_status):
                item = self.prepare(old_status + "-late.md")
                self.send_file.return_value = {"ok": False, "status": old_status}
                first = self.send(item)
                self.send_file.return_value = {"ok": True}
                self.send(item)  # A new explicit intent, not an automatic retry.
                project_qq_file_receipts(engine=self.engine, context=self.qq, results=[self.receipt(first, item)])
                self.assert_display(item, "sent", {"file": "sent"})
        self.assertEqual(self.send_file.call_count, 4)

    def test_new_unknown_does_not_borrow_historical_success(self):
        item = self.prepare()
        first = self.send(item)
        self.send_file.return_value = {"ok": False, "status": "unknown"}
        second = self.send(item)
        project_qq_file_receipts(engine=self.engine, context=self.qq, results=[self.receipt(first, item)])
        self.send(item, second)
        result = self.assert_display(item, "unknown", {"file": "unknown"})
        self.assertTrue(result["generated"]["delivery_projection"]["has_observed_success"])
        self.assertIn("不代表本次全部成功", result["inspection"]["content"])
        self.assertEqual(self.send_file.call_count, 2)

    def test_same_token_old_unknown_or_failed_does_not_erase_sent_leaf(self):
        item = self.prepare()
        result = self.send(item)
        original = self.receipt(result, item)
        for state in ("unknown", "failed"):
            late = {**original, "ok": False, "status": state}
            project_qq_file_receipts(engine=self.engine, context=self.qq, results=[late])
        self.assert_display(item, "sent", {"file": "sent"})
        self.assertEqual(self.send_file.call_count, 1)

    def test_bare_legacy_sent_or_partial_is_not_observed_success(self):
        for legacy_status in ("sent", "partial"):
            with self.subTest(legacy_status=legacy_status):
                item = self.prepare("legacy-" + legacy_status + ".md")
                self.h.store.update_generated_file(profile_user_id="alice", session_id="s1",
                    generated_id=item["source_id"], delivery_status=legacy_status)
                self.assertEqual(self.inspect(item)["generated"]["delivery_projection"], {})
                self.send_file.return_value = {"ok": False, "status": "unknown"}
                self.send(item)
                current = self.assert_display(item, "unknown", {"file": "unknown"})
                self.assertFalse(current["generated"]["delivery_projection"]["has_observed_success"])
                self.assertNotIn("历史存在成功交付叶子", current["inspection"]["content"])
                self.send_file.return_value = {"ok": True, "status": "sent"}
                self.send(item)
                current = self.assert_display(item, "sent", {"file": "sent"})
                self.assertTrue(current["generated"]["delivery_projection"]["has_observed_success"])
        self.assertEqual(self.send_file.call_count, 4)

    def test_unscoped_status_writes_cannot_upgrade_false_success_history(self):
        for legacy_status in ("sent", "partial"):
            with self.subTest(legacy_status=legacy_status):
                item = self.prepare("retired-" + legacy_status + ".md")
                self.send_file.return_value = {"ok": False, "status": "unknown"}
                self.send(item)
                for status in (legacy_status, "stored_for_display"):
                    self.materials.mark_delivery_status(profile_user_id="alice", session_id="s1",
                        generated_id=item["source_id"], delivery_status=status)
                self.assertEqual(self.inspect(item)["generated"]["delivery_projection"], {})
                self.send(item)
                current = self.assert_display(item, "unknown", {"file": "unknown"})
                self.assertFalse(current["generated"]["delivery_projection"]["has_observed_success"])
        self.assertEqual(self.send_file.call_count, 4)

    def test_content_replacement_preserves_private_projection_and_rejects_injection(self):
        item = self.prepare()
        result = self.send(item)
        token = self.receipt(result, item)["material_projection"]["token"]
        updated = self.h.store.update_generated_file(profile_user_id="alice", session_id="s1", generated_id=item["source_id"],
            content_card={"arbitrary_user_key": {"text": "unchanged"}, "_delivery_projection": {"token": "injected"}})
        self.assertEqual(updated["content_card"], {"arbitrary_user_key": {"text": "unchanged"}})
        self.assertNotIn(token, json.dumps(updated))
        self.assert_display(item, "sent")
        forged = self.h.store.add_generated_file(profile_user_id="alice", session_id="s1", output_title="forged",
            output_format="md", storage_relpath="forged.md", content_card={"text": "keep", "_delivery_projection": {"token": "injected"}})
        self.assertEqual(forged["content_card"], {"text": "keep"})
        self.assertEqual(forged["delivery_projection"], {})

    def test_other_channel_status_retires_qq_scope_without_erasing_success_history(self):
        item = self.prepare()
        sent = self.send(item)
        self.send_file.return_value = {"ok": False, "status": "unknown"}
        unknown = self.send(item)
        self.materials.mark_delivery_status(profile_user_id="alice", session_id="s1", generated_id=item["source_id"],
                                            delivery_status="stored_for_display")
        for result in (unknown, sent):
            project_qq_file_receipts(engine=self.engine, context=self.qq, results=[self.receipt(result, item)])
        generated = self.inspect(item)["generated"]
        self.assertEqual(generated["delivery_status"], "stored_for_display")
        self.assertEqual(generated["delivery_projection"], {})
        self.assertNotIn("QQ 文件交付观察", self.inspect(item)["inspection"]["content"])
        self.materials.send_file(profile_user_id="alice", session_id="s1", target=item["handle"])
        self.send(item)
        result = self.assert_display(item, "unknown")
        self.assertTrue(result["generated"]["delivery_projection"]["has_observed_success"])
        self.assertEqual(self.send_file.call_count, 3)

    def test_concurrent_content_update_and_late_callback_preserve_new_observation(self):
        item = self.prepare()
        self.send_file.return_value = {"ok": False, "status": "unknown"}
        old = self.send(item)
        self.send_file.return_value = {"ok": True}
        self.send(item)
        for index in range(4):
            barrier = threading.Barrier(2)
            def content():
                barrier.wait(timeout=5)
                return self.h.store.update_generated_file(profile_user_id="alice", session_id="s1",
                    generated_id=item["source_id"], content_card={"revision": index})
            def callback():
                barrier.wait(timeout=5)
                return project_qq_file_receipts(engine=self.engine, context=self.qq, results=[self.receipt(old, item)])
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(content), pool.submit(callback)]
                for future in futures:
                    future.result(timeout=15)
            self.assertEqual(self.inspect(item)["generated"]["content_card"], {"revision": index})
            self.assert_display(item, "sent")
        self.assertEqual(self.send_file.call_count, 2)

    def test_projection_failure_keeps_ack_and_receipt_reentry_repairs_without_send(self):
        item = self.prepare()
        with patch.object(self.materials, "project_delivery_receipt", side_effect=OSError("private path must not leak")):
            first = self.send(item)
        self.assertTrue(first["ok"], first)
        self.assertTrue(first["file_receipts"][item["handle"]]["material_projection_errors"])
        self.assert_display(item, "unknown")
        second = self.send(item, first)
        self.assertTrue(second["ok"])
        self.assert_display(item, "sent")
        self.assertEqual(self.send_file.call_count, 1)
        self.assertNotIn("private path", json.dumps(first))

    def test_begin_failure_does_not_borrow_old_token_or_retry_unknown(self):
        item = self.prepare()
        old = self.send(item)
        self.send_file.return_value = {"ok": False, "status": "unknown"}
        with patch.object(self.materials, "begin_delivery_projection", side_effect=OSError("private detail")):
            result = self.send(item)
        marker = self.receipt(result, item)["material_projection"]
        self.assertNotIn("token", marker)
        self.assertIn("error", marker)
        self.assertNotEqual(marker, self.receipt(old, item)["material_projection"])
        self.send(item, result)
        self.assertEqual(self.send_file.call_count, 2)
        self.assertEqual(self.receipt(result, item)["status"], "unknown")

    def test_normal_streamed_registration_without_send_file_still_gets_projection(self):
        item = self.prepare()
        generated = self.materials.resolve_generated_artifact(profile_user_id="alice", session_id="s1", target=item["handle"])
        def stream(payload):
            yield {"type": "final_ui", "payload": {"speech": "完成", "tool_events": [
                {"type": "generated_file_ready", "send_to_user": True, "generated_file": generated}]}}
        self.engine.process_turn_stream = stream
        self.send_file.return_value = {"ok": False, "status": "unknown"}
        result = _process_qq_turn_streaming(engine=self.engine, qq_gateway=self.gateway, context=self.qq,
            turn_payload={"message": "test"}, config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=False))
        self.assertEqual(result["file_send_result"]["status"], "unknown")
        self.assert_display(item, "unknown")
        self.assertEqual(self.send_file.call_count, 1)

    def test_empty_batch_and_legacy_unknown_do_not_issue_an_observation(self):
        item = {**self.prepare("legacy.wav"), "delivery_mode": "both"}
        with patch.object(self.materials, "begin_delivery_projection", wraps=self.materials.begin_delivery_projection) as begin:
            result = self.sender(delivery_context=self.qq.to_delivery_context(), text="", deliveries=[])
            self.assertTrue(result["ok"])
            legacy = {"file_receipts": {item["handle"]: {"ok": False, "results": [{"ok": False, "status": "unknown"}]}}}
            result = self.send(item, legacy)
            self.assertEqual(result["status"], "unknown")
            begin.assert_not_called()
        self.send_file.assert_not_called()
        self.send_voice.assert_not_called()
        self.assertEqual(self.inspect(item)["generated"]["delivery_projection"], {})

    def test_unknown_file_job_reopen_preserves_receipt_without_resend(self):
        item = self.prepare()
        path = self.project / "unknown-jobs.db"
        store = HostJobStore(path)
        engine = _Engine(store)
        engine._get_generated_file_service = lambda: self.materials
        runtime = build_subagent_runtime(engine=engine, store=store, background_tasks=_HoldingBackgroundTasks(),
            completion_publisher=None, completion_work=None, conversation_ref_issuer=lambda _: "parent-ref")
        engine.agent_reply_senders.register("qq", build_qq_agent_reply_sender(engine=engine, qq_gateway=self.gateway))
        owner = HostJobOwner("alice", "s1")
        started = runtime.submit(owner=owner, task="unknown fixture", working_directory=str(self.project),
            conversation_ref="parent-ref", channel="qq_text",
            reply_delivery={"channel": "qq", "context": self.qq.to_delivery_context()})
        claim = store.claim(started["job_id"], worker_id="test")
        store.succeed(started["job_id"], claim_token=claim["claim_token"], result={"reply_text": "", "deliveries": [item]})
        self.send_file.return_value = {"ok": False, "status": "unknown", "reason": "timeout"}
        result = asyncio.run(_dispatch_host_job_completion(engine, None, store.get(started["job_id"], owner=owner)))
        self.assertFalse(result.ok)
        original = copy.deepcopy(store.get(started["job_id"], owner=owner).delivery_receipt)
        reopened = HostJobStore(path)
        engine.job_store = reopened
        runtime.store = reopened
        for _ in range(2):
            result = asyncio.run(_dispatch_host_job_completion(engine, None, reopened.get(started["job_id"], owner=owner)))
            self.assertFalse(result.ok)
        self.assertEqual(reopened.get(started["job_id"], owner=owner).delivery_receipt, original)
        self.assert_display(item, "unknown")
        self.assertEqual(self.send_file.call_count, 1)

    def test_completed_job_reopen_repairs_projection_only_and_preserves_receipt(self):
        item = self.prepare()
        path = self.project / "jobs.db"
        store = HostJobStore(path)
        engine = _Engine(store)
        engine._get_generated_file_service = lambda: self.materials
        runtime = build_subagent_runtime(engine=engine, store=store, background_tasks=_HoldingBackgroundTasks(),
            completion_publisher=None, completion_work=None, conversation_ref_issuer=lambda _: "parent-ref")
        engine.agent_reply_senders.register("qq", build_qq_agent_reply_sender(engine=engine, qq_gateway=self.gateway))
        owner = HostJobOwner("alice", "s1")
        started = runtime.submit(owner=owner, task="file fixture", working_directory=str(self.project),
            conversation_ref="parent-ref", channel="qq_text",
            reply_delivery={"channel": "qq", "context": self.qq.to_delivery_context()})
        self.assertTrue(started["ok"], started)
        claim = store.claim(started["job_id"], worker_id="test")
        done = store.succeed(started["job_id"], claim_token=claim["claim_token"], result={"reply_text": "", "deliveries": [item]})
        self.assertTrue(done["ok"], done)
        with patch.object(self.materials, "project_delivery_receipt", side_effect=OSError("fixture")):
            result = asyncio.run(_dispatch_host_job_completion(engine, None, store.get(started["job_id"], owner=owner)))
        self.assertTrue(result.ok, result)
        self.assert_display(item, "unknown")
        saved = copy.deepcopy(store.get(started["job_id"], owner=owner).delivery_receipt)
        self.assertEqual(saved["delivery_status"], "sent")
        reopened = HostJobStore(path)
        engine.job_store = reopened
        runtime.store = reopened
        for _ in range(2):
            result = asyncio.run(_dispatch_host_job_completion(engine, None, reopened.get(started["job_id"], owner=owner)))
            self.assertTrue(result.ok)
        self.assert_display(item, "sent")
        self.assertEqual(reopened.get(started["job_id"], owner=owner).delivery_receipt, saved)
        self.assertEqual(self.send_file.call_count, 1)


if __name__ == "__main__":
    unittest.main()
