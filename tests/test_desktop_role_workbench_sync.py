"""Backend contract tests for unified desktop pet (/think) and workbench role sessions."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
import httpx

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.agent.subagents.contracts import SubagentRunResult
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.channels.desktop.auth import DesktopConversationAuth
from companion_v01.channels.desktop.delivery.mirror import DesktopEventMirror
from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.channels.modes import ModeProfileRegistry
from companion_v01.characters.profiles import load_persona_config
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.jobs.observations import observe
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.prompts.builder import PromptBuilder
from companion_v01.prompts.context import output_protocol
from companion_v01.prompts.profiles import PromptProfileRegistry
from companion_v01.routes.think import build_think_router
from companion_v01.routes.workbench import build_workbench_router
from companion_v01.store import MemoryStore
from tests.test_agent_messages import _Engine, _providers


class _Inbound:
    def __init__(self):
        self.completed = []

    @contextmanager
    def inbound(self, context):
        yield "input-" + context.session_id

    @contextmanager
    def processing_inbound(self, inbound, token):
        yield

    def finish_inbound(self, inbound, **result):
        self.completed.append((inbound, result))


class _AllowGuard:
    def try_acquire(self):
        return SimpleNamespace(allowed=True, acquired=True, reason="", message="")

    def release(self):
        pass


class _Metrics:
    def observe_request(self, *args, **kwargs):
        pass

    def incr(self, *args, **kwargs):
        pass


class _SyncTestEngine(_Engine):
    def __init__(self, store, memory_store: MemoryStore):
        super().__init__(store)
        self.store = memory_store
        self.turn_coordinator = TurnCoordinator()
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.inputs: list[dict] = []
        self.stream_script = None
        self.once_script = None

    def _resolve_payload_character_pack_id(self, payload):
        return str(payload.get("character_pack_id") or "cecilia")

    def process_turn_stream(self, payload):
        self.inputs.append(dict(payload))
        self.started.set()
        self.release.wait(5.0)
        if self.stream_script is not None:
            yield from self.stream_script(payload)
            return
        profile = str(payload.get("real_user_id") or payload.get("user_id") or "owner")
        session = str(payload.get("user_id") or "desktop")
        character = self._resolve_payload_character_pack_id(payload)
        if not payload.get("transient_user_message") and payload.get("turn_kind") != "desktop_pet_proactive":
            self.store.add_message(
                profile_user_id=profile,
                session_id=session,
                character_pack_id=character,
                role="user",
                content=str(payload.get("message") or ""),
            )
            self.store.add_message(
                profile_user_id=profile,
                session_id=session,
                character_pack_id=character,
                role="assistant",
                content="第一句回复。\n第二句回复。",
            )
        observe("tool_start", {"call_ref": "c1", "tool_type": "web_search", "summary": "查一下"}, "")
        observe("tool_result", {"call_ref": "c1", "tool_type": "web_search", "status": "ok", "duration_ms": 12}, "ok")
        yield {"type": "ui", "emotion": "happy"}
        yield {"type": "speech_mode", "speech_protocol": "speech_units_v1", "emotion": "happy"}
        yield {"type": "speech_chunk", "text": "第一句"}
        yield {"type": "speech_unit_text", "unit_index": 0, "text": "第一句回复。", "emotion": "happy"}
        yield {"type": "voice_segment", "unit_index": 0, "index": 0, "text": "第一句配音", "say": "第一句配音", "display_text": "第一句回复。", "emotion": "happy"}
        yield {"type": "voice_unit_end", "unit_index": 0, "display_text": "第一句回复。", "has_voice": True, "emotion": "happy"}
        yield {"type": "speech_segment", "index": 0, "text": "第一句回复。"}
        yield {"type": "speech_segment", "index": 1, "text": "第二句回复。"}
        yield {
            "type": "final",
            "payload": {
                "status": "ok",
                "emotion": "happy",
                "speech_protocol": "speech_units_v1",
                "utterances": [
                    {"emotion": "happy", "text": "第一句回复。", "say": "第一句配音"},
                    {"emotion": "normal", "text": "第二句回复。", "say": "第二句配音"},
                ],
                "speech": "第一句回复。\n第二句回复。",
                "speech_segments": ["第一句回复。", "第二句回复。"],
                "client_mode": "desktop_pet",
            },
        }

    def process_turn(self, payload):
        self.inputs.append(dict(payload))
        if self.once_script is not None:
            return self.once_script(payload)
        observe("tool_start", {"call_ref": "o1", "tool_type": "web_search", "summary": "once"}, "")
        observe("tool_result", {"call_ref": "o1", "tool_type": "web_search", "status": "ok", "duration_ms": 5}, "ok")
        return {"status": "ok", "emotion": "normal", "speech": "单次回复。", "speech_segments": ["单次回复。"]}


class DesktopRoleWorkbenchSyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.job_store = HostJobStore(self.root / "jobs.db")
        self.inbox = SessionInboxStore(self.root / "inbox.db")
        self.queue = DurableSessionWorkQueue(self.inbox)
        self.memory_store = MemoryStore(self.root / "conversation")
        self.engine = _SyncTestEngine(self.job_store, self.memory_store)
        self.engine.session_inbox_store = self.inbox
        self.background = BackgroundTaskRunner({"subagents": 1})
        self.refs = ConversationReferenceAuthority(self.root / "references.key", instance_id="test-instance")
        self.runtime = build_subagent_runtime(
            engine=self.engine,
            store=self.job_store,
            background_tasks=self.background,
            completion_publisher=None,
            completion_work=None,
            conversation_ref_issuer=self.refs.issue,
        )
        self.delivered_frames: list[dict] = []
        self.desktop_online = True
        self.custom_deliver = None

        async def deliver_to_pet(frame: dict) -> dict:
            if self.custom_deliver is not None:
                res = self.custom_deliver(frame)
                return await res if hasattr(res, "__await__") else res
            self.delivered_frames.append(frame)
            return {"ok": True, "status": "queued"}

        self.deliver_to_pet = deliver_to_pet
        self.workbench = DesktopWorkbench(
            engine=self.engine,
            queue=self.queue,
            references=self.refs,
            turn_requests=_Inbound(),
            desktop_event_delivery=self.deliver_to_pet,
            desktop_event_available=lambda: self.desktop_online,
        )
        self.engine.desktop_workbench = self.workbench
        self.engine.agent_reply_senders.register("desktop_workbench", build_workbench_reply_sender(self.workbench))
        self.auth = DesktopConversationAuth(
            AdminWriteAuth(token="test-admin", require_token=True, allow_loopback_without_token=False),
            route_prefix="/api/bots/one",
        )
        app = FastAPI()
        app.include_router(build_workbench_router(service=self.workbench, auth=self.auth), prefix="/api/bots/one")
        app.include_router(
            build_think_router(
                engine=self.engine,
                admin_auth=self.auth,
                public_guard=_AllowGuard(),
                runtime_metrics=_Metrics(),
                log_event=lambda *a, **kw: None,
                turn_coordinator=self.engine.turn_coordinator,
                session_work_queue=self.queue,
                desktop_agent_frame_delivery=self.deliver_to_pet,
                desktop_agent_event_delivery=self.deliver_to_pet,
                desktop_agent_event_available=lambda: self.desktop_online,
                desktop_workbench=self.workbench,
            ),
            prefix="/api/bots/one",
        )
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.headers = {"X-Akane-Desktop-Chat-Token": self.auth.issue()["token"]}
        self.identity = dict(user_id="desktop", real_user_id="owner", character_pack_id="cecilia")
        self.scope = self.workbench.scope(self.identity)

    async def asyncTearDown(self):
        self.engine.release.set()
        self.queue.request_shutdown()
        await self.queue.close(timeout=3)
        self.background.close(timeout=3)
        await self.client.aclose()
        self.temp.cleanup()

    async def wb_post(self, route: str, **body):
        return await self.client.post("/api/bots/one/workbench" + route, json={**self.identity, **body}, headers=self.headers)

    async def wb_get(self, route: str, **query):
        return await self.client.get("/api/bots/one/workbench" + route, params={**self.identity, **query}, headers=self.headers)

    async def wait_for(self, check):
        for _ in range(300):
            value = check()
            if value:
                return value
            await asyncio.sleep(0.01)
        self.fail("condition did not settle in time")

    def _build_prompt_and_protocol(self, payload: dict) -> tuple[str, str, output_protocol.OutputProtocolSpec]:
        policy = {
            "language": "日语",
            "default_style": "gentle",
            "styles": {"gentle": {"profile_id": "p1", "description": "轻柔"}},
        }
        client_context = ModeProfileRegistry().resolve_from_payload(payload)
        profile = PromptProfileRegistry().resolve(client_context)
        mode_prompt = profile.mode_prompt_override(debug_enabled=False)
        with patch.object(output_protocol, "character_speech_policy", return_value=policy):
            protocol = output_protocol.resolve_output_protocol(
                self.engine,
                SimpleNamespace(character_pack_id=payload["character_pack_id"]),
                SimpleNamespace(client_context=client_context),
            )
        builder = PromptBuilder(load_persona_config())
        context = builder.build_generation_context(
            now_ts=1_760_000_000,
            current_message_text=str(payload.get("message") or ""),
            episodic_summary_text="",
            semantic_summary_text="",
            memory_text="",
            current_visual_context="",
            resource_context="",
            extra_context="",
            visual_defaults={"emotion": "normal", "outfit": "default", "major": "room", "minor": "desk", "background": "room", "bgm": ""},
            allow_tool_call=True,
            tool_prompt_context="",
            debug_enabled=False,
            system_prompt_override=profile.system_prompt_override,
            mode_prompt_override=mode_prompt,
        )
        return context["system_prompt"], mode_prompt, protocol

    async def test_prompt_and_protocol_byte_identical_between_think_and_workbench_role(self):
        baseline = None
        for voice_enabled in (False, True):
            self.engine.inputs.clear()
            # 1) Submit via workbench role session
            resp = await self.wb_post(
                "/messages",
                message="你好呀",
                request_id=f"align-{voice_enabled}",
                voice_output_enabled=voice_enabled,
                current_visual={"costume": "casual"},
                desktop_activity={"app": "music", "title": "Lofi"},
            )
            self.assertEqual(resp.status_code, 202, resp.text)
            run_id = resp.json()["run_id"]
            session_key = "\0".join(("owner", "desktop"))
            await self.wait_for(
                lambda rid=run_id, sk=session_key: self.inbox.get(rid).status == "committed" and not self.queue.has_work(sk)
            )
            wb_payload = self.engine.inputs[-1]

            # 2) Submit via desktop pet POST /think with matching voice_output_enabled
            think_resp = await self.client.post(
                "/api/bots/one/think",
                json={
                    **self.identity,
                    "message": "你好呀",
                    "client_mode": "desktop_pet",
                    "client_capabilities": [
                        "speech_segments",
                        "speech_units_v1",
                        "tts",
                        "file_drop",
                        "tool_actions",
                        "audio_playback",
                    ],
                    "voice_output_enabled": voice_enabled,
                },
                headers=self.headers,
            )
            self.assertEqual(think_resp.status_code, 200)
            think_payload = self.engine.inputs[-1]

            self.assertIn("speech_units_v1", wb_payload["client_capabilities"])
            self.assertEqual(len(wb_payload["client_capabilities"]), len(set(wb_payload["client_capabilities"])))
            self.assertEqual(wb_payload["voice_output_enabled"], voice_enabled)
            self.assertEqual(wb_payload["current_visual"], {"costume": "casual"})
            self.assertEqual(wb_payload["desktop_activity"], {"app": "music", "title": "Lofi"})

            wb_sys, wb_mode, wb_protocol = self._build_prompt_and_protocol(wb_payload)
            pet_sys, pet_mode, pet_protocol = self._build_prompt_and_protocol(think_payload)
            self.assertEqual(wb_mode, pet_mode)
            self.assertEqual(wb_sys, pet_sys)
            self.assertEqual(wb_protocol, pet_protocol)
            self.assertIs(wb_protocol.expect_voice, voice_enabled)
            self.assertIn('<line emotion="emotion_id">display text</line>', wb_sys)
            self.assertNotIn(wb_protocol.snapshot_text.splitlines()[0], wb_sys)
            if voice_enabled:
                self.assertEqual((wb_sys, wb_mode), baseline)
                self.assertEqual(wb_protocol.mode, "speech")
                self.assertIn("</say></line>", wb_protocol.snapshot_text)
            else:
                baseline = (wb_sys, wb_mode)
                self.assertEqual(wb_protocol.mode, "text")
                self.assertIn('纯文字模式', wb_protocol.snapshot_text)

        # Working agent session (agent_id != "") ignores desktop fields and never pushes to pet.
        self.delivered_frames.clear()
        seen_agent_requests = []

        def run_agent(request, *, cancelled):
            seen_agent_requests.append(request)
            return SubagentRunResult("succeeded", request.child_session_id, reply_text="完成", summary="完成")

        self.runtime.providers = _providers(run_agent)
        created = (await self.wb_post("/sessions", name="工作伙伴", request_id="sync-agent-1")).json()
        agent_id = created["agent_id"]
        sent = (await self.wb_post(
            "/messages",
            agent_id=agent_id,
            message="请检查代码",
            request_id="agent-msg-1",
            voice_output_enabled=True,
            current_visual={"costume": "maid"},
            desktop_activity={"app": "vscode"},
        )).json()
        self.assertTrue(sent["ok"], sent)
        await self.wait_for(lambda: self.job_store.get(sent["run_id"], owner=self.scope.owner).status == "succeeded")
        self.assertEqual(self.delivered_frames, [])
        self.assertEqual(len(seen_agent_requests), 1)
        self.assertNotIn("voice_output_enabled", seen_agent_requests[0].execution_context)
        self.assertNotIn("current_visual", seen_agent_requests[0].execution_context)
        self.assertNotIn("desktop_activity", seen_agent_requests[0].execution_context)

    async def test_workbench_role_dual_fanout_to_desktop_pet_and_single_sqlite_final(self):
        resp = await self.wb_post(
            "/messages",
            message="聊两句吧",
            request_id="fanout-1",
            voice_output_enabled=True,
        )
        self.assertEqual(resp.status_code, 202, resp.text)
        run_id = resp.json()["run_id"]
        await self.wait_for(lambda: self.inbox.get(run_id).status == "committed")

        # Verify desktop pet mirror received strictly consecutive sequences with full stream + final + stream_end.
        envelopes = [frame["_desktop_turn_event"] for frame in self.delivered_frames if "_desktop_turn_event" in frame]
        self.assertGreaterEqual(len(envelopes), 4, self.delivered_frames)
        self.assertEqual([env["sequence"] for env in envelopes], list(range(len(envelopes))))
        self.assertEqual({env["stream_id"] for env in envelopes}, {envelopes[0]["stream_id"]})
        flat_events = [ev for env in envelopes for ev in env["events"]]
        flat_types = [ev["type"] for ev in flat_events]
        self.assertEqual(flat_types[0], "stream_start")
        self.assertIn("ui", flat_types)
        self.assertIn("speech_mode", flat_types)
        self.assertIn("speech_unit_text", flat_types)
        self.assertIn("voice_segment", flat_types)
        self.assertIn("voice_unit_end", flat_types)
        self.assertIn("speech_segment", flat_types)
        self.assertEqual(flat_types[-2:], ["final", "stream_end"])
        self.assertEqual(flat_events[-1]["status"], "ok")
        final_payload = flat_events[-2]["payload"]
        self.assertEqual(final_payload["emotion"], "happy")
        self.assertEqual(final_payload["speech"], "第一句回复。\n第二句回复。")
        self.assertEqual(len(final_payload["utterances"]), 2)

        # Verify workbench SQLite has exactly 1 final and NO per-token/transport framing noise.
        wb_events = (await self.wb_get("/events")).json()["events"]
        wb_types = [ev["type"] for ev in wb_events]
        self.assertEqual(wb_types.count("input"), 1)
        self.assertEqual(wb_types.count("run_start"), 1)
        self.assertEqual(wb_types.count("final"), 1)
        self.assertIn("speech_segment", wb_types)
        self.assertIn("tool_start", wb_types)
        self.assertIn("tool_result", wb_types)
        for forbidden in ("stream_start", "stream_end", "speech_chunk", "voice_segment", "voice_unit_end", "speech_unit_text"):
            self.assertNotIn(forbidden, wb_types)

    async def test_workbench_role_mirror_circuit_breaks_when_offline_error_or_slow_ack(self):
        # 1) Offline pet -> zero delivery calls, workbench still succeeds.
        self.desktop_online = False
        self.delivered_frames.clear()
        resp = await self.wb_post("/messages", message="离线测试", request_id="offline-1")
        run_id = resp.json()["run_id"]
        await self.wait_for(lambda: self.inbox.get(run_id).status == "committed")
        self.assertEqual(self.delivered_frames, [])
        wb_events = [ev for ev in (await self.wb_get("/events")).json()["events"] if ev["run_id"] == run_id]
        self.assertEqual(sum(ev["type"] == "final" for ev in wb_events), 1)

        # 2) Pet returns ok=False on first frame -> circuit trips, drops all subsequent frames (no out-of-order error).
        self.desktop_online = True
        attempts = []

        def fail_first(frame):
            attempts.append(frame)
            return {"ok": False, "status": "unavailable", "reason": "desktop_ui_unavailable"}

        self.custom_deliver = fail_first
        resp = await self.wb_post("/messages", message="降级测试", request_id="degrade-1")
        run_id = resp.json()["run_id"]
        await self.wait_for(lambda: self.inbox.get(run_id).status == "committed")
        self.assertEqual(len(attempts), 1)
        wb_events = [ev for ev in (await self.wb_get("/events")).json()["events"] if ev["run_id"] == run_id]
        self.assertEqual(sum(ev["type"] == "final" for ev in wb_events), 1)

        # 3) Pet raises exception -> circuit trips, workbench succeeds.
        boom_attempts = []

        async def raise_error(frame):
            boom_attempts.append(frame)
            raise RuntimeError("socket dropped")

        self.custom_deliver = raise_error
        resp = await self.wb_post("/messages", message="异常测试", request_id="boom-1")
        run_id = resp.json()["run_id"]
        await self.wait_for(lambda: self.inbox.get(run_id).status == "committed")
        self.assertEqual(len(boom_attempts), 1)
        wb_events = [ev for ev in (await self.wb_get("/events")).json()["events"] if ev["run_id"] == run_id]
        self.assertEqual(sum(ev["type"] == "final" for ev in wb_events), 1)

        # 4) Direct mirror test: slow ACK does not block enqueue and close(timeout=0.05) cancels cleanly.
        started = asyncio.Event()
        cancelled = False

        async def hang_ack(_frame):
            nonlocal cancelled
            started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled = True
                raise
            return {"ok": True}

        mirror = DesktopEventMirror(hang_ack, available=lambda: True)
        t0 = time.perf_counter()
        mirror.enqueue({"_desktop_turn_event": {"sequence": 0, "events": [{"type": "stream_start"}]}})
        mirror.enqueue({"_desktop_turn_event": {"sequence": 1, "events": [{"type": "ui", "emotion": "happy"}]}})
        self.assertLess(time.perf_counter() - t0, 0.1)
        await asyncio.wait_for(started.wait(), timeout=1.0)
        t1 = time.perf_counter()
        await mirror.close(timeout=0.05)
        self.assertLess(time.perf_counter() - t1, 0.5)
        self.assertTrue(mirror.degraded)
        self.assertTrue(cancelled)

    async def test_desktop_think_syncs_realtime_to_workbench_without_loopback_or_history_duplication(self):
        # Seed legacy conversation message BEFORE /think so history_boundary must freeze at seq_no=1.
        self.memory_store.add_message(
            profile_user_id="owner",
            session_id="desktop",
            character_pack_id="cecilia",
            role="user",
            content="很久以前的历史消息",
        )
        self.delivered_frames.clear()

        resp = await self.client.post(
            "/api/bots/one/think",
            json={**self.identity, "message": "从桌宠发来的消息", "source_message_id": "pet-msg-1"},
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 200)
        lines = [json.loads(line) for line in resp.text.splitlines() if line.strip()]
        self.assertTrue(any(ev.get("type") == "final" for ev in lines))

        # Zero loopback push back to desktop_agent_event_delivery!
        self.assertEqual(self.delivered_frames, [])

        # Workbench events contain input, run_start, tool observations, speech_segment, and exactly 1 final.
        wb_events = (await self.wb_get("/events")).json()["events"]
        wb_types = [ev["type"] for ev in wb_events]
        self.assertEqual(wb_types.count("input"), 1)
        self.assertEqual(wb_types.count("run_start"), 1)
        self.assertEqual(wb_types.count("tool_start"), 1)
        self.assertEqual(wb_types.count("tool_result"), 1)
        self.assertEqual(wb_types.count("speech_segment"), 2)
        self.assertEqual(wb_types.count("final"), 1)
        for forbidden in ("stream_start", "stream_end", "speech_chunk", "voice_segment", "voice_unit_end", "speech_unit_text"):
            self.assertNotIn(forbidden, wb_types)
        input_event = next(ev for ev in wb_events if ev["type"] == "input")
        self.assertEqual(input_event["data"]["message_id"], "pet-msg-1")
        self.assertEqual(input_event["data"]["text"], "从桌宠发来的消息")

        # Preceding history + workbench events concatenated has ZERO duplicate messages.
        history = (await self.wb_get("/history", view="preceding")).json()["messages"]
        self.assertEqual([m["content"] for m in history], ["很久以前的历史消息"])
        self.assertNotIn("从桌宠发来的消息", [m["content"] for m in history])

        # Transient silent proactive turn writes NOTHING to workbench.
        before_count = len(wb_events)
        self.engine.stream_script = lambda payload: iter([
            {"type": "final", "payload": {"status": "ok", "_deliberate_silence": True, "speech": "", "speech_segments": []}}
        ])
        silent_resp = await self.client.post(
            "/api/bots/one/think",
            json={
                **self.identity,
                "message": "[proactive check]",
                "transient_user_message": True,
                "turn_kind": "desktop_pet_proactive",
            },
            headers=self.headers,
        )
        self.assertEqual(silent_resp.status_code, 200)
        self.assertEqual(len((await self.wb_get("/events")).json()["events"]), before_count)

        # Transient proactive turn that actually speaks writes run_start + final, NO input.
        self.engine.stream_script = lambda payload: iter([
            {"type": "final", "payload": {"status": "ok", "speech": "记得喝水哦。", "speech_segments": ["记得喝水哦。"]}}
        ])
        proactive_resp = await self.client.post(
            "/api/bots/one/think",
            json={
                **self.identity,
                "message": "[proactive check]",
                "transient_user_message": True,
                "turn_kind": "desktop_pet_proactive",
            },
            headers=self.headers,
        )
        self.assertEqual(proactive_resp.status_code, 200)
        after_events = (await self.wb_get("/events")).json()["events"][before_count:]
        self.assertEqual([ev["type"] for ev in after_events], ["run_start", "final"])
        self.assertEqual(after_events[-1]["data"]["text"], "记得喝水哦。")

        # /think_once also syncs input -> run_start -> tools -> final cleanly.
        self.engine.stream_script = None
        before_once = len((await self.wb_get("/events")).json()["events"])
        once_resp = await self.client.post(
            "/api/bots/one/think_once",
            json={**self.identity, "message": "单次请求", "source_message_id": "once-msg-1"},
            headers=self.headers,
        )
        self.assertEqual(once_resp.status_code, 200)
        once_events = (await self.wb_get("/events")).json()["events"][before_once:]
        once_types = [ev["type"] for ev in once_events]
        self.assertEqual(once_types.count("input"), 1)
        self.assertEqual(once_types.count("run_start"), 1)
        self.assertEqual(once_types.count("tool_start"), 1)
        self.assertEqual(once_types.count("tool_result"), 1)
        self.assertEqual(once_types.count("final"), 1)

    async def test_queued_desktop_work_fans_out_to_both_workbench_and_pet_after_workbench_opened(self):
        # Open workbench first to opt this scope into durable agent_view_preferences ("").
        listed = await self.wb_get("/sessions")
        self.assertEqual(listed.status_code, 200)

        # Hold an active turn so a second /think gets 202 turn_queued and runs via _handle_queued_desktop_work.
        self.engine.release.clear()
        first_task = asyncio.create_task(
            self.client.post(
                "/api/bots/one/think",
                json={**self.identity, "message": "第一条阻塞", "source_message_id": "busy-1"},
                headers=self.headers,
            )
        )
        await self.wait_for(self.engine.started.is_set)

        # Also test /think/steer while busy -> recorded as input with its own item_id.
        steer_resp = await self.client.post(
            "/api/bots/one/think/steer",
            json={**self.identity, "message": "顺便帮我看看", "source_message_id": "steer-1"},
            headers=self.headers,
        )
        self.assertEqual(steer_resp.status_code, 202, steer_resp.text)

        # Release first turn cleanly.
        self.engine.release.set()
        first_resp = await first_task
        self.assertEqual(first_resp.status_code, 200)
        session_key = "\0".join(("owner", "desktop"))
        await self.wait_for(lambda: not self.engine.turn_coordinator.is_busy("owner", "desktop"))

        # Enqueue a queued desktop_pet turn (e.g. background/initiative/queued work) after workbench is opened.
        self.delivered_frames.clear()
        queued = await self.queue.enqueue(
            session_key=session_key,
            profile_user_id="owner",
            session_id="desktop",
            kind="turn",
            payload={"turn_payload": {**self.identity, "message": "排队里的第二条", "source_message_id": "queued-2"}},
            source="desktop_pet",
            source_event_id="queued-2",
            schedule=True,
        )
        self.assertTrue(queued["ok"], queued)
        queued_id = queued["item_id"]
        await self.wait_for(lambda: self.inbox.get(queued_id).status == "committed")

        wb_events = (await self.wb_get("/events")).json()["events"]
        input_ids = [ev["data"].get("message_id") for ev in wb_events if ev["type"] == "input"]
        self.assertIn("busy-1", input_ids)
        self.assertIn("steer-1", input_ids)
        # First turn + queued-2 both produced run_start and finals in workbench!
        self.assertGreaterEqual(sum(ev["type"] == "final" for ev in wb_events), 2)
        self.assertTrue(any(ev["run_id"] == queued_id and ev["type"] == "final" for ev in wb_events))

        # Desktop pet ALSO received the queued turn's full mirrored envelope sequence(s),
        # each stream_id strictly 0..N starting with stream_start and ending with final + stream_end!
        envelopes = [frame["_desktop_turn_event"] for frame in self.delivered_frames if "_desktop_turn_event" in frame]
        self.assertGreaterEqual(len(envelopes), 3, self.delivered_frames)
        by_stream: dict[str, list[dict]] = {}
        for env in envelopes:
            by_stream.setdefault(env["stream_id"], []).append(env)
        for stream_envs in by_stream.values():
            self.assertEqual([env["sequence"] for env in stream_envs], list(range(len(stream_envs))))
            flat_types = [ev["type"] for env in stream_envs for ev in env["events"]]
            self.assertEqual(flat_types[0], "stream_start")
            self.assertEqual(flat_types[-2:], ["final", "stream_end"])

        # Offline desktop pet after workbench opened: queued desktop work still commits cleanly to workbench!
        self.desktop_online = False
        self.delivered_frames.clear()
        offline_q = await self.queue.enqueue(
            session_key=session_key,
            profile_user_id="owner",
            session_id="desktop",
            kind="turn",
            payload={"turn_payload": {**self.identity, "message": "离线排队消息", "source_message_id": "queued-offline"}},
            source="desktop_pet",
            source_event_id="queued-offline",
            schedule=True,
        )
        offline_id = offline_q["item_id"]
        await self.wait_for(lambda: self.inbox.get(offline_id).status == "committed")
        self.assertEqual(self.delivered_frames, [])
        wb_events = (await self.wb_get("/events")).json()["events"]
        self.assertTrue(any(ev["run_id"] == offline_id and ev["type"] == "final" for ev in wb_events))


if __name__ == "__main__":
    unittest.main()
