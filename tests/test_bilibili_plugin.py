"""Bilibili plugin behavior without platform traffic or account credentials."""

from __future__ import annotations

import asyncio
import json
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from akane_plugin import PluginInvocationContext

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/akane_bilibili/src"))
from akane_bilibili import create_plugin
from akane_bilibili.plugin import _build_plugin
from akane_bilibili.account import Accounts, account_scope
from akane_bilibili.client import BilibiliError, LoginTicket, SdkClient
from akane_bilibili.ledger import BilibiliStore
from akane_bilibili.notifications import Notifications
from akane_bilibili.reading import Reading
from akane_bilibili.login_cli import login
sys.path.pop(0)

BV = "BV1xx411c7mD"


class FakeClient:
    def __init__(self):
        self.me = AsyncMock(return_value={"mid": 42, "name": "小号"})
        self.start_login = AsyncMock(return_value=LoginTicket("private-qr-object", b"test-image"))
        self.poll_login = AsyncMock(return_value=("done", {"sessdata": "PRIVATE-COOKIE", "bili_jct": "PRIVATE-CSRF"}))
        self.video_info = AsyncMock(return_value={"aid": 123, "bvid": BV, "title": "街角",
            "desc": "公开简介", "owner": {"mid": 55, "name": "作者"}, "duration": 12,
            "pubdate": 1, "pages": [{"cid": 44}]})
        self.subtitles = AsyncMock(return_value={"subtitles": [{"lan": "zh-CN", "lan_doc": "中文",
                                                                     "subtitle_url": "https://aisubtitle.hdslb.com/test"}]})
        self.subtitle_body = AsyncMock(return_value={"body": [{"from": i, "to": i + 1, "content": f"樱花{i}" * 20}
                                                              for i in range(180)]})
        self.comments = AsyncMock(return_value={"replies": None, "page": {"count": 0}})
        self.notifications = AsyncMock(return_value={"items": [], "cursor": {"is_end": True}})
        self.discover = AsyncMock(return_value={"result": [{"bvid": BV, "title": '<em class="keyword">樱花</em>',
                                                            "author": "作者", "mid": 55, "duration": "0:12"}], "numPages": 2})


class PluginBehaviorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.store = BilibiliStore(self.directory)
        self.client = FakeClient()
        self.now = 100
        self.accounts = Accounts(self.store, self.client, clock=lambda: self.now)
        self.scope = '["owner", "cecilia"]'

    def bind(self):
        self.store.save_account(self.scope, "42", "小号", {"sessdata": "PRIVATE-COOKIE"})

    async def test_scan_checks_authenticated_self_and_returns_no_credentials(self):
        result, image = await self.accounts.start(self.scope, "42")
        self.assertEqual(image, b"test-image")
        outcome = await self.accounts.poll(self.scope, result["login_ref"])
        self.assertEqual(outcome, {"status": "authenticated", "uid": "42", "name": "小号"})
        self.client.me.assert_awaited_once_with({"sessdata": "PRIVATE-COOKIE", "bili_jct": "PRIVATE-CSRF"})
        self.assertEqual(await self.accounts.poll(self.scope, result["login_ref"]), outcome)
        self.client.me.assert_awaited_once()
        self.assertNotIn("PRIVATE", json.dumps([result, outcome]))
        reopened = Accounts(BilibiliStore(self.directory), self.client)
        self.assertEqual((await reopened.status(self.scope))["uid"], "42")

    async def test_local_bootstrap_uses_same_private_store_and_safe_receipt(self):
        args = SimpleNamespace(storage_dir=self.directory, owner_profile="owner", character="cecilia",
                               expected_uid="42", qr_output=self.directory / "preview.qr.png")
        messages = []
        code = await login(args, client=self.client, output=lambda text, **_: messages.append(text))
        self.assertEqual(code, 0)
        self.assertEqual(args.qr_output.read_bytes(), b"test-image")
        scope = account_scope(SimpleNamespace(authorization_profile_user_id="owner", character_pack_id="cecilia", global_scope=False))
        self.assertEqual(self.store.account(scope)["uid"], "42")
        self.assertNotIn("PRIVATE", str(messages))

    async def test_transient_verification_reuses_completed_scan_without_saving_unverified_credentials(self):
        result, _ = await self.accounts.start(self.scope, "42")
        self.client.me.side_effect = [BilibiliError("bilibili_timeout", retryable=True),
                                      {"mid": 42, "name": "小号"}]
        with self.assertRaisesRegex(BilibiliError, "bilibili_timeout"):
            await self.accounts.poll(self.scope, result["login_ref"])
        self.assertIsNone(self.store.account(self.scope))
        self.assertEqual((await self.accounts.poll(self.scope, result["login_ref"]))["status"], "authenticated")
        self.client.poll_login.assert_awaited_once()
        self.assertEqual(self.client.me.await_count, 2)

    async def test_local_bootstrap_retries_only_bounded_transient_read_failures(self):
        args = SimpleNamespace(storage_dir=self.directory, owner_profile="owner", character="cecilia",
                               expected_uid="42", qr_output=self.directory / "preview.qr.png")
        messages = []
        self.client.me.side_effect = [BilibiliError("bilibili_transport_failed", retryable=True),
                                      {"mid": 42, "name": "小号"}]
        self.assertEqual(await login(args, client=self.client, sleep=AsyncMock(),
                                    output=lambda text, **_: messages.append(json.loads(text))), 0)
        self.assertEqual([message["status"] for message in messages], ["scan_required", "retrying", "authenticated"])
        self.client.poll_login.assert_awaited_once()
        self.assertNotIn("PRIVATE", str(messages))
        self.client.me.side_effect = BilibiliError("bilibili_timeout", retryable=True)
        with self.assertRaisesRegex(BilibiliError, "bilibili_timeout"):
            await login(args, client=self.client, sleep=AsyncMock(), output=lambda *a, **k: None)
        self.assertEqual(self.client.me.await_count, 6)
        self.client.me.side_effect = BilibiliError("bilibili_protocol_failed")
        with self.assertRaisesRegex(BilibiliError, "bilibili_protocol_failed"):
            await login(args, client=self.client, sleep=AsyncMock(), output=lambda *a, **k: None)
        self.assertEqual(self.client.me.await_count, 7)

    async def test_wrong_account_never_persists_and_old_binding_is_preserved(self):
        result, _ = await self.accounts.start(self.scope, "43")
        with self.assertRaisesRegex(BilibiliError, "scanned_account_mismatch"):
            await self.accounts.poll(self.scope, result["login_ref"])
        self.assertIsNone(self.store.account(self.scope))
        self.bind()
        with self.assertRaisesRegex(BilibiliError, "account_binding_conflict"):
            await self.accounts.start(self.scope, "43")
        self.assertEqual(self.store.account(self.scope)["uid"], "42")

    async def test_ticket_scope_expiration_and_restart_never_reuse_a_reference(self):
        result, _ = await self.accounts.start(self.scope, "42")
        with self.assertRaisesRegex(BilibiliError, "login_reference_unavailable"):
            await self.accounts.poll("another", result["login_ref"])
        self.now = 281
        self.assertEqual((await self.accounts.poll(self.scope, result["login_ref"]))["status"], "expired")
        restarted = Accounts(BilibiliStore(self.directory), self.client)
        with self.assertRaisesRegex(BilibiliError, "login_reference_unavailable"):
            await restarted.poll(self.scope, result["login_ref"])
        other, _ = await restarted.start(self.scope, "42")
        self.assertNotEqual(result["login_ref"], other["login_ref"])

    async def test_cancellation_during_identity_verification_never_binds(self):
        ready = asyncio.Event()
        async def stalled(_):
            ready.set()
            await asyncio.Event().wait()
        self.client.me.side_effect = stalled
        result, _ = await self.accounts.start(self.scope, "42")
        task = asyncio.create_task(self.accounts.poll(self.scope, result["login_ref"]))
        await ready.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIsNone(self.store.account(self.scope))

    def test_owner_role_key_is_shared_across_channels_and_agents_but_not_other_roles(self):
        def scope(**overrides):
            return account_scope(SimpleNamespace(authorization_profile_user_id="owner", global_scope=False,
                                                 character_pack_id="cecilia", **overrides))
        self.assertEqual(scope(session_id="qq_group_shared_87"), scope(session_id="agent-1"))
        with self.assertRaisesRegex(BilibiliError, "account_context_required"):
            account_scope(SimpleNamespace(authorization_profile_user_id="", global_scope=False))
        self.assertNotEqual(scope(), account_scope(SimpleNamespace(authorization_profile_user_id="owner",
                                                                  global_scope=False, character_pack_id="other")))

    async def test_saved_subtitle_continuation_does_not_fetch_again_or_cross_scope(self):
        self.bind()
        reader = Reading(self.store, self.accounts, self.client)
        result = await reader.read(self.scope, BV, "subtitles", 1, 1, "", "")
        self.assertFalse(result["complete"])
        self.assertIn("subtitle_text_only", result["text"])
        cursor = result["cursor"]
        result = await reader.read(self.scope, BV, "subtitles", 1, 1, "", cursor)
        self.client.video_info.assert_awaited_once()
        self.client.subtitle_body.assert_awaited_once()
        self.assertGreater(result["start_line"], 1)
        with self.assertRaisesRegex(BilibiliError, "read_cursor_unknown"):
            self.store.text_page("other", "42", json.dumps([BV, "subtitles", 1, 1, ""]), cursor)
        with self.assertRaisesRegex(BilibiliError, "read_cursor_unknown"):
            await reader.read(self.scope, BV, "comments", 1, 1, "", cursor)

    def test_giant_unicode_line_is_bounded_and_reconstructed_without_loss(self):
        text = "春🌸" * 10000 + "\n下一行"
        cursor = self.store.save_text(self.scope, "42", "source", text)
        pieces, columns = [], []
        while cursor:
            result = self.store.text_page(self.scope, "42", "source", cursor)
            self.assertLessEqual(len(result["text"]), 5600)
            pieces.extend(line.split(": ", 1)[1] for line in result["text"].splitlines())
            columns.append(result["start_column"])
            cursor = result["cursor"]
        self.assertEqual("".join(pieces), text.replace("\n", ""))
        self.assertTrue(any(column > 1 for column in columns))

    async def test_no_subtitles_is_reported_without_claiming_video_consumption(self):
        self.bind()
        self.client.subtitles.return_value = {"subtitles": []}
        result = await Reading(self.store, self.accounts, self.client).read(self.scope, BV, "subtitles", 1, 1, "", "")
        self.assertEqual(result["status"], "subtitles_unavailable")
        self.assertEqual(result["consumed"], "no_subtitle_text")

    async def test_discovery_is_explicitly_public_and_strips_search_markup(self):
        self.bind()
        result = await Reading(self.store, self.accounts, self.client).discover(self.scope, "search", "樱花", 1, 5)
        self.assertEqual(result["source"], "public_search")
        self.assertEqual(result["items"][0]["title"], "樱花")
        self.assertEqual(result["next_page"], 2)

    async def test_popular_uses_no_more_and_missing_pagination_is_not_a_fake_last_page(self):
        self.bind()
        reader = Reading(self.store, self.accounts, self.client)
        for no_more in (False, True):
            self.client.discover.return_value = {"list": [], "no_more": no_more}
            result = await reader.discover(self.scope, "popular", "", 2, 2)
            self.assertEqual(result["next_page"], None if no_more else 3)
        for source, payload in [("popular", {"list": []}), ("search", {"result": []})]:
            self.client.discover.return_value = payload
            with self.assertRaisesRegex(BilibiliError, "discovery_response_invalid"):
                await reader.discover(self.scope, source, "樱花", 1, 2)

    async def test_notification_pages_are_persisted_before_continuation_and_do_not_mark_handled(self):
        self.bind()
        items = [{"id": i, "user": {"mid": 100 + i, "nickname": "网友"},
                  "item": {"source_content": "观点" * 650, "uri": "https://www.bilibili.com/video/" + BV},
                  "reply_time": 80} for i in range(30)]
        self.client.notifications.return_value = {"items": items, "cursor": {"is_end": False, "id": 1, "time": 80}}
        service = Notifications(self.store, self.accounts, self.client)
        result = await service.poll(self.scope, "replies", {})
        self.assertFalse(result["complete"])
        self.assertEqual(result["source_ids"], [str(i) for i in range(30)])
        self.assertEqual(result["unread_source_ids"], result["source_ids"])
        self.assertEqual(result["source_metadata"]["next_cursor"], {"id": 1, "time": 80})
        seen = result["text"]
        while result["cursor"]:
            result = await service.poll(self.scope, "replies", {}, result["cursor"])
            seen += result["text"]
        self.client.notifications.assert_awaited_once()
        self.assertIn('"source_id": "29"', seen)
        self.assertEqual(self.store.notification(self.scope, "42", "replies", "29")["state"], "unread")
        raw = service.open(self.scope, "replies", "29", "")
        self.assertIn("观点" * 650, raw["text"])
        service.skip(self.scope, "replies", "29")
        self.assertNotIn("29", (await service.poll(self.scope, "replies", {}))["unread_source_ids"])


