"""Tests for room_wakes outbox, serial/parallel desktop wakes, QQ fail-closed isolation, settlement, and recovery."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.channels.desktop.workbench.sessions import WorkbenchScope
from companion_v01.collaboration.models import CollaborationError, Principal, room_wake_final_text
from companion_v01.collaboration.service import CollaborationService
from companion_v01.collaboration.wakes import WAKE_SOURCE
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.agent.contracts import AgentSessionConfig, AgentSessionScope
from companion_v01.agent.subagents.inputs import session_payload
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.rooms import AgentRoomToolHandler
from companion_v01.agent.subagents.contracts import SubagentProviderCapabilities, SubagentStartRequest
from companion_v01.agent.subagents.providers import validate_subagent_request
from companion_v01.jobs.contracts import HostJob, HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.model_runtime.contracts import ModelBundle, ModelExecutionTarget
from companion_v01.store.core import MemoryStore


class RoomWakeFinalTests(unittest.TestCase):
    def test_only_natural_nonempty_final_can_be_projected(self):
        for frame in ({}, {"speech": " \n"}, {"_tool_finished_turn": True},
                      {"speech": "not a final", "_tool_finished_turn": True},
                      {"speech": "failed", "_transient_final_failure": True},
                      {"speech": "stopped", "status": "stopped"},
                      {"speech": "note", "_notification_suppressed": True}):
            with self.subTest(frame=frame):
                self.assertEqual(room_wake_final_text(frame), "")
        self.assertEqual(room_wake_final_text({"speech": " 两行\n原文。 "}), " 两行\n原文。 ")


class _FakeSubagentRuntime:
    """Deterministic subagent runtime double that records exact submit kwargs and supports manual completion."""

    def __init__(self, job_store: HostJobStore) -> None:
        self.store = job_store
        self.submissions: list[dict] = []
        self._observers: list = []
        self._counter = 0

    def bind_terminal_observer(self, callback) -> None:
        if callback not in self._observers:
            self._observers.append(callback)

    def bind_recovery_observer(self, callback) -> None:
        self.recovery_observer = callback

    def bound_working_directory(self, job: HostJob) -> str:
        return str((job.payload or {}).get("working_directory") or ".")

    def submit(self, **kwargs) -> dict:
        self.submissions.append(dict(kwargs))
        owner = kwargs["owner"]
        reason = validate_subagent_request(
            SubagentStartRequest(
                task=kwargs["task"], child_session_id=kwargs["agent_id"],
                parent_profile_user_id=owner.profile_user_id, parent_session_id=owner.session_id,
                label=kwargs["label"], working_directory=kwargs["working_directory"],
                allowed_tools=kwargs["allowed_tools"], model=kwargs["model"],
                reasoning_effort=kwargs["reasoning_effort"], execution_context=kwargs["execution_context"],
            ),
            capabilities=SubagentProviderCapabilities(tool_filter=True, workspace=True),
        )
        if reason:
            return {"ok": False, "reason": reason}
        self._counter += 1
        agent_id = kwargs["agent_id"]
        created = self.store.create(
            owner=owner,
            capability_source="subagent_session",
            capability_id="subagent",
            idempotency_key=kwargs["idempotency_key"],
            argument_fingerprint=kwargs["idempotency_key"],
            payload={
                "child_session_id": agent_id,
                "label": kwargs["label"],
                "working_directory": kwargs["working_directory"],
                "completion_mode": kwargs.get("completion_mode", "agent"),
                "reply_delivery": dict(kwargs.get("reply_delivery") or {}),
                "input_record": dict(kwargs.get("input_record") or {}),
            },
            character_pack_id=kwargs["character_pack_id"],
            channel=kwargs["channel"],
            delivery_target="",
            completion_mode=kwargs.get("completion_mode", "silent"),
            memory_mode="current_turn",
        )
        assert created["ok"], created
        job_id = created["job_id"]
        claimed = self.store.claim(job_id, worker_id="test_worker")
        assert claimed["ok"], claimed
        return {"ok": True, "status": "accepted", "job_id": job_id, "job_status": "running",
                "claim_token": claimed["claim_token"]}

    def finish(self, job_id: str, owner: HostJobOwner, *, status: str = "succeeded") -> HostJob:
        current = self.store.get(job_id, owner=owner)
        assert current is not None
        token = current.claim_token or ""
        if status == "succeeded":
            self.store.succeed(job_id, claim_token=token, result={"ok": True})
        elif status == "failed":
            self.store.fail(job_id, claim_token=token, error="simulated_failure", retryable=False)
        elif status == "cancelled":
            self.store.cancel(job_id, owner=owner, reason="cancelled")
        job = self.store.get(job_id, owner=owner)
        assert job is not None
        for obs in list(self._observers):
            obs(job)
        return job


class _FakeQQGatewaySpy:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def send_private(self, *args, **kwargs):
        self.sent.append({"kind": "private", "args": args, "kwargs": kwargs})

    def send_group(self, *args, **kwargs):
        self.sent.append({"kind": "group", "args": args, "kwargs": kwargs})


class _WakeTestEngine:
    def __init__(self, base_dir: Path, *, shared_private: bool = False) -> None:
        self.base_dir = base_dir
        self.store = MemoryStore(base_dir)
        self.job_store = HostJobStore(self.store.db_path)
        self.subagent_runtime = _FakeSubagentRuntime(self.job_store)
        self.host_subagent_jobs = self.subagent_runtime
        self.refs = ConversationReferenceAuthority(base_dir / "conv_ref.key", instance_id="bot-1")
        self.inbox = SessionInboxStore(self.store.db_path)
        self.queue = DurableSessionWorkQueue(self.inbox)
        self.turn_coordinator = TurnCoordinator()
        self.owner_private_policy = OwnerPrivateSessionPolicy(
            store=self.store,
            references=self.refs,
            manager=None,
            enabled=shared_private,
            master_qq="10001" if shared_private else "",
        )
        self.qq_gateway = _FakeQQGatewaySpy()
        self.desktop_events: list[dict] = []
        def _deliver_desktop(evt):
            self.desktop_events.append(evt)
            return True
        self.desktop_workbench = DesktopWorkbench(engine=self, queue=self.queue, references=self.refs,
            turn_requests=None, desktop_event_delivery=_deliver_desktop, desktop_event_available=lambda: True)
        dummy_target = ModelExecutionTarget(
            role="chat",
            model="test-model",
            reason="test",
            bundle=ModelBundle(
                client=type("Cli", (), {"base_url": "http://127.0.0.1:1/v1", "_akane_protocol": "openai_chat"})(),
                model="test-model",
            ),
        )
        dummy_settings = type("Settings", (), {
            "llm_thinking_mode": "default",
            "llm_reasoning_effort": "medium",
            "llm_chat_max_output_tokens": 0,
            "llm_request_timeout": 60.0,
            "subagent": type("Sub", (), {
                "mode": "inherit",
                "thinking_mode": "default",
                "reasoning_effort": "medium",
                "max_output_tokens": 0,
                "timeout_seconds": 60.0,
            })(),
        })()
        self.llm = type("LLM", (), {
            "_settings_view": lambda _self: dummy_settings,
            "_configured_reasoning_effort": lambda _self, _bundle: "medium",
            "resolve_turn_execution_target": lambda _self, **_kw: dummy_target,
            "chat_supports_native_tools": lambda _self, execution_target=None: True,
        })()
        self.collaboration = CollaborationService(
            self.store.db_path,
            bot_id="bot-1",
            engine=self,
            store=self.store.collaboration_store,
            reference_resolver=self.refs.resolve,
        )
        self.collaboration.bind_runtime(
            session_work_queue=self.queue,
            session_inbox_store=self.inbox,
            host_subagent_jobs=self.subagent_runtime,
            job_store=self.job_store,
            conversation_refs=self.refs,
            turn_coordinator=self.turn_coordinator,
        )
        self.role_turns: list[dict] = []
        self.role_turn_behavior = lambda payload: {"speech": "", "status": "ok"}

    def _resolve_client_protocol_context(self, payload):
        mode = ClientMode(payload.get("client_mode") or "desktop_pet")
        return ClientProtocolContext(effective_mode=mode, requested_mode=mode)

    def _resolve_payload_character_pack_id(self, payload):
        return payload["character_pack_id"]

    def _resolve_turn_speaker_identity(self, _client, character):
        return {"assistant_name": "塞西莉亚" if character == "cecilia" else character}

    def _resolve_capability_selection(self, **_kwargs):
        return type("Sel", (), {"tool_names": ("agent_room", "agent_message"), "execution_allowlist": None})()

    def process_turn(self, payload: dict) -> dict:
        self.role_turns.append(dict(payload))
        return self.role_turn_behavior(payload)


def _seed_subagent(job_store: HostJobStore, agent_id: str, label: str, *, delivery_target: str = "") -> None:
    res = job_store.create(
        owner=HostJobOwner("master", "desk-1"),
        capability_source="subagent_session",
        capability_id="register_subagent",
        idempotency_key=f"seed:{agent_id}",
        argument_fingerprint=agent_id,
        payload={
            "child_session_id": agent_id,
            "label": label,
            "working_directory": ".",
            "reply_delivery": {"channel": "qq", "recipient": "user:99999"} if delivery_target else {},
        },
        character_pack_id="cecilia",
        channel="desktop_pet",
        delivery_target=delivery_target,
        completion_mode="silent",
        memory_mode="current_turn",
    )
    assert res["ok"], res
    job_id = res["job_id"]
    claimed = job_store.claim(job_id, worker_id="seed")
    assert claimed["ok"], claimed
    job_store.succeed(job_id, claim_token=claimed["claim_token"], result={"ok": True})


class CollaborationWakesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = _WakeTestEngine(Path(self.tmp.name))
        self.human = Principal("bot-1", "master", "desk-1", "cecilia", "human")
        self.role = Principal("bot-1", "master", "desk-1", "cecilia", "parent_model")
        self.agent_a = "subagent_" + "a" * 32
        self.agent_b = "subagent_" + "b" * 32
        self.agent_c = "subagent_" + "c" * 32
        _seed_subagent(self.engine.job_store, self.agent_a, "助手A", delivery_target="qq:user:99999")
        _seed_subagent(self.engine.job_store, self.agent_b, "助手B")
        _seed_subagent(self.engine.job_store, self.agent_c, "助手C")
        self.principal_a = Principal("bot-1", "master", "desk-1", "cecilia", self.agent_a)
        self.principal_b = Principal("bot-1", "master", "desk-1", "cecilia", self.agent_b)
        self.owner = HostJobOwner("master", "desk-1")
        self.engine.collaboration.wakes.bind_loop(asyncio.get_running_loop())

    async def asyncTearDown(self) -> None:
        self.engine.collaboration.wakes.stop()
        await self.engine.queue.close()
        self.tmp.cleanup()

    def _create_room(self, participants=None):
        participants = participants if participants is not None else ["parent_model", self.agent_a, self.agent_b, self.agent_c]
        created = self.engine.collaboration.create_room(
            self.human, request_id=f"create-{len(participants)}-{id(participants)}",
            title="多人协作间", participants=participants,
        )
        room_id = created["room_id"]
        members = {m["participant_ref"]: m["membership_id"]
                   for m in self.engine.collaboration.get_room(self.human, room_id)["members"]}
        return room_id, members

    async def test_mention_parallel_wake_subagent_no_qq_leak_and_posted_vs_no_post(self):
        room_id, members = self._create_room()
        # Ordinary message without mentions creates ZERO wakes.
        plain = self.engine.collaboration.post_message(self.human, room_id, request_id="plain", body="仅记录不点名", wake_policy="sync")
        self.assertEqual(plain["wakes"], [])
        self.assertEqual(self.engine.collaboration.list_wakes(self.human, room_id)["wakes"], [])

        # Mention agent_a (which had stale QQ reply_delivery on prior job!), agent_b, and self (human).
        posted = self.engine.collaboration.post_message(
            self.human, room_id, request_id="mention-ab", body="请A和B各自检查",
            mentions=[members[self.agent_a], members[self.agent_b], members["human"]],
        )
        statuses = {w["membership_id"]: w["status"] for w in posted["wakes"]}
        self.assertEqual(statuses[members[self.agent_a]], "pending")
        self.assertEqual(statuses[members[self.agent_b]], "pending")
        self.assertEqual(statuses[members["human"]], "skipped_self")

        # When agent_a mentions human, human gets not_requested (never wakes a model).
        a_mentions_human = self.engine.collaboration.post_message(
            self.principal_a, room_id, request_id="a-ping-human", body="请主人看看",
            mentions=[members["human"]],
        )
        self.assertEqual(a_mentions_human["wakes"][0]["status"], "not_requested")

        dispatched = await self.engine.collaboration.wakes.dispatch_due_async()
        self.assertEqual(dispatched, 2)
        self.assertEqual(len(self.engine.subagent_runtime.submissions), 2)

        sub_a = next(s for s in self.engine.subagent_runtime.submissions if s["agent_id"] == self.agent_a)
        # Strict desktop-only, silent completion, NEVER inherits prior QQ reply_delivery!
        self.assertEqual(sub_a["channel"], "desktop_pet")
        self.assertEqual(sub_a["completion_mode"], "silent")
        self.assertEqual(sub_a["reply_delivery"], {})
        self.assertTrue(sub_a["separate_turn"])
        self.assertEqual(sub_a["input_record"]["_agent_event"]["event_type"], "room.wake")
        self.assertIn('room1', sub_a['task'])
        self.assertNotIn(room_id, sub_a['task'])
        self.assertIn('在消息 #', sub_a['task'])
        rendered = sub_a['input_record']['_agent_event']['data']
        self.assertEqual(rendered['room_id'], 'room1')
        self.assertIn('message_seq', rendered)
        self.assertNotIn('membership_id', rendered)
        self.assertNotIn("_collaboration_no_qq", sub_a["input_record"])
        origin = self.engine.refs.resolve(sub_a["conversation_ref"])
        self.assertEqual(origin["channel"], "desktop_pet")

        # Agent B finishes without calling post -> settles as no_post (ordinary reply NOT auto-posted!).
        with self.engine.store.collaboration_store.read() as conn:
            job_map = {
                r["membership_id"]: r["job_or_item_id"]
                for r in conn.execute("SELECT membership_id, job_or_item_id FROM room_wakes WHERE room_id=?", (room_id,)).fetchall()
            }
        run_id = job_map[members[self.agent_a]]
        req = SubagentStartRequest(sub_a["task"], self.agent_a, "master", "desk-1", run_id=run_id,
                                   **{k: sub_a[k] for k in ("input_record", "execution_context", "conversation_ref",
                                                            "sender_kind", "sender_id", "message_id")})
        scope = AgentSessionScope(self.agent_a, "A", "master", "desk-1", "cecilia", sub_a["conversation_ref"], run_id=run_id)
        config = AgentSessionConfig(scope, None, None, "")
        ctx = ToolExecutionContext("master", "desk-1", 0, {}, client_mode="desktop_pet", agent_session=scope,
                                   request_context=session_payload(req, config))
        tool = AgentRoomToolHandler(engine=self.engine)
        call = {"type": "agent_room", "action": "post", "body": "A已检查完毕"}
        forged = replace(ctx, request_context=session_payload(replace(req, sender_kind="human"), config))
        self.assertEqual(tool.execute(call=call, context=forged).capability_result.reason, "room_target_required")
        result = tool.execute(call=call, context=ctx)
        self.assertEqual(result.capability_result.value["room_id"], "room1")
        self.engine.subagent_runtime.finish(run_id, self.owner, status="succeeded")
        self.assertEqual(tool.execute(call=call, context=ctx).capability_result.reason, "room_wake_binding_expired")
        self.engine.subagent_runtime.finish(job_map[members[self.agent_b]], self.owner, status="succeeded")

        settled = {w["membership_id"]: (w["state"], w["reason"])
                   for w in self.engine.collaboration.list_wakes(self.human, room_id)["wakes"]}
        self.assertEqual(settled[members[self.agent_a]], ("settled", "posted"))
        self.assertEqual(settled[members[self.agent_b]], ("settled", "no_post"))
        self.assertEqual(self.engine.qq_gateway.sent, [])

    async def test_serial_wake_chain_progression_and_predecessor_failure_cascade(self):
        room_id, members = self._create_room()
        # Non-manager member cannot issue wake
        with self.assertRaises(CollaborationError) as err:
            self.engine.collaboration.wake_members(
                self.principal_a, room_id, request_id="unauth-wake",
                membership_ids=[members[self.agent_b]], order="serial",
            )
        self.assertEqual((err.exception.status_code, err.exception.reason), (403, "room_management_forbidden"))

        # Serial chain: A -> B -> C
        wake = self.engine.collaboration.wake_members(
            self.human, room_id, request_id="serial-abc",
            membership_ids=[members[self.agent_a], members[self.agent_b], members[self.agent_c]],
            order="serial", body="请按顺序依次审阅",
        )
        w_a, w_b, w_c = wake["wakes"]
        self.assertIsNone(w_a.get("depends_on_wake_id"))
        self.assertEqual(w_b["depends_on_wake_id"], w_a["wake_id"])
        self.assertEqual(w_c["depends_on_wake_id"], w_b["wake_id"])

        # Step 1: ONLY A dispatches while B and C wait!
        self.assertEqual(await self.engine.collaboration.wakes.dispatch_due_async(), 1)
        self.assertEqual([s["agent_id"] for s in self.engine.subagent_runtime.submissions], [self.agent_a])
        notice = self.engine.subagent_runtime.submissions[0]['task']
        self.assertIn('主持通知', notice)
        self.assertNotIn(f"#{wake['seq']}", notice)
        self.assertNotIn('message_seq', self.engine.subagent_runtime.submissions[0]['input_record']['_agent_event']['data'])

        # A posts & succeeds -> B automatically becomes ready and dispatches!
        self.engine.collaboration.post_message(self.principal_a, room_id, request_id="a-ok", body="A审阅通过")
        with self.engine.store.collaboration_store.read() as conn:
            job_a = conn.execute("SELECT job_or_item_id FROM room_wakes WHERE intent_id=?", (w_a["wake_id"],)).fetchone()[0]
        self.engine.subagent_runtime.finish(job_a, self.owner, status="succeeded")
        await self.engine.collaboration.wakes.wait_nudge_idle()
        await self.engine.collaboration.wakes.dispatch_due_async()
        self.assertEqual([s["agent_id"] for s in self.engine.subagent_runtime.submissions], [self.agent_a, self.agent_b])

        # B FAILS -> C is skipped/cancelled with reason='predecessor_failed'!
        with self.engine.store.collaboration_store.read() as conn:
            job_b = conn.execute("SELECT job_or_item_id FROM room_wakes WHERE intent_id=?", (w_b["wake_id"],)).fetchone()[0]
        self.engine.subagent_runtime.finish(job_b, self.owner, status="failed")
        await self.engine.collaboration.wakes.wait_nudge_idle()
        await self.engine.collaboration.wakes.dispatch_due_async()

        final = {w["wake_id"]: (w["state"], w["reason"])
                 for w in self.engine.collaboration.list_wakes(self.human, room_id)["wakes"]}
        self.assertEqual(final[w_a["wake_id"]], ("settled", "posted"))
        self.assertEqual(final[w_b["wake_id"]], ("rejected", "turn_failed"))
        self.assertEqual(final[w_c["wake_id"]], ("cancelled", "predecessor_failed"))
        # C was NEVER admitted!
        self.assertEqual(len(self.engine.subagent_runtime.submissions), 2)

    async def test_no_auto_relay_step_ceiling_and_skipped_self(self):
        room_id, members = self._create_room(participants=[self.agent_a, self.agent_b])
        # 6-hop relay A -> B -> A -> B -> A -> B -> A (no artificial hop cap!)
        for hop in range(6):
            sender = self.principal_a if hop % 2 == 0 else self.principal_b
            target_id = members[self.agent_b] if hop % 2 == 0 else members[self.agent_a]
            self_id = members[self.agent_a] if hop % 2 == 0 else members[self.agent_b]
            res = self.engine.collaboration.post_message(
                sender, room_id, request_id=f"hop-{hop}", body=f"第{hop}棒接力",
                mentions=[target_id, self_id],
            )
            by_member = {w["membership_id"]: w for w in res["wakes"]}
            self.assertEqual(by_member[target_id]["status"], "pending")
            self.assertEqual(by_member[self_id]["status"], "skipped_self")
            self.assertEqual(await self.engine.collaboration.wakes.dispatch_due_async(), 1)
            with self.engine.store.collaboration_store.read() as conn:
                job_id = conn.execute("SELECT job_or_item_id FROM room_wakes WHERE intent_id=?",
                                      (by_member[target_id]["wake_id"],)).fetchone()[0]
            self.engine.subagent_runtime.finish(job_id, self.owner, status="succeeded")
        self.assertEqual(len(self.engine.subagent_runtime.submissions), 6)

    async def test_role_wake_runs_on_main_memcore_and_never_leaks_to_qq_even_when_shared(self):
        shared_dir = Path(self.tmp.name) / "shared_role"
        engine = _WakeTestEngine(shared_dir, shared_private=True)
        engine.collaboration.wakes.bind_loop(asyncio.get_running_loop())
        try:
            human = Principal("bot-1", "master", "desk-1", "cecilia", "human")
            role = Principal("bot-1", "master", "desk-1", "cecilia", "parent_model")
            room_id = engine.collaboration.create_room(
                human, request_id="c-role", title="圣女议事厅", participants=["parent_model"],
            )["room_id"]
            members = {m["participant_ref"]: m["membership_id"]
                       for m in engine.collaboration.get_room(human, room_id)["members"]}

            # Case 1: Cecilia explicitly calls post + silent finish_turn (speech="") -> settled(posted), no desktop bubble, ZERO QQ!
            def role_posts_silently(payload):
                engine.collaboration.post_message(role, room_id, request_id="cecilia-post", body="塞西莉亚的正式发言")
                return {"speech": "", "status": "ok"}

            engine.role_turn_behavior = role_posts_silently
            async def wait_queue_idle():
                deadline = asyncio.get_running_loop().time() + 5.0
                while asyncio.get_running_loop().time() < deadline:
                    if not engine.queue.has_work("master\0master") and not engine.queue.has_work("master\0desk-1"):
                        return
                    await asyncio.sleep(0.02)
                raise TimeoutError("queue did not drain")

            post1 = engine.collaboration.post_message(
                human, room_id, request_id="ping-cecilia-1", body="塞西莉亚请看看", mentions=[members["parent_model"]],
            )
            await engine.collaboration.wakes.dispatch_due_async()
            await wait_queue_idle()

            wakes1 = engine.collaboration.list_wakes(human, room_id)["wakes"]
            self.assertEqual((wakes1[0]["state"], wakes1[0]["reason"]), ("settled", "posted"))
            self.assertEqual(len(engine.role_turns), 1)
            turn1 = engine.role_turns[0]
            self.assertEqual(turn1["client_mode"], "desktop_pet")
            self.assertEqual(turn1["channel"], "desktop")
            self.assertNotIn("_collaboration_no_qq", turn1)
            self.assertNotIn("qq_delivery_context", turn1)
            self.assertNotIn("_memory_qq_ref", turn1)
            # Runs on her real shared main desktop MemCore memory (owner_private_shared=True)!
            resolved = engine.owner_private_policy.resolve(turn1, character="cecilia")
            self.assertTrue(resolved.shared)
            # Silent finish_turn -> no desktop speech mirror, ZERO QQ sends!
            self.assertEqual(engine.desktop_events, [])
            self.assertEqual(engine.qq_gateway.sent, [])

            scope = WorkbenchScope("master", "desk-1", "cecilia", "")
            def finals(scope):
                store = HostJobStore(engine.store.db_path)
                return [row for row in store.agent_view_events(**scope.view_coordinates())["events"]
                        if row["type"] == "final"]
            self.assertEqual(finals(scope), [])

            # Case 2: Cecilia replies in desktop without calling agent_room(post) -> desktop mirror allowed, settled(no_post), NOT auto-posted to room, ZERO QQ!
            engine.role_turn_behavior = lambda _p: {"speech": "嗯，我看到了！", "status": "ok"}
            engine.collaboration.post_message(
                human, room_id, request_id="ping-cecilia-2", body="再确认一下", mentions=[members["parent_model"]],
            )
            await engine.collaboration.wakes.dispatch_due_async()
            await wait_queue_idle()

            wakes2 = engine.collaboration.list_wakes(human, room_id)["wakes"]
            self.assertEqual((wakes2[1]["state"], wakes2[1]["reason"]), ("settled", "no_post"))
            self.assertEqual(len(engine.desktop_events), 1)
            self.assertEqual(engine.qq_gateway.sent, [])
            saved, = finals(scope)
            self.assertEqual(saved["data"], {"text": "嗯，我看到了！", "status": "completed"})
            self.assertTrue(saved["run_id"].startswith("inbox_"))
            engine.desktop_workbench.record_room_wake_final(scope, "", saved["run_id"], "嗯，我看到了！")
            self.assertEqual(finals(scope), [saved])
            self.assertEqual(finals(WorkbenchScope("master", "master", "cecilia", "")), [])
            # Ordinary reply was NOT hijacked into room messages!
            msg_bodies = [e["body"] for e in engine.collaboration.read_messages(human, room_id)["events"] if e["kind"] == "message"]
            self.assertNotIn("嗯，我看到了！", msg_bodies)
        finally:
            engine.collaboration.wakes.stop()
            await engine.queue.close()

    async def test_role_wake_tool_defaults_to_host_room_but_explicit_room_wins(self):
        service = self.engine.collaboration
        room, members = self._create_room(["parent_model"])
        other = service.create_room(self.human, request_id="other", title="多人协作间", participants=["parent_model"])["room_id"]
        results = []
        def role_posts(payload):
            ctx = ToolExecutionContext("master", "desk-1", 0, {}, client_mode="desktop_pet", character_pack_id="cecilia",
                                       request_context=payload)
            tool = AgentRoomToolHandler(engine=self.engine)
            for args in ({"room_id": "room2", "body": "explicit"}, {"body": "implicit"}):
                results.append(tool.execute(call={"type": "agent_room", "action": "post", **args}, context=ctx))
            return {"speech": "", "status": "ok"}
        self.engine.role_turn_behavior = role_posts
        service.post_message(self.human, room, request_id="wake", body="room2", mentions=[members["parent_model"]])
        await service.wakes.dispatch_due_async()
        for _ in range(250):
            if service.list_wakes(self.human, room)["wakes"][0]["state"] == "settled":
                break
            await asyncio.sleep(.02)
        self.assertEqual([r.capability_result.value["room_id"] for r in results], ["room2", "room1"])
        self.assertEqual(service.read_messages(self.human, other)["events"][-1]["body"], "explicit")
        self.assertEqual(service.read_messages(self.human, room)["events"][-1]["body"], "implicit")
        self.assertEqual(service.list_wakes(self.human, room)["wakes"][0]["reason"], "posted")

    async def test_restart_recovery_reclaims_orphaned_claims_and_ignores_plain_events(self):
        # Stop live nudge before simulating a crash mid-claim, then restart & recover!
        self.engine.collaboration.wakes.stop()
        room_id, members = self._create_room(participants=[self.agent_a, self.agent_b])
        # Ordinary message + invite/announcement produce ZERO wakes even after restart!
        self.engine.collaboration.post_message(self.human, room_id, request_id="plain-1", body="普通消息", wake_policy="sync")
        # Mention A, then simulate crash while state='claimed' and job_or_item_id IS NULL!
        res = self.engine.collaboration.post_message(
            self.human, room_id, request_id="mention-a", body="请A接手", mentions=[members[self.agent_a]],
        )
        wake_id = res["wakes"][0]["wake_id"]
        with self.engine.store.collaboration_store.write() as conn:
            conn.execute(
                "UPDATE room_wakes SET state='claimed', claimed_by='dead_worker', claim_until=9999999999999 "
                "WHERE intent_id=?",
                (wake_id,),
            )
        # Restart process loop & recover -> resets orphaned claim and dispatches exactly once!
        self.engine.collaboration.wakes.bind_loop(asyncio.get_running_loop())
        summary = await self.engine.collaboration.wakes.recover()
        self.assertEqual(summary["reconciled"], 1)
        self.assertEqual(summary["dispatched"], 1)
        self.assertEqual(len(self.engine.subagent_runtime.submissions), 1)
        self.assertEqual(self.engine.subagent_runtime.submissions[0]["agent_id"], self.agent_a)

    async def test_real_jobs_concurrent_post_admission_controls_and_replay(self):
        from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
        from tests.test_host_subagent_jobs import _HoldingBackgroundTasks, _providers

        engine, service = self.engine, self.engine.collaboration
        tasks = _HoldingBackgroundTasks()
        jobs = HostSubagentJobRuntime(store=engine.job_store, background_tasks=tasks,
            providers=_providers(lambda *_a, **_k: None), provider_name='in_process')
        service.wakes.bind_runtime(host_subagent_jobs=jobs)
        service.wakes.bind_loop(None)  # Explicitly interleave separate dispatcher calls.
        room, members = self._create_room([self.agent_a])
        def post(key):
            return service.post_message(self.human, room, request_id=key, body=key)['wakes'][0]['wake_id']
        def result(wake):
            with engine.store.collaboration_store.read() as conn:
                return tuple(conn.execute('SELECT state, reason, job_or_item_id FROM room_wakes WHERE intent_id=?',
                                          (wake,)).fetchone())
        first, second = post('one'), post('two')
        candidates = service.wakes._claim_ready_batch()
        # A worker stalled during route resolution must not create an orphan
        # after the same intent has been reclaimed with a different lease.
        await service.wakes._admit_claimed({**candidates[0], 'claim_owner': 'expired'})
        self.assertEqual(tasks.calls, [])
        self.assertEqual(result(first), ('claimed', '', None))
        # Independent runtime locks sharing the same database: only the write
        # transaction, not a local idle probe, can exclude the other admission.
        from companion_v01.collaboration.wakes import RoomWakeDispatcher
        peer = RoomWakeDispatcher(service)
        peer_jobs = HostSubagentJobRuntime(store=HostJobStore(engine.store.db_path), background_tasks=tasks,
            providers=_providers(lambda *_a, **_k: None), provider_name='in_process')
        peer.bind_runtime(host_subagent_jobs=peer_jobs, job_store=peer_jobs.store, conversation_refs=engine.refs)
        await asyncio.gather(service.wakes._admit_claimed(candidates[0]), peer._admit_claimed(candidates[1]))
        admitted, skipped = sorted((first, second), key=lambda w: result(w)[0])
        self.assertEqual(result(admitted)[0], 'admitted')
        self.assertEqual(result(skipped), ('cancelled', 'target_busy', None))
        job_id = result(admitted)[2]
        created = jobs.store.get(job_id, owner=self.owner)
        self.assertIn('向全群发送了消息', created.payload['task'])
        self.assertNotIn('@', created.payload['task'])
        claim = jobs.store.claim(job_id, worker_id='held')
        self.assertTrue(claim['ok'])
        for control, expected in [(None, 'target_busy'), ('pause', 'target_stopped')]:
            if control:
                self.assertTrue(jobs.store.control(job_id, owner=self.owner, action=control, running_pause=True)['ok'])
            wake = post(expected)
            await service.wakes.dispatch_due_async()
            self.assertEqual(result(wake), ('cancelled', expected, None))
        self.assertTrue(jobs.store.control(job_id, owner=self.owner, action='resume', running_pause=True)['ok'])
        self.assertTrue(jobs.store.succeed(job_id, claim_token=claim['claim_token'])['ok'])
        natural = post('natural')
        await service.wakes.dispatch_due_async()
        next_id = result(natural)[2]
        self.assertTrue(jobs.store.request_cancel(next_id, owner=self.owner)['ok'])
        stopped = post('after-stop')
        await service.wakes.dispatch_due_async()
        self.assertEqual(result(stopped), ('cancelled', 'target_stopped', None))
        # Crash after durable admission but before outbox writeback: recover the
        # original (now cancelled) run, not a new one and not a busy rejection.
        with engine.store.collaboration_store.write() as conn:
            conn.execute("UPDATE room_wakes SET state='claimed', job_or_item_id=NULL WHERE intent_id=?", (natural,))
        await service.wakes.recover()
        self.assertEqual(result(natural), ('cancelled', 'turn_stopped', next_id))
        self.assertEqual(len(tasks.calls), 2)
        manager = service.wake_members(self.human, room, request_id='manager', membership_ids=[members[self.agent_a]])
        await service.wakes.dispatch_due_async()
        self.assertEqual(result(manager['wakes'][0]['wake_id'])[0], 'admitted')

    async def test_real_role_inbox_and_direct_controls(self):
        engine, service = self.engine, self.engine.collaboration
        service.wakes.bind_loop(None)
        room, members = self._create_room(['parent_model'])
        key = 'master\0desk-1'
        async def post(key):
            wake = service.post_message(self.human, room, request_id=key, body=key)['wakes'][0]['wake_id']
            await service.wakes.dispatch_due_async()
            return next(w for w in service.list_wakes(self.human, room)['wakes'] if w['wake_id']==wake)
        async def check_skip(key, reason):
            actual = await post(key)
            self.assertEqual((actual['state'], actual['reason']), ('cancelled', reason))
            self.assertIsNone(engine.inbox.item_by_source_event_id(WAKE_SOURCE, 'room-wake:'+actual['wake_id']))
        direct = engine.turn_coordinator
        async with direct.hold('master','desk-1') as token:
            await check_skip('running', 'target_busy')
            self.assertTrue(direct.control_token(token, 'pause')['ok'])
            await check_skip('paused', 'target_stopped')
            self.assertTrue(direct.request_stop_token(token))
        await check_skip('stopped', 'target_stopped')
        # Explicit turn after stop: real inbox admission is a new authority.
        payload = {'turn_payload': {'character_pack_id': 'cecilia'}}
        ordinary = await engine.queue.enqueue(session_key=key, profile_user_id='master', session_id='desk-1',
                kind='turn', source='desktop_pet', payload=payload, source_event_id='manual', schedule=False)
        await check_skip('queued', 'target_busy')
        claimed = engine.inbox.claim_next(key, worker_id='test')
        self.assertEqual(claimed['item'].item_id, ordinary['item_id'])
        self.assertTrue(engine.inbox.commit(ordinary['item_id'], claim_token=claimed['claim_token'])['ok'])
        wake = await post('natural')
        self.assertIn(wake['state'], ('admitted', 'observed', 'settled'))
        for _ in range(250):
            if not engine.queue.has_work(key):
                break
            await asyncio.sleep(.02)
        self.assertEqual(len(engine.role_turns), 1)
        self.assertIn('向全群发送了消息', engine.role_turns[0]['message'])

    async def test_role_claim_cannot_queue_behind_direct_turn_or_restart_past_stop(self):
        from unittest.mock import patch

        engine, service = self.engine, self.engine.collaboration
        service.wakes.bind_loop(None)
        room, _ = self._create_room(['parent_model'])
        key = 'master\0desk-1'
        real_enqueue = engine.queue.enqueue
        async def admit_only(**fields):
            return await real_enqueue(**{**fields, 'schedule': False})
        seen_post = service.post_message(self.human, room, request_id='seen', body='已在运行中的请求收到')
        candidate, = service.wakes._claim_ready_batch()
        with engine.store.collaboration_store.write() as conn:
            conn.execute('UPDATE room_memberships SET last_delivered_seq=? WHERE membership_id=?',
                         (seen_post['seq'], candidate['membership_id']))
        await service.wakes._admit_claimed(candidate)
        self.assertEqual(service.list_wakes(self.human, room)['wakes'][0]['reason'], 'already_delivered')
        self.assertIsNone(engine.inbox.item_by_source_event_id(WAKE_SOURCE, 'room-wake:'+candidate['intent_id']))
        for i, expected_reason in enumerate(('target_busy', 'target_stopped')):
            with patch.object(engine.queue, 'enqueue', new=admit_only):
                wake = service.post_message(self.human, room, request_id=f'pending-{i}', body='发给全群')['wakes'][0]
                await service.wakes.dispatch_due_async()
            item = engine.inbox.claim_next(key, worker_id='test')['item']
            async with engine.turn_coordinator.hold('master', 'desk-1') as token:
                if i == 0:
                    # Direct owner wins after DB admission but before runner.
                    await asyncio.wait_for(service.wakes._run_role_wake(key, [item]), timeout=2)
                else:
                    self.assertTrue(engine.turn_coordinator.request_stop_token(token))
            if i == 1:
                # Fresh runtime objects see the same execution fence after restart.
                service.wakes.bind_runtime(session_inbox_store=SessionInboxStore(engine.store.db_path),
                                           turn_coordinator=TurnCoordinator())
                await service.wakes._run_role_wake(key, [item])
            self.assertTrue(engine.inbox.commit(item.item_id, claim_token=item.claim_token)['ok'])
            seen = next(w for w in service.list_wakes(self.human, room)['wakes'] if w['wake_id'] == wake['wake_id'])
            self.assertEqual((seen['state'], seen['reason']), ('cancelled', expected_reason))
            self.assertEqual(engine.role_turns, [])


if __name__ == "__main__":
    unittest.main()
