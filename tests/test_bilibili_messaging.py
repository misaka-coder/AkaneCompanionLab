"""Private messages: wire contract, page boundaries, host admission and uncertain writes."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tests.test_bilibili_plugin import FakeClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/akane_bilibili/src"))
from akane_bilibili.account import Accounts, account_scope
from akane_bilibili.client import BilibiliError, SdkClient
from akane_bilibili.interactions import Interactions
from akane_bilibili.ledger import BilibiliStore
from akane_bilibili.library import Library
from akane_bilibili.messaging import Messaging, message_page
from akane_bilibili.plugin import _build_plugin
sys.path.pop(0)


def message(seq=1, *, sender=55, receiver=42, kind=1, content=None, status=0):
    return {"sender_uid": sender, "receiver_id": receiver, "receiver_type": 1,
            "msg_seqno": seq, "msg_key": 1000 + seq, "msg_type": kind,
            "msg_status": status, "timestamp": 100,
            "content": json.dumps(content if content is not None else {"content": f"私信{seq}"})}


class MessagingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = BilibiliStore(self.root)
        self.scope = json.dumps(["owner", "cecilia"])
        self.store.save_account(self.scope, "42", "小号", {"sessdata": "PRIVATE"})
        self.client = FakeClient()
        self.client.private_sessions = AsyncMock(return_value={"session_list": [], "has_more": 0})
        self.client.private_messages = AsyncMock(return_value={"messages": [], "has_more": 0})
        self.client.send_private_message = AsyncMock(return_value={"msg_key": "1001"})
        self.client.comment_image = AsyncMock(return_value=(b"image-data", "png"))
        self.accounts = Accounts(self.store, self.client)
        self.reader = Messaging(self.store, self.accounts, self.client)
        self.writes = Interactions(self.store, self.accounts, self.client,
                                   Library(self.store, self.accounts, self.client), clock=lambda: 100)

    async def test_sessions_use_oldest_timestamp_even_if_last_row_is_a_group(self):
        self.client.private_sessions.return_value = {"session_list": [
            {"session_type": 1, "talker_id": 55, "session_ts": 300, "unread_count": 2,
             "last_msg": {"content": "private-preview-not-requested"}},
            {"session_type": 2, "talker_id": 9, "session_ts": 200}], "has_more": 1}
        page = await self.reader.sessions(self.scope)
        self.assertEqual(page["source_metadata"]["next_before_ts"], 200)
        self.assertEqual(page["source_metadata"]["returned_sessions"], 1)
        self.assertIn('"uid": "55"', page["text"])
        self.assertIn('"unread_count": 2', page["text"])
        self.assertNotIn("private-preview-not-requested", page["text"])

    async def test_history_is_chronological_and_next_page_is_exclusive(self):
        self.client.private_messages.return_value = {"messages": [message(5), message(4)], "has_more": 1}
        page = await self.reader.messages(self.scope, "55")
        self.assertLess(page["text"].index("私信4"), page["text"].index("私信5"))
        self.assertEqual(page["source_metadata"]["next_before_seqno"], 4)
        self.client.private_messages.return_value = {"messages": [message(3)], "has_more": 0}
        old = await self.reader.messages(self.scope, "55", 4)
        self.assertTrue(old["source_metadata"]["remote_complete"])
        self.client.private_messages.assert_awaited_with("55", 4, {"sessdata": "PRIVATE"})
        self.client.private_messages.return_value = {"messages": [message(4)], "has_more": 0}
        with self.assertRaisesRegex(BilibiliError, "private_pagination_invalid"):
            await self.reader.messages(self.scope, "55", 4)

    async def test_saved_cursor_retains_long_text_and_does_not_fetch_again(self):
        text = "长文本" * 5000
        self.client.private_messages.return_value = {"messages": [message(content={"content": text})], "has_more": 0}
        page = await self.reader.messages(self.scope, "55")
        cursor = page["cursor"]
        self.assertTrue(cursor)
        self.store.save_account("other", "42", "小号", {})
        for scope, peer, before in (("other", "55", 0), (self.scope, "56", 0), (self.scope, "55", 10)):
            with self.assertRaisesRegex(BilibiliError, "read_cursor_unknown"):
                await self.reader.messages(scope, peer, before, cursor)
        fragments = [line.partition(": ")[2] for line in page["text"].splitlines()[1:]]
        while page["cursor"]:
            page = await self.reader.messages(self.scope, "55", cursor=page["cursor"])
            fragments.extend(line.partition(": ")[2] for line in page["text"].splitlines())
        self.assertEqual(json.loads("".join(fragments))["text"], text)
        self.client.private_messages.assert_awaited_once()

    async def test_recalled_text_and_image_are_not_exposed_or_importable(self):
        self.client.private_messages.return_value = {"messages": [
            message(content={"content": "withdrawn-secret"}, status=1),
            message(2, kind=2, content={"url": "https://i0.hdslb.com/secret.png"}, status=2)], "has_more": 0}
        page = await self.reader.messages(self.scope, "55")
        self.assertNotIn("secret", page["text"])
        self.assertIn('"kind": "withdrawn"', page["text"])
        with self.assertRaisesRegex(BilibiliError, "private_message_image_unavailable"):
            await self.reader.image(self.scope, "bcontent2")
        self.client.comment_image.assert_not_awaited()

    async def test_share_details_and_image_reference_are_preserved(self):
        self.client.private_messages.return_value = {"messages": [
            message(kind=7, content={"title": "分享", "desc": "完整说明", "jump_url": "https://b23.tv/example"}),
            message(2, kind=6, content={"url": "//i0.hdslb.com/test.png", "width": 1, "height": 2})], "has_more": 0}
        page = await self.reader.messages(self.scope, "55")
        self.assertIn("完整说明", page["text"])
        self.assertIn("https://b23.tv/example", page["text"])
        self.assertEqual(await self.reader.image(self.scope, "bcontent2"), (b"image-data", "png"))
        self.client.comment_image.assert_awaited_once_with("//i0.hdslb.com/test.png")
        self.store.save_account("other", "42", "小号", {})
        with self.assertRaisesRegex(BilibiliError, "content_source_unknown"):
            await self.reader.image("other", "bcontent2")

    async def test_response_shapes_and_no_progress_do_not_report_empty_success(self):
        bad = [{}, {"messages": "", "has_more": 0}, {"messages": {}, "has_more": 0},
               {"messages": [None], "has_more": 0}, {"messages": [], "has_more": 2},
               {"messages": [], "has_more": 1}]
        for raw in bad:
            self.client.private_messages.return_value = raw
            with self.subTest(raw=raw), self.assertRaises(BilibiliError):
                await self.reader.messages(self.scope, "55")
        self.client.private_messages.return_value = {"messages": None, "has_more": 0}
        self.assertTrue((await self.reader.messages(self.scope, "55"))["source_metadata"]["remote_complete"])
        self.client.private_sessions.return_value = {"session_list": [], "has_more": 1}
        with self.assertRaisesRegex(BilibiliError, "private_pagination_invalid"):
            await self.reader.sessions(self.scope)
        self.client.private_sessions.return_value = {"session_list": [
            {"session_type": 1, "talker_id": 55, "session_ts": 300}], "has_more": 1}
        with self.assertRaisesRegex(BilibiliError, "private_pagination_invalid"):
            await self.reader.sessions(self.scope, 300)

    async def test_peer_and_argument_mismatch_fail_before_disclosing_body(self):
        self.client.private_messages.return_value = {"messages": [message(sender=99)], "has_more": 0}
        with self.assertRaisesRegex(BilibiliError, "private_message_peer_mismatch"):
            await self.reader.messages(self.scope, "55")
        self.client.private_messages.reset_mock()
        for value in (-1, True, "1", 2**63):
            with self.assertRaisesRegex(BilibiliError, "before_seqno_invalid"):
                await self.reader.messages(self.scope, "55", value)
        self.client.private_messages.assert_not_awaited()
        with self.assertRaisesRegex(BilibiliError, "account_not_bound"):
            await self.reader.messages("not-bound", "55")

    async def test_unsigned_message_key_and_invalid_image_body(self):
        raw = message()
        raw["msg_key"] = 2**63 + 17
        rows, _, _ = message_page({"messages": [raw], "has_more": 0}, "42", "55")
        self.assertEqual(rows[0]["message_key"], str(2**63 + 17))
        with self.assertRaisesRegex(BilibiliError, "private_message_image_unavailable"):
            message_page({"messages": [message(kind=2, content={})], "has_more": 0}, "42", "55")

    async def test_same_intent_never_sends_again_after_acceptance_confirmation_or_restart(self):
        sent = await self.writes.private_message(self.scope, "55", "intent_0001", "你好")
        self.assertEqual(sent["status"], "accepted")
        self.assertEqual(sent["recipient_read"], "unverified")
        self.assertNotIn("你好", str(sent))
        again = await self.writes.private_message(self.scope, "55", "intent_0001", "你好")
        self.assertTrue(again["reused"])
        self.client.private_messages.return_value = {"messages": [message(sender=42, receiver=55)], "has_more": 0}
        receipt = await self.writes.status(self.scope, sent["operation_ref"], True)
        self.assertEqual(receipt["status"], "confirmed")
        self.assertTrue(receipt["authenticated_readback"])
        self.assertEqual(receipt["recipient_read"], "unverified")
        restarted = Interactions(BilibiliStore(self.root), self.accounts, self.client,
                                 Library(self.store, self.accounts, self.client))
        self.assertTrue((await restarted.private_message(self.scope, "55", "intent_0001", "你好"))["reused"])
        self.client.send_private_message.assert_awaited_once()
        for peer, text in (("55", "另一条"), ("56", "你好")):
            with self.assertRaisesRegex(BilibiliError, "operation_key_conflict"):
                await self.writes.private_message(self.scope, peer, "intent_0001", text)

    async def test_timeout_and_lost_receipt_remain_unknown_without_retry_or_text_guess(self):
        self.client.send_private_message.side_effect = BilibiliError("bilibili_timeout", retryable=True)
        receipt = await self.writes.private_message(self.scope, "55", "intent_0001", "你好")
        self.assertEqual(receipt["status"], "unknown")
        refreshed = await self.writes.status(self.scope, receipt["operation_ref"], True)
        self.assertEqual(refreshed["readback"], "message_key_missing")
        self.client.private_messages.assert_not_awaited()
        self.assertTrue((await self.writes.private_message(self.scope, "55", "intent_0001", "你好"))["reused"])
        self.client.send_private_message.assert_awaited_once()
        self.client.send_private_message.side_effect = None
        for index, raw in enumerate(({}, {"msg_key": 0}, {"msg_key": 2**64}), start=2):
            self.client.send_private_message.return_value = raw
            lost = await self.writes.private_message(self.scope, "55", f"intent_000{index}", "下一条")
            self.assertEqual(lost["status"], "unknown")
            self.assertEqual(lost["reason"], "private_message_receipt_missing")

    async def test_definite_rejection_is_failed_and_retains_its_key(self):
        self.client.send_private_message.side_effect = BilibiliError("platform_rejected", details={"platform_code": -403})
        receipt = await self.writes.private_message(self.scope, "55", "intent_0001", "你好")
        self.assertEqual(receipt["status"], "failed")
        self.assertTrue((await self.writes.private_message(self.scope, "55", "intent_0001", "你好"))["reused"])
        self.client.send_private_message.assert_awaited_once()

    async def test_cancelled_submission_is_durable_and_still_not_retried(self):
        started = asyncio.Event()
        async def stalled(*args):
            started.set()
            await asyncio.Event().wait()
        self.client.send_private_message.side_effect = stalled
        task = asyncio.create_task(self.writes.private_message(self.scope, "55", "intent_0001", "你好"))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        result = await self.writes.private_message(self.scope, "55", "intent_0001", "你好")
        self.assertEqual(result["status"], "unknown")
        self.client.send_private_message.assert_awaited_once()

    async def test_no_local_daily_message_count_and_exactly_one_content_kind(self):
        for i in range(5):
            receipt = await self.writes.private_message(self.scope, "55", f"intent_000{i}", f"消息{i}")
            self.assertEqual(receipt["status"], "accepted")
        self.client.send_private_message.reset_mock()
        for text, image in (("", None), ("text", b"bytes")):
            with self.assertRaisesRegex(BilibiliError, "private_message_content_invalid"):
                await self.writes.private_message(self.scope, "55", "intent_9999", text, image)
        self.client.send_private_message.assert_not_awaited()

    async def test_readback_not_found_or_failed_never_downgrades_or_claims_delivery(self):
        receipt = await self.writes.private_message(self.scope, "55", "intent_0001", "你好")
        ref = receipt["operation_ref"]
        self.assertEqual((await self.writes.status(self.scope, ref, True))["status"], "accepted")
        self.client.private_messages.side_effect = BilibiliError("bilibili_timeout")
        self.assertEqual((await self.writes.status(self.scope, ref, True))["readback_reason"], "bilibili_timeout")
        self.client.private_messages.side_effect = None
        self.client.private_messages.return_value = {"messages": [message(sender=42, receiver=55)], "has_more": 0}
        self.assertEqual((await self.writes.status(self.scope, ref, True))["status"], "confirmed")
        self.client.private_messages.reset_mock()
        self.assertEqual((await self.writes.status(self.scope, ref, True))["status"], "confirmed")
        self.client.private_messages.assert_not_awaited()

    async def test_real_sdk_adapter_routes_read_send_and_current_session_image_handle(self):
        from PIL import Image
        from akane_plugin import PluginInvocationContext
        image_file = self.root / "input.png"
        Image.new("RGB", (1, 1)).save(image_file)
        data = image_file.read_bytes()
        resources = SimpleNamespace(open=AsyncMock(return_value=SimpleNamespace(
            ok=True, path=image_file, file_size=len(data))))
        class Registrar:
            def get_storage_dir(inner): return self.root
            def get_task_port(inner): return None
            def get_resource_port(inner): return resources
            def add_capability_adapter(inner, adapter): inner.adapter = adapter
        registrar = Registrar()
        _build_plugin(client_factory=lambda: self.client).register(registrar)
        self.addAsyncCleanup(registrar.adapter.aclose)
        invocation = PluginInvocationContext(profile_user_id="owner", session_id="private",
            authorization_profile_user_id="owner", character_pack_id="cecilia")
        async def call(name, args):
            return await registrar.adapter.invoke("akane.bilibili." + name, args, invocation)
        listing = await call("bilibili_private_sessions", {})
        self.assertFalse(listing.is_error, listing)
        sent = await call("bilibili_private_send", {"uid": "55", "request_key": "intent_0001", "image_handle": "image_1"})
        self.assertFalse(sent.is_error, sent)
        self.client.send_private_message.assert_awaited_once_with("55", "", data, {"sessdata": "PRIVATE"})
        resources.open.assert_awaited_once()
        self.client.private_messages.return_value = {"messages": [message(kind=2, content={"url": "//i0.hdslb.com/t.png"})], "has_more": 0}
        self.assertFalse((await call("bilibili_private_messages", {"uid": "55"})).is_error)
        imported = await call("bilibili_private_image", {"message_ref": "bcontent1"})
        self.assertFalse(imported.is_error, imported)
        # SDK keeps the draft on the result; the host decides material registration/delivery.
        self.assertFalse(imported.content.artifacts[0].send_to_user)

    async def test_real_host_owner_gate_applies_to_private_tools_in_group_context(self):
        from companion_v01.instances.profiles import PluginSelection
        from companion_v01.plugins.host.runtime import PluginHost
        from companion_v01.plugins.contributions.policy import TrustedStatefulPluginContributionPolicy
        from companion_v01.plugins.host_services.storage import InstancePluginStorageService
        from companion_v01.tools.contracts import ToolExecutionContext
        from companion_v01.tools.handlers.plugins import PluginCapabilityToolBridge
        from tests.support.plugin_host import FakeDistribution, FakeEntryPoint
        storage = InstancePluginStorageService(self.root / "host", "test")
        host = PluginHost((PluginSelection("akane.bilibili", True),),
            contribution_policy=TrustedStatefulPluginContributionPolicy(),
            entry_points_provider=lambda: (FakeEntryPoint("akane.bilibili", lambda: _build_plugin(client_factory=lambda: self.client),
                distribution=FakeDistribution(version="0.4.0")),))
        host.bind_plugin_storage_service(storage)
        host.bind_resource_provider(SimpleNamespace(open=lambda *a, **k: None))
        try:
            self.assertEqual((await host.start())["status"], "active")
            BilibiliStore(storage.get_plugin_data_dir("akane.bilibili")).save_account(
                json.dumps(["master", "cecilia"]), "42", "小号", {"sessdata": "PRIVATE"})
            handlers = PluginCapabilityToolBridge(host, config_base_dir=self.root).build_tool_handlers()
            for tool, args in (("bilibili_private_sessions", {}), ("bilibili_private_messages", {"uid": "55"}),
                               ("bilibili_private_send", {"uid": "55", "request_key": "intent_host", "text": "你好"})):
                handler = handlers["akane.bilibili." + tool]
                for actor, allowed in (("qq_123", False), ("master", True)):
                    context = ToolExecutionContext("qq_group_shared_87", "group", 1, {}, client_mode="qq_text",
                        character_pack_id="cecilia", request_context={"actor_profile_user_id": actor})
                    result = await asyncio.to_thread(handler.execute,
                        call={"type": handler.tool_type, "arguments": args}, context=context)
                    self.assertEqual(not result.capability_result.is_error, allowed, result)
            self.client.send_private_message.assert_awaited_once()
            with self.assertRaises(BilibiliError):
                account_scope(SimpleNamespace(authorization_profile_user_id="master", character_pack_id="cecilia", global_scope=True))
        finally:
            await host.stop()


@unittest.skipUnless(importlib.util.find_spec("bilibili_api"), "pinned platform SDK required")
class MessagingWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_api_read_and_send_wire_contract_has_no_mark_read_or_retry(self):
        from bilibili_api.utils.network import BiliAPIResponse
        client = SdkClient()
        credentials = {"sessdata": "PRIVATE", "bili_jct": "CSRF", "dedeuserid": "42", "buvid3": "test", "buvid4": "test"}
        async def respond(**kw):
            path = kw["url"].rsplit("/", 1)[-1]
            if path == "get_sessions":
                self.assertEqual(kw["params"]["end_ts"], 300)
                data = {"session_list": [], "has_more": 0}
            elif path == "fetch_session_msgs":
                self.assertEqual(kw["params"]["end_seqno"], 19)
                self.assertEqual(kw["params"]["begin_seqno"], 0)
                self.assertEqual(kw["params"]["talker_id"], 55)
                data = {"messages": [], "has_more": 0}
            else:
                self.assertEqual(path, "send_msg")
                self.assertEqual(kw["method"], "POST")
                self.assertEqual(kw["data"]["msg[sender_uid]"], 42)
                self.assertEqual(kw["data"]["msg[receiver_id]"], 55)
                self.assertEqual(kw["data"]["msg[receiver_type]"], 1)
                self.assertEqual(kw["data"]["msg[msg_type]"], 1)
                self.assertEqual(json.loads(kw["data"]["msg[content]"]), {"content": "你好"})
                self.assertEqual(kw["data"]["csrf"], "CSRF")
                data = {"msg_key": "1001"}
            self.assertEqual(kw["cookies"]["SESSDATA"], "PRIVATE")
            return BiliAPIResponse(200, {"content-type": "application/json"}, {},
                                  json.dumps({"code": 0, "data": data}).encode(), kw["url"])
        transport = SimpleNamespace(request=AsyncMock(side_effect=respond))
        with patch("bilibili_api.utils.network.get_client", return_value=transport), \
             patch("bilibili_api.utils.network.get_wbi_mixin_key", AsyncMock(return_value="a" * 32)):
            await client.private_sessions(300, credentials)
            await client.private_messages("55", 19, credentials)
            self.assertEqual((await client.send_private_message("55", "你好", None, credentials))["msg_key"], "1001")
        self.assertEqual(transport.request.await_count, 3)

    async def test_image_send_uses_pinned_sdk_upload_and_private_image_uses_existing_cdn_guard(self):
        from bilibili_api import session
        from bilibili_api.utils.network import BiliAPIResponse
        from bilibili_api.utils.picture import Picture
        from PIL import Image
        buffer = BytesIO()
        Image.new("RGB", (1, 2)).save(buffer, format="PNG")
        client = SdkClient()
        with patch.object(session, "send_msg", AsyncMock(return_value={"msg_key": 1})) as send:
            await client.send_private_message("55", "", buffer.getvalue(), {"sessdata": "PRIVATE", "bili_jct": "CSRF"})
            args = send.call_args.args
            self.assertEqual(args[1:3], (55, session.EventType.PICTURE))
            self.assertEqual((args[3].width, args[3].height), (1, 2))
            self.assertEqual(args[3].url, "bytes://")
        with patch("httpx.AsyncClient") as http:
            with self.assertRaisesRegex(BilibiliError, "comment_image_source_invalid"):
                await client.comment_image("https://example.invalid/private.jpg")
            http.assert_not_called()

        async def upload(picture, credential):
            picture.url = "https://message.biliimg.com/bfs/im_new/test.png"
            return picture
        async def respond(**kw):
            self.assertEqual(kw["data"]["msg[msg_type]"], 2)
            content = json.loads(kw["data"]["msg[content]"])
            self.assertEqual(content["url"], "https://message.biliimg.com/bfs/im_new/test.png")
            self.assertEqual((content["width"], content["height"]), (1, 2))
            return BiliAPIResponse(200, {"content-type": "application/json"}, {},
                b'{"code":0,"data":{"msg_key":"1002"}}', kw["url"])
        with patch.object(Picture, "upload", upload), \
             patch("bilibili_api.utils.network.get_client", return_value=SimpleNamespace(request=AsyncMock(side_effect=respond))), \
             patch("bilibili_api.utils.network.get_wbi_mixin_key", AsyncMock(return_value="a" * 32)):
            await client.send_private_message("55", "", buffer.getvalue(), {"sessdata": "PRIVATE", "bili_jct": "CSRF",
                "dedeuserid": "42", "buvid3": "test", "buvid4": "test"})

    async def test_private_image_cdn_uses_anonymous_bounded_download(self):
        import httpx
        from PIL import Image
        buffer = BytesIO()
        Image.new("RGB", (2, 2)).save(buffer, format="PNG")
        def respond(request):
            self.assertEqual(request.url.host, "message.biliimg.com")
            self.assertNotIn("cookie", request.headers)
            return httpx.Response(200, content=buffer.getvalue())
        factory = httpx.AsyncClient
        with patch("httpx.AsyncClient", side_effect=lambda **kw: factory(transport=httpx.MockTransport(respond), **kw)):
            self.assertEqual(await SdkClient().comment_image("//message.biliimg.com/bfs/im_new/test.png"),
                             (buffer.getvalue(), "png"))