class SdkRegistrationTests(unittest.IsolatedAsyncioTestCase):
    def test_distribution_entry_point_passes_the_real_host_factory_contract(self):
        from companion_v01.plugins.host.loading import _validate_zero_parameter_factory
        _validate_zero_parameter_factory(create_plugin)
        with patch("akane_bilibili.plugin.SdkClient", FakeClient):
            plugin = create_plugin()
        self.assertEqual(plugin.manifest.plugin_id, "akane.bilibili")

    async def test_real_function_adapter_registers_owner_only_tools_and_executes_a_call(self):
        with tempfile.TemporaryDirectory() as directory:
            class Registrar:
                def get_storage_dir(self): return Path(directory)
                def get_task_port(self): return None
                def get_resource_port(self): return None
                def add_capability_adapter(self, adapter): self.adapter = adapter
            registrar = Registrar()
            plugin = _build_plugin(client_factory=FakeClient)
            plugin.register(registrar)
            descriptors = await registrar.adapter.list_capabilities()
            self.assertEqual(len(descriptors), 36)
            self.assertTrue(all(item.raw["owner_only"] for item in descriptors))
            invocation = PluginInvocationContext(profile_user_id="owner", session_id="private",
                                                  authorization_profile_user_id="owner", character_pack_id="cecilia")
            result = await registrar.adapter.invoke("akane.bilibili.bilibili_account", {"action": "status"}, invocation)
            self.assertEqual(result.content, {"status": "not_bound"})
            self.assertNotIn("PRIVATE", str(result))
            await registrar.adapter.aclose()

    async def test_host_admission_rejects_group_member_and_accepts_owner(self):
        from companion_v01.instances.profiles import PluginSelection
        from companion_v01.plugins.host.runtime import PluginHost
        from companion_v01.plugins.contributions.policy import TrustedStatefulPluginContributionPolicy
        from companion_v01.plugins.host_services.storage import InstancePluginStorageService
        from companion_v01.tools.contracts import ToolExecutionContext
        from companion_v01.tools.handlers.plugins import PluginCapabilityToolBridge
        from tests.support.plugin_host import FakeDistribution, FakeEntryPoint

        with tempfile.TemporaryDirectory() as directory:
            plugin = _build_plugin(client_factory=FakeClient)
            host = PluginHost((PluginSelection("akane.bilibili", True),),
                              contribution_policy=TrustedStatefulPluginContributionPolicy(),
                              entry_points_provider=lambda: (FakeEntryPoint("akane.bilibili", lambda: plugin,
                                  distribution=FakeDistribution(version="0.4.0")),))
            host.bind_plugin_storage_service(InstancePluginStorageService(Path(directory), "test"))
            host.bind_resource_provider(SimpleNamespace(open=lambda *args, **kwargs: None))
            try:
                started = await host.start()
                self.assertEqual(started["status"], "active", started)
                bridge = PluginCapabilityToolBridge(host, config_base_dir=Path(directory))
                handler = bridge.build_tool_handlers()["akane.bilibili.bilibili_account"]
                for actor, allowed in (("qq_123", False), ("master", True)):
                    context = ToolExecutionContext("qq_group_shared_87", "group", 1, {}, client_mode="qq_text",
                                                   character_pack_id="cecilia", request_context={"actor_profile_user_id": actor})
                    result = await asyncio.to_thread(handler.execute,
                        call={"type": handler.tool_type, "arguments": {"action": "status"}}, context=context)
                    self.assertEqual(not result.capability_result.is_error, allowed, result)
            finally:
                await host.stop()


