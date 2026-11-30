"""Actual installed document plugin -> JS parallel calls -> file delivery intents.

No live QQ messages are sent. Channel effects must reach the outer result for the
normal channel pipeline to consume; creating a file alone is not delivery.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.host.security.deployment import QQChannelRuntimeConfig
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.results import completion_result
from companion_v01.tools.handlers.generated_media import SendFileToolHandler
from tests.test_document_writer_plugin import DocumentHarness
from tests.test_orchestration_host import _build_real_engine, _dispatch_model_call, _qq_group_client


class OrchestrationDocumentDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_installed_parallel_documents_then_explicit_send_in_one_program(self):
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            root = Path(temp_dir)
            harness = await DocumentHarness(root / "plugin").start()
            engine = None
            try:
                await harness.install()
                engine = _build_real_engine(str(root / "host"))
                engine.plugin_capability_source = harness.engine.plugin_capability_source
                engine._get_generated_file_service = lambda: harness.files
                engine.tool_handlers["send_file"] = SendFileToolHandler(generated_file_service=harness.files)
                result, envelope = await asyncio.to_thread(
                    _dispatch_model_call, engine,
                    {"type": "capability_invoke", "capability_id": "capability_exec", "arguments": {"code": r"""
                        const docs = await Promise.all([
                            tools.call('akane.document-writer.compose.v1', {
                                output_format: 'txt', output_title: '并行正文一',
                                content_markdown: '并行文档一的完整正文与结尾', send_to_user: false
                            }),
                            tools.call('akane.document-writer.compose.v1', {
                                output_format: 'docx', output_title: '并行正文二',
                                content_markdown: '# 第二份\n\n并行文档二的完整正文与结尾', send_to_user: false
                            })
                        ]);
                        const handles = [];
                        for (const result of docs) {
                            if (result.kind !== 'ok') return {failure: result};
                            const artifacts = result.artifacts;
                            if (!artifacts || artifacts.length !== 1) throw new Error('missing registered artifact');
                            handles.push(artifacts[0].handle);
                        }
                        const sent = await tools.call('send_file', {targets: handles});
                        return {handles, sendKind: sent.kind, sendStatus: sent.status};
                    """}},
                    profile_user_id="owner", session_id="session", now_ts=1712400000,
                    client_context=_qq_group_client(),
                    request_context={"qq_delivery_context": {"user_id": 10002}},
                )
                self.assertEqual(envelope.status, "ok", result.followup_context)
                # Preserve the ordinary eight-second outer task boundary. If
                # cold plugin startup outlasts it, inspect the real final Job.
                if result.capability_result is None or not result.capability_result.has_value:
                    job_id = result.state_updates.get("capability_execution", {}).get("job_id")
                    self.assertTrue(job_id, result.followup_context)
                    self.assertTrue(await asyncio.to_thread(engine.background_tasks.wait_idle, lane="host-jobs", timeout=60))
                    job = engine.host_tool_jobs.store.get(job_id, owner=HostJobOwner("owner", "session"))
                    self.assertEqual(job.status, "succeeded", job.last_error)
                    result = completion_result(job, identity=False)
                self.assertIsNotNone(result.capability_result, result.followup_context)
                body = result.capability_result.value
                self.assertTrue(body["ok"], body)
                self.assertNotIn("failure", body["value"], body)
                self.assertEqual(body["value"]["sendKind"], "ok", body)
                handles = body["value"]["handles"]
                self.assertEqual(len(set(handles)), 2)
                records = [harness.record(handle) for handle in handles]
                self.assertEqual(Path(records[0]["absolute_path"]).read_text(encoding="utf-8"),
                                 "并行文档一的完整正文与结尾")
                from docx import Document
                self.assertIn("并行文档二的完整正文与结尾", "\n".join(
                    paragraph.text for paragraph in Document(records[1]["absolute_path"]).paragraphs))
                deliveries = [event for event in result.stream_events if event.get("type") == "file_ready"]
                self.assertEqual(len(deliveries), 2, result.stream_events)
                self.assertTrue(all(event["send_to_user"] for event in deliveries))
                self.assertTrue(all(event["client_mode"] == "qq_text" for event in deliveries))
                self.assertTrue(all("delivery_action" not in event for event in deliveries))
                self.assertEqual({event["file"]["handle"] for event in deliveries}, set(handles))
                # Exercise the real QQ file routing/serialization, replacing
                # only network transport so no user receives test documents.
                gateway = NapCatQQGateway(channel_config=QQChannelRuntimeConfig(
                    enabled=True, profile_ref="test", bot_id="10001", onebot_http_url="http://127.0.0.1:9",
                    webhook_secret="", onebot_access_token="", require_webhook_auth=False, require_self_id=True,
                ))
                qq_context = gateway.build_message_context({"post_type": "message", "message_type": "private",
                    "self_id": 10001, "user_id": 10002, "message_id": "program-test", "raw_message": "test"})
                response = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"status": "ok", "retcode": 0})
                with patch("companion_v01.channels.qq.onebot.transport.requests.Session.request", return_value=response) as transport:
                    sent = gateway.send_generated_files(qq_context, result.stream_events)
                self.assertTrue(sent["ok"], sent)
                self.assertEqual(transport.call_count, 2)
                for call in transport.call_args_list:
                    self.assertTrue(call.args[1].endswith("/upload_private_file"), call)
                    self.assertIn(Path(call.kwargs["json"]["file"]), [Path(item["absolute_path"]) for item in records])
                # read_task_output must not replay already forwarded delivery intents.
                send_ref = next(item["task_ref"] for item in body["subcalls"] if item["tool_name"] == "send_file")
                read_result, read_envelope = await asyncio.to_thread(
                    _dispatch_model_call, engine,
                    {"type": "capability_invoke", "capability_id": "capability_exec", "arguments": {"code":
                        f"const read = await tools.call('read_task_output', {{task_ref: {json.dumps(send_ref)}}}); return {{kind: read.kind}};"}},
                    profile_user_id="owner", session_id="session", now_ts=1712400001,
                    client_context=_qq_group_client(),
                    request_context={"qq_delivery_context": {"user_id": 10002}},
                )
                self.assertEqual(read_envelope.status, "ok", read_result.followup_context)
                self.assertFalse([event for event in read_result.stream_events if event.get("send_to_user")])
                # Handle knowledge does not widen another session's delivery permissions.
                denied, _ = await asyncio.to_thread(
                    _dispatch_model_call, engine,
                    {"type": "capability_invoke", "capability_id": "capability_exec", "arguments": {"code":
                        f"const sent = await tools.call('send_file', {{targets: {json.dumps(handles)}}}); return {{kind: sent.kind}};"}},
                    profile_user_id="owner", session_id="other-session", now_ts=1712400002,
                    client_context=_qq_group_client(),
                    request_context={"qq_delivery_context": {"user_id": 10002}},
                )
                self.assertEqual(denied.capability_result.value["value"]["kind"], "error")
                self.assertFalse([event for event in denied.stream_events if event.get("send_to_user")])
                # Explicit background children still carry their channel effect
                # once. A later JS exception cannot silently undo an accepted
                # send_to_user intent, nor can a cached second wait repeat it.
                failed, _ = await asyncio.to_thread(
                    _dispatch_model_call, engine,
                    {"type": "capability_invoke", "capability_id": "capability_exec", "arguments": {"code": r"""
                        const child = await tools.start('akane.document-writer.compose.v1', {
                            output_format: 'txt', content_markdown: '后台产物交付', send_to_user: true
                        });
                        const first = await tools.wait(child);
                        const second = await tools.wait(child);
                        if (first.status !== 'succeeded' || second.status !== 'succeeded') return {first, second};
                        throw new Error('intent accepted before JS failure');
                    """}},
                    profile_user_id="owner", session_id="session", now_ts=1712400003,
                    client_context=_qq_group_client(),
                    request_context={"qq_delivery_context": {"user_id": 10002}},
                )
                self.assertTrue(failed.capability_result.is_error, failed.followup_context)
                self.assertIn("intent accepted before JS failure", failed.followup_context)
                effects = [event for event in failed.stream_events if event.get("type") == "generated_file_ready"]
                self.assertEqual(len(effects), 1, failed.stream_events)
                self.assertTrue(effects[0]["send_to_user"])
                self.assertTrue(Path(harness.record(effects[0]["generated_file"]["generated_handle"])["absolute_path"]).is_file())
            finally:
                if engine is not None:
                    await asyncio.to_thread(engine.close)
                await harness.close()


if __name__ == "__main__":
    unittest.main()
