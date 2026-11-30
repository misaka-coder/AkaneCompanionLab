"""QQ event facts use the same structured broker contract as every channel."""

from __future__ import annotations

import asyncio
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from capcore import CapabilityResult
import httpx
from fastapi import FastAPI
from akane_plugin import EventSubscription, GROUP_CONVERSATION_EVENT, PluginInvocationContext
from companion_v01.async_task_supervisor import AsyncTaskSupervisor
from companion_v01.host.security.deployment import QQChannelRuntimeConfig
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.plugins.contributions.events import PluginEventBroker, _PluginEventRegistration
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.conversation.requests import HostTurnRequests
from companion_v01.conversation.intents import HostTurnError
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.routes.qq import build_qq_router
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.agent.controls.coordinator import TurnCoordinator
from tests.test_plugin_events import _Recorder
from tests.test_plugin_events import _Response, _RouteEngine, _Metrics


class QQInboundTurnsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        """Provide the shared QQ/channel fixture used by completion tests."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.refs = ConversationReferenceAuthority(root / "refs.key", instance_id="test")
        self.store = SessionInboxStore(root / "inbox.db")
        self.queue = DurableSessionWorkQueue(self.store)
        self.coordinator = TurnCoordinator()
        self.turns = HostTurnRequests(self.refs.resolve)
        self.turns.bind_runtime(self.queue, self.coordinator)
        self.owners = {"example.scene": "g1"}
        self.entered, self.release = threading.Event(), threading.Event()
        self.release.set()
        self.prompts, self.steers, self.logs, self.passive = [], [], [], []
        self.reject_steers = False
        self.model_error = False
        self.tools_started = False
        self.returns_tools = False

        async def execute(_registration, event, **_kwargs):
            return CapabilityResult(is_error=False, status="ok", content=event.data)

        self.broker = PluginEventBroker(
            tuple(
                _PluginEventRegistration(
                    "example.scene",
                    event_type,
                    EventSubscription(f"example.scene.{event_type}", event_type),
                    generation_id="g1",
                )
                for event_type in (GROUP_CONVERSATION_EVENT, "conversation.direct.inbound")
            ),
            executor=execute,
            owners_provider=lambda: self.owners,
        )
        self.broker.bind_turn_router(self.turns)

        channel = QQChannelRuntimeConfig(
            enabled=True,
            profile_ref="qq.test",
            bot_id="100",
            onebot_http_url="http://127.0.0.1:3001",
            webhook_secret="",
            onebot_access_token="",
            require_webhook_auth=False,
            require_self_id=True,
        )
        self.gateway = NapCatQQGateway(channel_config=channel, wake_words=("Akane",))
        engine = self.engine = _RouteEngine()
        engine.session_inbox_store = self.store
        engine.plugin_steering_observer = self.turns.steering_results

        def stream(payload):
            engine.turns.append(dict(payload))
            if self.tools_started:
                self.coordinator.mark_tool_activity(payload["_turn_control_id"])
            self.entered.set()
            if not self.release.wait(5):
                raise RuntimeError("test_model_timeout")
            if self.returns_tools:
                self.coordinator.mark_tool_activity(payload["_turn_control_id"])
            control = self.coordinator.drain(payload["_turn_control_id"],
                include_steers=self.tools_started or self.returns_tools)
            steers = control.get("steers", [])
            self.steers.extend(steers)
            applied = [] if self.reject_steers else [item.source_id for item in steers]
            failed = [item.source_id for item in steers] if self.reject_steers else []
            AkaneMemoryEngine._settle_turn_steering_receipts(
                engine,
                steers=steers,
                applied_source_ids=applied,
                failed_source_ids=failed,
            )
            if self.model_error:
                raise RuntimeError("test_model_failed")
            self.coordinator.begin_finalization(payload["_turn_control_id"], include_steers=False)
            self.prompts.append(
                self.turns.prompt_context(
                    profile_user_id=payload["real_user_id"],
                    session_id=payload["user_id"],
                    character_pack_id=str(payload.get("character_pack_id") or ""),
                )
            )
            if control.get("stop_requested"):
                yield {"type": "turn_stopped", "payload": {"status": "stopped", "speech": ""}}
            else:
                yield {
                    "type": "final_ui",
                    "payload": {
                        "status": "ok",
                        "speech": "收到事件",
                        "speech_segments": ["收到事件"],
                        "tool_events": [],
                    },
                }

        engine.process_turn_stream = stream
        engine.record_passive_qq_message = lambda payload: self.passive.append(dict(payload)) or {
            "ok": True,
            "status": "recorded",
            "source_id": "recorded",
        }
        self.supervisor = AsyncTaskSupervisor(name="qq-inbound-test")
        self.app = FastAPI()
        self.app.include_router(
            build_qq_router(
                engine=engine,
                config_module=SimpleNamespace(
                    QQ_BRIDGE_ENABLED=True,
                    QQ_STREAM_REPLIES_ENABLED=False,
                    QQ_GROUP_PASSIVE_MEMORY_MODE="all",
                    QQ_GROUP_ATTENTION_ENABLED=False,
                ),
                qq_gateway=self.gateway,
                runtime_metrics=_Metrics(),
                channel_config=channel,
                logger=SimpleNamespace(exception=lambda *a, **k: None, error=lambda *a, **k: None),
                log_event=lambda name, **data: self.logs.append((name, data)),
                turn_coordinator=self.coordinator,
                session_work_queue=self.queue,
                async_task_supervisor=self.supervisor,
                plugin_turn_router=self.turns,
                plugin_agent_event_handler_registrar=self.turns.register_channel,
                plugin_event_broker_provider=lambda: self.broker,
                plugin_conversation_ref_issuer=self.refs.issue_qq,
            )
        )
        self.network_patch = patch(
            "companion_v01.channels.qq.onebot.transport.requests.Session.request",
            return_value=_Response(),
        )
        self.network = self.network_patch.start()
        self.addCleanup(self.network_patch.stop)

        async def close():
            self.release.set()
            await self.supervisor.close()
            await self.queue.close()
            await self.turns.aclose()

        self.addAsyncCleanup(close)

    async def test_manual_bilibili_reminder_keeps_options_and_waits_for_the_original_private_turn(self):
        from companion_v01.conversation.intents import HostJobTurnIntent
        from unittest.mock import Mock
        self.engine.initiative_wake_is_current = Mock(return_value={"ok": True, "applicable": False})
        self.engine._note_initiative_turn_outcome = Mock(return_value={})
        with patch("config.MASTER_QQ", "300"):
            session_id, profile = self.gateway.resolve_identity(user_id=300, group_id=0)
            reference = self.refs.issue_qq(profile_user_id=profile, session_id=session_id,
                                          character_pack_id="cecilia", user_id=300)
            fire = {"target": "bilibili_browse", "options": {"read_only": True, "wrap_up_after_minutes": 2}}
            intent = HostJobTurnIntent(message="想去 B站逛逛，也可以继续聊天。", data={"target": "bilibili_browse"},
                source="host.initiative", event_type="host.initiative.manual", conversation_ref=reference,
                trace_id="manual-browsing", idempotency_key="manual-browsing", requires_queue=True,
                memory_mode="current_turn", turn_kind="qq_initiative", initiative_fire=fire)
            async with self.coordinator.hold(profile, session_id, actor_id="qq:300", channel="qq_text", turn_kind="chat"):
                receipt = await self.turns.submit(intent)
                self.assertTrue(receipt.ok, receipt)
                self.assertEqual(self.engine.turns, [])
            async def completed():
                while not self.engine.turns:
                    await asyncio.sleep(0.01)
            await asyncio.wait_for(completed(), 5)
            await asyncio.wait_for(asyncio.gather(*list(self.queue._workers.values())), 5)
        payload = self.engine.turns[-1]
        self.assertEqual(payload["user_id"], session_id)
        self.assertEqual(payload["real_user_id"], profile)
        self.assertEqual(payload["character_pack_id"], "cecilia")
        self.assertEqual(payload["initiative_rule_id"], "")
        self.assertEqual(payload["initiative_fire"], fire)
        self.assertEqual(payload["turn_kind"], "qq_initiative")
        self.assertEqual(self.steers, [])

    async def test_verified_bot_quote_keeps_independent_admission_after_queueing(self):
        event = {
            "post_type": "message", "message_type": "group", "self_id": 100,
            "user_id": 300, "group_id": 87, "message_id": 871001,
            "message": [
                {"type": "reply", "data": {"id": "871000"}},
                {"type": "text", "data": {"text": "可以呀"}},
            ],
        }
        self.gateway.resolve_quoted_message_evidence = lambda _event, **_kw: {
            "ok": True, "quoted_message": {
                "message_id": "871000", "text": "一起喝茶吧", "actor_id": "100",
                "actor_label": "Akane", "actor_is_bot": True,
                "conversation_kind": "group", "conversation_id": "87",
            }, "attachments": [],
        }
        session, profile = self.gateway.resolve_identity(user_id=300, group_id=87)
        context = SimpleNamespace(profile_user_id=profile, session_id=session,
                                  character_pack_id=self.gateway.resolve_character_pack_id(session))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
            async with self.coordinator.hold(
                context.profile_user_id, context.session_id, actor_id="qq:300",
                channel="qq", memory_domain=context.character_pack_id,
            ) as token:
                self.coordinator.begin_finalization(token)
                response = (await client.post("/api/qq/napcat/event", json=event)).json()
                self.assertIn("send_result", response)
                self.assertEqual(response["send_result"]["status"], "queued", response)
                self.assertEqual(self.engine.turns, [])
                self.assertTrue(self.turns._inbounds)
                self.assertTrue(all(not inbound.required for inbound in self.turns._inbounds.values()))
            self.assertTrue(await asyncio.to_thread(self.entered.wait, 3), self.logs)
            await self.supervisor.close()
            await self.queue.close(timeout=5)
        self.assertEqual(len(self.engine.turns), 1, self.logs)
        self.assertEqual(self.engine.turns[0]["turn_kind"], "qq_optional_reply")
        sends = [call for call in self.network.call_args_list if call.args[1].endswith("/send_group_msg")]
        self.assertEqual(len(sends), 1)
        self.assertFalse(any("failed" in name for name, _data in self.logs), self.logs)

    async def test_plugin_only_admission_still_requires_a_live_request(self):
        context = PluginInvocationContext("profile", "session", "qq", character_pack_id="reimu")
        with self.turns.inbound(context, required=True) as inbound:
            with self.assertRaisesRegex(HostTurnError, "agent_turn_scope_expired"):
                with self.turns.processing_inbound(inbound, "turn-token"):
                    self.fail("An unrequested passive input must not run a model.")

    @staticmethod
    def _group_message(actor, message_id, text):
        return {
            "post_type": "message", "message_type": "group", "self_id": 100,
            "user_id": actor, "group_id": 87, "message_id": message_id,
            "sender": {"user_id": actor, "nickname": f"user-{actor}"},
            "message": [{"type": "at", "data": {"qq": "100"}},
                        {"type": "text", "data": {"text": text}}],
        }

    async def test_normal_reply_returns_owner_and_starter_inputs_to_fifo(self):
        event = self._group_message
        self.release.clear()
        with patch("config.MASTER_QQ", "300"):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
                first = asyncio.create_task(client.post("/api/qq/napcat/event", json=event(200, 873001, "普通问题")))
                try:
                    self.assertTrue(await asyncio.to_thread(self.entered.wait, 3), self.logs)
                    for actor, message_id, text in (
                        (400, 873002, "另一位群友的问题"),
                        (300, 873003, "主人的普通问题"),
                        (200, 873004, "发起者的第二个问题"),
                    ):
                        result = (await client.post("/api/qq/napcat/event", json=event(actor, message_id, text))).json()
                        self.assertEqual(result["send_result"]["status"],
                                         "queued" if actor == 400 else "suppressed", result)
                    duplicate = (await client.post("/api/qq/napcat/event", json=event(300, 873003, "主人的普通问题"))).json()
                    self.assertEqual(duplicate["reason"], "duplicate_event", duplicate)
                    self.assertEqual(len(self.engine.turns), 1)
                    self.assertEqual(self.store.pending_count("qq_group_shared_87\0qq_group_shared_87"), 3)
                finally:
                    self.release.set()
                    first_response = (await first).json()
                self.assertEqual(first_response["status"], "ok", first_response)
                await asyncio.wait_for(asyncio.gather(*list(self.queue._workers.values())), 5)
                await self.supervisor.close()
                await self.queue.close(timeout=5)
        self.assertEqual(self.steers, [])
        self.assertEqual([payload["message"] for payload in self.engine.turns], [
            "【user-200】普通问题", "【user-400】另一位群友的问题",
            "【user-300】主人的普通问题", "【user-200】发起者的第二个问题",
        ])
        queued = [data for name, data in self.logs if name == "qq_group_turn_queued"]
        self.assertEqual(len(queued), 1)
        self.assertEqual([data["queue_sequence"] for data in queued], sorted(
            data["queue_sequence"] for data in queued
        ))
        self.assertEqual(self.store.pending_count("qq_group_shared_87\0qq_group_shared_87"), 0)

    async def test_inputs_during_first_request_follow_source_rules_before_any_tool(self):
        self.returns_tools = True
        self.release.clear()
        with patch("config.MASTER_QQ", "300"):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
                first = asyncio.create_task(client.post("/api/qq/napcat/event",
                    json=self._group_message(200, 876001, "电脑卡住了")))
                try:
                    self.assertTrue(await asyncio.to_thread(self.entered.wait, 3))
                    for actor, identifier, text in ((400, 876002, "我的问题"),
                            (200, 876003, "好了好了"), (300, 876004, "先核对现状")):
                        result = (await client.post("/api/qq/napcat/event",
                            json=self._group_message(actor, identifier, text))).json()
                        self.assertEqual(result["send_result"]["status"],
                            "queued" if actor == 400 else "suppressed", result)
                    self.assertEqual(self.steers, [])
                finally:
                    self.release.set()
                    await first
                await asyncio.wait_for(asyncio.gather(*list(self.queue._workers.values())), 5)
        self.assertEqual([item.actor_id for item in self.steers], ["qq:200", "qq:300"])
        self.assertEqual([payload["message"] for payload in self.engine.turns],
            ["【user-200】电脑卡住了", "【user-400】我的问题"])
        self.assertEqual(self.store.pending_count("qq_group_shared_87\0qq_group_shared_87"), 0)

    async def test_owner_message_during_a_dequeued_ordinary_reply_starts_its_own_turn(self):
        event = self._group_message
        self.release.clear()
        with patch("config.MASTER_QQ", "300"):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
                async with self.coordinator.hold(
                    "qq_group_shared_87", "qq_group_shared_87", accepts_steering=False,
                ):
                    initial = (await client.post("/api/qq/napcat/event", json=event(200, 874001, "排队的普通问题"))).json()
                    self.assertEqual(initial["send_result"]["status"], "queued", initial)
                try:
                    self.assertTrue(await asyncio.to_thread(self.entered.wait, 3), self.logs)
                    result = (await client.post("/api/qq/napcat/event", json=event(300, 874002, "主人还有一个问题"))).json()
                    self.assertEqual(result["send_result"]["status"], "suppressed", result)
                    self.assertEqual(len(self.engine.turns), 1)
                finally:
                    self.release.set()
                await asyncio.wait_for(asyncio.gather(*list(self.queue._workers.values())), 5)
                await self.supervisor.close()
                await self.queue.close(timeout=5)
        self.assertEqual(self.steers, [])
        self.assertEqual([payload["message"] for payload in self.engine.turns], [
            "【user-200】排队的普通问题", "【user-300】主人还有一个问题",
        ])
        self.assertEqual(self.store.pending_count("qq_group_shared_87\0qq_group_shared_87"), 0)

    async def test_owner_message_after_tool_task_finalization_is_queued(self):
        with patch("config.MASTER_QQ", "300"):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
                async with self.coordinator.hold(
                    "qq_group_shared_87", "qq_group_shared_87", actor_id="qq:200", channel="qq",
                ) as token:
                    self.assertTrue(self.coordinator.mark_tool_activity(token))
                    self.assertEqual(self.coordinator.begin_finalization(token)["status"], "finalizing")
                    result = (await client.post("/api/qq/napcat/event", json=self._group_message(
                        300, 875001, "收尾时的新问题",
                    ))).json()
                    self.assertEqual(result["send_result"]["status"], "queued", result)
                    self.assertEqual(self.engine.turns, [])
                    self.assertEqual(self.coordinator.drain(token)["steers"], [])
                await asyncio.wait_for(asyncio.gather(*list(self.queue._workers.values())), 5)
        self.assertEqual(self.steers, [])
        self.assertEqual([payload["message"] for payload in self.engine.turns], ["【user-300】收尾时的新问题"])
        self.assertEqual(self.store.pending_count("qq_group_shared_87\0qq_group_shared_87"), 0)

    async def test_owner_can_steer_another_actor_task_past_queued_group_messages(self):
        def event(actor, message_id, text):
            return {
                "post_type": "message", "message_type": "group", "self_id": 100,
                "user_id": actor, "group_id": 87, "message_id": message_id,
                "sender": {"user_id": actor, "nickname": f"user-{actor}"},
                "message": [{"type": "at", "data": {"qq": "100"}},
                            {"type": "text", "data": {"text": text}}],
            }

        self.tools_started = True
        self.release.clear()
        with patch("config.MASTER_QQ", "300"):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
                first = asyncio.create_task(client.post("/api/qq/napcat/event", json=event(200, 872001, "修复执行器")))
                try:
                    self.assertTrue(await asyncio.to_thread(self.entered.wait, 3), self.logs)
                    waiting = (await client.post("/api/qq/napcat/event", json=event(400, 872002, "稍后回答我"))).json()
                    self.assertEqual(waiting["send_result"]["status"], "queued", waiting)
                    owner = (await client.post("/api/qq/napcat/event", json=event(300, 872003, "别跑全量测试"))).json()
                    self.assertEqual(owner["send_result"]["reason"], "steer_accepted_without_visible_ack", owner)
                    self.assertEqual(len(self.engine.turns), 1)
                    self.assertEqual(self.store.pending_count(
                        f"{owner['profile_user_id']}\0{owner['session_id']}"), 2)
                finally:
                    self.release.set()
                    first_response = (await first).json()
                self.assertEqual(first_response["status"], "ok", first_response)
                self.assertEqual([item.content for item in self.steers], ["【user-300】别跑全量测试"])
                self.assertEqual(self.steers[0].actor_id, "qq:300")
                owner_item = self.store.get(self.steers[0].receipt_item_id)
                self.assertEqual(owner_item.status, "committed")
                await self.supervisor.close()
                await self.queue.close(timeout=5)
                self.assertEqual(len(self.engine.turns), 2)
                self.assertIn("稍后回答我", self.engine.turns[-1]["message"])
                self.assertFalse(any("failed" in name for name, _data in self.logs), self.logs)

    async def test_group_event_preserves_channel_facts_and_host_identity(self):
        recorder = _Recorder()
        broker = PluginEventBroker(
            (_PluginEventRegistration(
                "example.qq",
                GROUP_CONVERSATION_EVENT,
                EventSubscription("example.qq.group", GROUP_CONVERSATION_EVENT),
            ),),
            executor=recorder,
        )
        context = PluginInvocationContext(
            "qq_group_shared_87",
            "qq_group_shared_87",
            "qq",
            character_pack_id="reimu",
            conversation_ref="signed-reference",
        )
        receipt = await broker.emit(GROUP_CONVERSATION_EVENT, {
            "conversation_kind": "group",
            "conversation_id": "87",
            "actor_id": "qq:123",
            "text": "今晚风很大",
            "channel": "qq",
        }, context=context, event_key="group-event-1")
        async with asyncio.timeout(5):
            while not (done := await broker.receipt(receipt.dispatch_id)).complete:
                await asyncio.sleep(0.01)

        self.assertEqual(done.status, "completed")
        event = recorder.events[0]
        self.assertTrue(event.event_id)
        self.assertNotEqual(event.event_id, "group-event-1")
        self.assertEqual(event.source, "@host")
        self.assertEqual(event.data["actor_id"], "qq:123")
        self.assertEqual(event.data["conversation_kind"], "group")
        self.assertEqual(event.version, 1)


if __name__ == "__main__":
    unittest.main()