@unittest.skipUnless(importlib.util.find_spec("bilibili_api"), "pinned SDK exercised in the isolated plugin environment")
class ActualSdkTests(unittest.IsolatedAsyncioTestCase):
    async def test_subtitle_http_denial_is_reported_without_parsing_its_html_body(self):
        client = SdkClient()
        transport = SimpleNamespace(request=AsyncMock(return_value=SimpleNamespace(code=403)))
        with patch.object(client, "get_client", return_value=transport):
            with self.assertRaisesRegex(BilibiliError, "bilibili_http_failed") as caught:
                await client.subtitle_body("https://aisubtitle.hdslb.com/example.json?auth_key=private")
        self.assertEqual(caught.exception.details["http_status"], 403)
        self.assertEqual(caught.exception.details["operation"], "subtitle_fetch")
        self.assertFalse(caught.exception.retryable)
        self.assertNotIn("private", str(caught.exception.details))
        self.assertIn("User-Agent", transport.request.call_args.kwargs["headers"])

    async def test_subtitle_success_is_the_original_sdk_response_json(self):
        from bilibili_api.utils.network import BiliAPIResponse
        client = SdkClient()
        payload = {"body": [{"from": 0, "to": 1, "content": "字幕"}]}
        response = BiliAPIResponse(200, {}, {}, json.dumps(payload).encode(), "https://aisubtitle.hdslb.com/test.json")
        transport = SimpleNamespace(request=AsyncMock(return_value=response))
        with patch.object(client, "get_client", return_value=transport):
            self.assertEqual(await client.subtitle_body(response.url), payload)

    async def test_pinned_sdk_self_and_notification_signatures_are_called(self):
        client = SdkClient()
        with patch.object(client.user, "get_self_info", AsyncMock(return_value={"mid": 42, "name": "小号"})) as me:
            self.assertEqual((await client.me({"sessdata": "private"}))["mid"], 42)
            self.assertEqual(me.call_args.args[0].sessdata, "private")
        with patch.object(client.session, "get_replies", AsyncMock(return_value={"items": []})) as replies:
            await client.notifications("replies", {"id": 7, "time": 8}, {"sessdata": "private"})
            self.assertEqual(replies.call_args.kwargs, {"last_reply_id": 7, "reply_time": 8})
        with patch.object(client.session, "get_at", AsyncMock(return_value={"items": []})) as mentions:
            await client.notifications("mentions", {"id": 9, "time": 10}, {"sessdata": "private"})
            self.assertEqual(mentions.call_args.kwargs, {"last_id": 9, "at_time": 10})

    async def test_sdk_failures_do_not_expose_exception_text_and_untrusted_subtitle_url_is_rejected(self):
        client = SdkClient(timeout=0.01)
        async def fail():
            raise RuntimeError("https://example.invalid?SESSDATA=PRIVATE")
        with self.assertRaisesRegex(BilibiliError, "bilibili_protocol_failed") as caught:
            await client._request(fail())
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.details["exception_type"], "RuntimeError")
        self.assertNotIn("PRIVATE", str(caught.exception) + str(caught.exception.details))
        with self.assertRaisesRegex(BilibiliError, "subtitle_source_invalid"):
            await client.subtitle_body("https://hdslb.com.example.invalid/private")

    async def test_actual_sdk_auth_error_and_timeout_keep_structured_reasons(self):
        from bilibili_api.exceptions import ResponseCodeException
        client = SdkClient(timeout=0.001)
        async def auth():
            raise ResponseCodeException(-101, "PRIVATE-cookie rejected", {})
        with self.assertRaisesRegex(BilibiliError, "login_expired"):
            await client._request(auth())
        with self.assertRaisesRegex(BilibiliError, "bilibili_timeout"):
            await client._request(asyncio.sleep(10))

    async def test_actual_sdk_http_and_transport_failures_keep_safe_diagnostics(self):
        import httpx
        from bilibili_api.exceptions import NetworkException
        client = SdkClient()
        async def fail(exc):
            raise exc
        for error, reason, retryable in [
            (NetworkException(412, "PRIVATE-cookie"), "platform_risk_control", False),
            (NetworkException(503, "PRIVATE-cookie"), "bilibili_http_failed", True),
            (httpx.ConnectError("PRIVATE-cookie"), "bilibili_transport_failed", True),
        ]:
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(BilibiliError) as caught:
                    await client._request(fail(error), operation="account_verify")
                self.assertEqual(caught.exception.reason, reason)
                self.assertEqual(caught.exception.retryable, retryable)
                self.assertEqual(caught.exception.details["operation"], "account_verify")
                self.assertNotIn("PRIVATE", str(caught.exception.details))

    def qr_fixture(self, events, exchange_statuses=(302,), *, complete_cookies=True):
        import httpx
        from akane_bilibili.qr_login import WebQrLogin
        observed = []
        events, statuses = iter(events), iter(exchange_statuses)
        def respond(request):
            observed.append(request)
            if request.url.path.endswith("/generate"):
                data = {"qrcode_key": "private-key", "url": "https://passport.bilibili.com/qrcode/h5/login?qrcode_key=private-key"}
                return httpx.Response(200, json={"code": 0, "data": data})
            if request.url.path.endswith("/poll"):
                self.assertEqual(request.url.params["qrcode_key"], "private-key")
                return httpx.Response(200, json={"code": 0, "data": next(events)})
            self.assertEqual(request.url.host, "passport.biligame.com")
            headers = [("location", "https://example.invalid/must-not-follow"), ("set-cookie", "SESSDATA=private; Path=/; Secure")]
            if complete_cookies:
                headers += [("set-cookie", "bili_jct=csrf; Path=/; Secure"), ("set-cookie", "DedeUserID=42; Path=/; Secure")]
            return httpx.Response(next(statuses), headers=headers)
        client = SdkClient()
        return client, WebQrLogin(client._request, transport=httpx.MockTransport(respond)), observed

    async def test_qr_ticket_exchange_extracts_cookies_and_verifies_with_actual_sdk_credential(self):
        client, provider, observed = self.qr_fixture([
            {"code": 86101}, {"code": 86090},
            {"code": 0, "url": "https://passport.biligame.com/x/passport-login/web/crossDomain?ticket=private-ticket",
             "refresh_token": "private-refresh"}])
        image = await provider.start()
        self.assertTrue(image.startswith(b"\x89PNG"))
        ticket = LoginTicket(provider, image)
        self.assertEqual(await client.poll_login(ticket), ("scan", None))
        self.assertEqual(await client.poll_login(ticket), ("confirm", None))
        state, credential = await client.poll_login(ticket)
        self.assertEqual(state, "done")
        self.assertEqual(credential["sessdata"], "private")
        self.assertEqual(credential["ac_time_value"], "private-refresh")
        self.assertEqual(await client.poll_login(ticket), (state, credential))
        self.assertEqual(len(observed), 5)
        self.assertIn("Mozilla", observed[-1].headers["User-Agent"])
        self.assertNotIn("cookie", observed[-1].headers)
        with patch.object(client.user, "get_self_info", AsyncMock(return_value={"mid": 42, "name": "小号"})) as me:
            self.assertEqual((await client.me(credential))["mid"], 42)
            self.assertEqual(me.call_args.args[0].sessdata, "private")

    async def test_exchange_retry_keeps_one_use_ticket_instead_of_polling_consumed_key(self):
        client, provider, observed = self.qr_fixture([
            {"code": 0, "url": "https://passport.biligame.com/x/passport-login/web/crossDomain?ticket=private-ticket"}],
            exchange_statuses=(503, 302))
        await provider.start()
        with self.assertRaisesRegex(BilibiliError, "bilibili_http_failed") as caught:
            await provider.poll()
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(caught.exception.details["operation"], "login_exchange")
        self.assertNotIn("private-ticket", str(caught.exception.details))
        self.assertEqual((await provider.poll())[0], "done")
        self.assertEqual(sum(request.url.path.endswith("/poll") for request in observed), 1)

    async def test_legacy_query_cookies_are_explicitly_parsed_without_an_exchange_request(self):
        _, provider, observed = self.qr_fixture([
            {"code": 0, "url": "https://passport.biligame.com/crossDomain?SESSDATA=private%2Cvalue&bili_jct=csrf&DedeUserID=42"}])
        await provider.start()
        state, credential = await provider.poll()
        self.assertEqual((state, credential["sessdata"], credential["dedeuserid"]), ("done", "private,value", "42"))
        self.assertEqual(len(observed), 2)

    async def test_unknown_states_untrusted_exchange_and_incomplete_cookies_never_authenticate(self):
        for event, reason, requests in [
            ({"code": 9999}, "login_state_unknown", 2),
            ({"code": 0, "url": "https://passport.biligame.com.example.invalid/x/passport-login/web/crossDomain?ticket=private"}, "login_exchange_source_invalid", 2),
            ({"code": 0, "url": "https://passport.biligame.com/x/passport-login/web/crossDomain?ticket=private"}, "login_credential_incomplete", 3),
        ]:
            with self.subTest(reason=reason):
                _, provider, observed = self.qr_fixture([event], complete_cookies=False)
                await provider.start()
                with self.assertRaisesRegex(BilibiliError, reason):
                    await provider.poll()
                self.assertEqual(len(observed), requests)


if __name__ == "__main__":
    unittest.main()
