"""The shared message contract between the main model and its child agents."""

from __future__ import annotations

import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
from companion_v01.agent.subagents.contracts import SubagentRunResult
from companion_v01.agent.subagents.providers import InProcessSubagentProvider, SubagentProviderRegistry
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.conversation.agent_messages import (
    AgentMessageRequest,
    AgentMessageScope,
    AgentMessageService,
    AgentReplySenders,
)
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.conversation.intents import HostTurnResult
from companion_v01.agent.controls.cancellation import cancellation_scope, current_cancellation_check
from tests.fixtures.program_capabilities import program_caller


OWNER = HostJobOwner("master", "qq_pri_10001")


class _MemcoreStub:
    def compaction_recovery_snapshot(self, *, profile_user_id, session_id, character_pack_id=""):
        return {"available": False, "state": "unavailable", "reason": "fixture_no_memory"}

    def bind_due_port(self, port):
        self.due_port = port

    def forget_subagent(self, agent_id, *, retry_source_ids=None):
        return {"ok": True, "status": "deleted", "deleted_count": 1}


class _Engine:
    def _get_project_workspace_service(self):
        return None

    """Only the surface the message service really calls in these tests."""

    def __init__(self, store: HostJobStore) -> None:
        from tests.test_subagent_engine import ScriptedModel
        self.llm = ScriptedModel()
        self.job_store = store
        self.tool_handlers = {}
        self.program_capabilities = program_caller(self)
        self.memcore_manager = _MemcoreStub()
        self.timeline_events = []
        self.agent_reply_senders = AgentReplySenders()

    def record_plugin_timeline_event(self, payload):
        self.timeline_events.append(dict(payload))
        return {"ok": True, "status": "recorded"}

    def _resolve_client_protocol_context(self, payload):
        from companion_v01.channels.modes import ModeProfileRegistry
        return ModeProfileRegistry().resolve_from_payload(payload)

    def _resolve_capability_selection(self, **kwargs):
        from tests.test_subagent_policy import SubagentPolicyTests
        return SubagentPolicyTests().selection(("project_inspect",))

    def _resolve_turn_speaker_identity(self, client_context, character_pack_id):
        return {"assistant_name": "塞西莉亚"}


def _providers(runner) -> SubagentProviderRegistry:
    providers = SubagentProviderRegistry()
    providers.register(InProcessSubagentProvider(runner))
    return providers


class _HoldingBackgroundTasks:
    def __init__(self) -> None:
        self.calls = []

    def submit(self, **kwargs):
        self.calls.append(dict(kwargs))
        return object()


class ParentAdmissionContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_parent_turn_does_not_inherit_child_cancellation(self):
        child_stopped = threading.Event()
        release_parent = asyncio.Event()
        parent_result = asyncio.get_running_loop().create_future()
        tasks = []

        async def parent_turn():
            check = current_cancellation_check()
            await release_parent.wait()
            parent_result.set_result(bool(check and check()))

        async def submit(intent):
            tasks.append(asyncio.create_task(parent_turn()))
            return HostTurnResult(True, "queued", item_id="independent-parent-turn")

        service = AgentMessageService(engine=None, subagent_jobs=None,
            turn_requests=SimpleNamespace(submit=submit))
        service.bind_loop(asyncio.get_running_loop())

        def from_child():
            with cancellation_scope(child_stopped.is_set):
                receipt = service.submit_host_turn(object())
                child_stopped.set()
                return receipt, current_cancellation_check()()

        receipt, caller_cancelled = await asyncio.to_thread(from_child)
        release_parent.set()
        parent_cancelled = await asyncio.wait_for(parent_result, timeout=2)
        await asyncio.gather(*tasks)
        self.assertTrue(receipt.ok)
        self.assertTrue(caller_cancelled)
        self.assertFalse(parent_cancelled, "A separately admitted parent turn inherited the child's stop check")


def _scope(**overrides) -> AgentMessageScope:
    values = dict(profile_user_id=OWNER.profile_user_id, session_id=OWNER.session_id,
                  character_pack_id="cecilia", channel="qq_text")
    values.update(overrides)
    return AgentMessageScope(**values)


class AgentMessageServiceTests(unittest.TestCase):
    def build(self, runner=None, *, deliver=True):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = HostJobStore(root / "jobs.db")
        self.engine = _Engine(self.store)
        self.background = BackgroundTaskRunner({"subagents": 1})
        self.addCleanup(self.background.close)
        self.runs = []

        def default_runner(request, *, cancelled):
            self.runs.append(request)
            return SubagentRunResult(status="succeeded", child_session_id=request.child_session_id,
                                     summary="Done: checked the source.", reply_text="Done: checked the source.")

        self.runtime = build_subagent_runtime(
            engine=self.engine, store=self.store, background_tasks=self.background,
            completion_publisher=None, completion_work=None,
            conversation_ref_issuer=lambda context: "parent-ref",
            turn_requests=None, inbox_store=None,
        )
        # The bound provider runner is chosen per test, not per Bot.
        self.runtime.providers = _providers(runner or default_runner)
        self.service: AgentMessageService = self.engine.agent_messages
        return self.service

    def create_child(self, *, chat_id="qq:10001", channel="qq_text", character="cecilia"):
        admitted = self.runtime.submit(
            owner=OWNER,
            task="First task.",
            label="开发伙伴",
            working_directory=str(Path.cwd()),
            allowed_tools=("project_inspect",),
            conversation_ref="parent-ref",
            character_pack_id=character,
            channel=channel,
            execution_context={"client_mode": channel, "actor_stable_id": chat_id},
            idempotency_key="spawn-1",
            tool_call_id="spawn-1",
        )
        self.assertTrue(admitted["ok"], admitted)
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=3.0))
        self.creation_job_id = admitted["job_id"]
        return admitted["agent_id"]

    def settle_creation(self) -> None:
        """The parent model really reads the first delegated report."""

        creation = self.store.get(self.creation_job_id, owner=OWNER)
        self.assertTrue(self.store.consume_model_completion(creation, consumed_by="test:parent").get("ok"))

    def test_same_source_message_is_admitted_once_and_content_conflict_is_rejected(self):
        service = self.build()
        agent_id = self.create_child()
        scope = _scope()
        first = service.send(AgentMessageRequest(
            message_id="msg-1", sender="human", sender_id="qq:10001",
            recipient="subagent", recipient_agent_id=agent_id,
            body="Please check the failing test.", scope=scope,
        ))
        self.assertTrue(first["ok"], first)
        again = service.send(AgentMessageRequest(
            message_id="msg-1", sender="human", sender_id="qq:10001",
            recipient="subagent", recipient_agent_id=agent_id,
            body="Please check the failing test.", scope=scope,
        ))
        self.assertTrue(again["ok"], again)
        self.assertTrue(again["duplicate"])
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=3.0))
        # One run for the creation and one for the message; the duplicate reply
        # must not start a third request.
        self.assertEqual(len(self.runs), 2)

        collision = service.send(AgentMessageRequest(
            message_id="msg-1", sender="human", sender_id="qq:10001",
            recipient="subagent", recipient_agent_id=agent_id,
            body="A different instruction with the same ID.", scope=scope,
        ))
        self.assertFalse(collision["ok"])
        self.assertEqual(collision["reason"], "subagent_input_idempotency_collision")

    def test_child_of_another_channel_or_character_is_not_reachable(self):
        service = self.build()
        agent_id = self.create_child(channel="desktop_pet", character="reimu")
        for scope in (_scope(), _scope(channel="desktop_pet")):
            rejected = service.send(AgentMessageRequest(
                message_id="msg-x", sender="human", sender_id="qq:10001",
                recipient="subagent", recipient_agent_id=agent_id,
                body="hello", scope=scope,
            ))
            self.assertFalse(rejected["ok"], rejected)
            self.assertIn(rejected["reason"], {"subagent_not_found", "agent_message_not_admitted"})

    def test_direct_reply_goes_to_the_asking_channel_and_unlocks_deletion(self):
        service = self.build()
        agent_id = self.create_child()
        self.settle_creation()
        delivered = []

        def sender(*, delivery_context, text, deliveries, status, prior_delivery):
            delivered.append({"context": dict(delivery_context), "text": text, "status": status})
            return {"ok": True, "status": "sent"}

        self.engine.agent_reply_senders.register("qq", sender)
        admitted = self.runtime.submit(
            owner=OWNER,
            task="Explain the failing check.",
            working_directory=str(Path.cwd()),
            allowed_tools=("project_inspect",),
            conversation_ref="parent-ref",
            character_pack_id="cecilia",
            channel="qq_text",
            agent_id=agent_id,
            message_id="msg-direct",
            sender_kind="human",
            sender_id="qq:10001",
            reply_delivery={"channel": "qq", "context": {"target_id": 10001, "session_id": OWNER.session_id}},
            origin="dialogue",
            idempotency_key="qq-talk-1",
        )
        self.assertTrue(admitted["ok"], admitted)
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=3.0))
        job = self.store.get(admitted["job_id"], owner=OWNER)
        self.assertEqual(job.status, "succeeded", job)
        # The child never reached the parent model: its own reply is delivered.
        result = asyncio.run(_dispatch_host_job_completion(self.engine, _NoRouter(), job))
        self.assertTrue(result.ok, result)
        self.assertEqual(result.delivery_status, "sent")
        self.assertEqual(len(delivered), 1)
        self.assertIn("checked the source", delivered[0]["text"])
        self.assertEqual(delivered[0]["text"], job.result["reply_text"])
        self.assertNotIn(agent_id, delivered[0]["text"])
        self.assertEqual(self.engine.timeline_events, [])
        settled = self.store.get(job.job_id, owner=OWNER)
        self.assertEqual(settled.delivery_receipt["status"], "completed")
        self.assertEqual(settled.delivery_receipt["model_status"], "not_requested")
        # The shared publisher settles the delivery only after the receipt above.
        marked = self.store.mark_completion_delivered(job.job_id, completion_event_id=job.completion_event_id)
        self.assertTrue(marked.get("ok"), marked)
        self.assertEqual(self.store.get(job.job_id, owner=OWNER).completion_status, "delivered")
        replay = asyncio.run(_dispatch_host_job_completion(self.engine, _NoRouter(), job))
        self.assertTrue(replay.ok, replay)
        self.assertEqual(len(delivered), 1)
        deleted = self.runtime.delete(agent_id, owner=OWNER, character_pack_id="cecilia", channel="qq_text")
        self.assertTrue(deleted.get("ok"), deleted)

    def test_parent_can_send_first_message_to_a_registered_idle_child(self):
        service = self.build()
        registered = self.runtime.register(owner=OWNER, character_pack_id="cecilia", channel="qq_text",
            label="小白", actor_id="qq:10001", idempotency_key="name-only", conversation_ref="parent-ref",
            working_directory=str(Path.cwd()))
        self.assertTrue(registered["ok"], registered)
        self.assertEqual(self.runs, [])
        sent = service.send(AgentMessageRequest("first-real-message", "parent_model", "parent_model", "subagent",
            "Please inspect this file.", _scope(actor_stable_id="qq:10001"), recipient_agent_id=registered["agent_id"]))
        self.assertTrue(sent["ok"], sent)
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=3))
        self.assertEqual(len(self.runs), 1)
        self.assertEqual(self.runs[0].label, "小白")

    def test_memory_only_share_writes_the_parent_timeline_without_a_model_request(self):
        service = self.build()
        agent_id = self.create_child()
        shared = service.send(AgentMessageRequest(
            message_id="msg-share", sender="subagent", sender_id=agent_id,
            recipient="parent_model", body="结论：缓存层没有命中；改动位置在 cache.py。",
            scope=_scope(), disposition="memory_only",
        ))
        self.assertTrue(shared["ok"], shared)
        self.assertEqual(shared["status"], "recorded")
        self.assertEqual(len(self.engine.timeline_events), 1)
        event = self.engine.timeline_events[0]
        self.assertEqual(event["source_id"], "agent-message:msg-share")
        self.assertEqual(event["event"]["event_type"], "agent.message.shared")
        self.assertEqual(event["event"]["fields"]["agent_sender_id"], agent_id)
        self.assertIn("cache.py", event["event"]["fields"]["body"])

    def test_parent_can_share_silently_into_the_working_agents_own_memory(self):
        service = self.build()
        agent_id = self.create_child()
        shared = service.send(AgentMessageRequest(
            message_id="msg-2", sender="parent_model", sender_id="parent_model",
            recipient="subagent", recipient_agent_id=agent_id, body="x", scope=_scope(), disposition="memory_only",
        ))
        self.assertTrue(shared["ok"], shared)
        self.assertFalse(shared["read"])
        self.assertEqual(self.engine.timeline_events[-1]["user_id"], agent_id)
        self.assertEqual(self.engine.timeline_events[-1]["real_user_id"], agent_id)
        self.assertEqual(len(self.runs), 1)

    def test_read_aggregates_admission_and_the_child_answer(self):
        service = self.build()
        agent_id = self.create_child()
        service.send(AgentMessageRequest(
            message_id="msg-read", sender="human", sender_id="qq:10001",
            recipient="subagent", recipient_agent_id=agent_id,
            body="Report the current status.", scope=_scope(),
        ))
        receipt = service.read(message_id="msg-read", scope=_scope())
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["direction"], "to_subagent")
        self.assertEqual(receipt["agent_id"], agent_id)
        self.assertTrue(receipt["accepted"])
        self.assertFalse(receipt["in_history"])  # This provider double does not write MemCore.
        self.assertEqual(receipt["reply"]["status"], "not_received")
        self.assertEqual(service.read(message_id="msg-missing", scope=_scope())["reason"],
                         "agent_message_not_found")

    def test_child_question_to_the_parent_requires_a_bound_reference(self):
        service = self.build()
        agent_id = self.create_child()
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        service.send(AgentMessageRequest(
            message_id="active-work", sender="human", sender_id="qq:10001", recipient="subagent",
            recipient_agent_id=agent_id, body="Continue.", scope=_scope()))
        # No turn router is bound in this test: admission fails honestly instead
        # of pretending the main model received the question.
        result = service.send(AgentMessageRequest(
            message_id="msg-ask", sender="subagent", sender_id=agent_id,
            recipient="parent_model", body="Which branch should I patch?", scope=_scope(),
        ))
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason"], "agent_message_parent_loop_unavailable")

    def test_changed_content_for_an_already_queued_followup_is_a_conflict(self):
        service = self.build()
        agent_id = self.create_child()
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        def send(message_id, body):
            return service.send(AgentMessageRequest(
                message_id=message_id, sender="human", sender_id="qq:10001",
                recipient="subagent", recipient_agent_id=agent_id, body=body, scope=_scope()))
        self.assertTrue(send("current-run", "Start reviewing.")["ok"])
        self.assertTrue(send("followup", "Do not run all tests.")["ok"])
        collision = send("followup", "Run all tests instead.")
        self.assertFalse(collision["ok"], collision)
        self.assertEqual(collision["reason"], "subagent_input_idempotency_collision")

    def test_group_actors_share_messages_but_new_runs_keep_the_real_actor(self):
        service = self.build()
        agent_id = self.create_child()
        admitted = service.send(AgentMessageRequest(
            message_id="private-to-actor", sender="human", sender_id="qq:10001",
            recipient="subagent", recipient_agent_id=agent_id, body="Private work.",
            scope=_scope(actor_stable_id="qq:10001")))
        self.assertTrue(admitted["ok"], admitted)
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        foreign_scope = _scope(actor_stable_id="qq:20002")
        shared = service.send(AgentMessageRequest(
            message_id="foreign-input", sender="human", sender_id="qq:20002",
            recipient="subagent", recipient_agent_id=agent_id, body="Change this project.",
            scope=foreign_scope))
        self.assertTrue(shared["ok"], shared)
        self.assertNotEqual(shared["job_id"], admitted["job_id"])
        self.assertEqual(self.store.get(shared["job_id"], owner=OWNER).payload["execution_context"]["actor_stable_id"], "qq:20002")
        self.assertTrue(service.read(message_id="private-to-actor", scope=foreign_scope)["ok"])

    def test_new_input_uses_current_callers_selection_and_authorization(self):
        from tests.test_subagent_policy import SubagentPolicyTests
        service = self.build()
        agent_id = self.create_child()
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        scope = _scope(actor_stable_id="qq:20002", actor_profile_user_id="qq_20002",
            authorization_profile_user_id="qq_20002",
            capability_selection=SubagentPolicyTests().selection(("web_search",)))
        admitted = service.send(AgentMessageRequest("member-own-permissions", "human", "qq:20002", "subagent",
            "Search only.", scope, recipient_agent_id=agent_id))
        self.assertTrue(admitted["ok"], admitted)
        payload = self.store.get(admitted["job_id"], owner=OWNER).payload
        self.assertEqual(payload["allowed_tools"], ["web_search"])
        self.assertEqual(payload["execution_context"]["authorization_profile_user_id"], "qq_20002")
        self.assertEqual(payload["execution_context"]["actor_stable_id"], "qq:20002")
        empty = _scope(actor_stable_id="qq:30003", capability_selection=SubagentPolicyTests().selection(()))
        refused = service.send(AgentMessageRequest("no-tools", "human", "qq:30003", "subagent",
            "Try running a command.", empty, recipient_agent_id=agent_id))
        self.assertTrue(refused["ok"], refused)
        self.assertEqual(self.store.get(refused["job_id"], owner=OWNER).payload["allowed_tools"], [])

    def test_only_an_explicit_reply_to_is_an_agent_reply(self):
        service = self.build()
        agent_id = self.create_child()
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        start = service.send(AgentMessageRequest(
            message_id="work-needs-answer", sender="human", sender_id="qq:10001",
            recipient="subagent", recipient_agent_id=agent_id, body="Implement the agreed option.",
            scope=_scope(actor_stable_id="qq:10001")))
        with patch.object(service, "submit_host_turn", return_value=HostTurnResult(True, "queued", item_id="question-item")):
            question = service.send(AgentMessageRequest(
                message_id="question-1", sender="subagent", sender_id=agent_id,
                recipient="parent_model", body="Which option was agreed?",
                scope=_scope(actor_stable_id="qq:10001")))
        self.assertTrue(question["ok"], question)
        delivered = service.send(AgentMessageRequest(message_id="explicit-answer", sender="parent_model",
            sender_id="parent_model", recipient="subagent", recipient_agent_id=agent_id,
            body="Use option B.", reply_to="question-1", scope=_scope(actor_stable_id="qq:10001")))
        self.assertTrue(delivered["ok"], delivered)
        self.assertEqual(self.runtime.store.subagent_session_record(agent_id, owner=OWNER)["job"].job_id, start["job_id"])
        receipt = service.read(message_id="question-1", scope=_scope(actor_stable_id="qq:10001"), agent_id=agent_id)
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["reply"]["text"], "Use option B.")

    def test_model_read_shows_complete_replies_once_without_changing_service_receipt(self):
        import copy
        import json
        from companion_v01.tools.contracts import ToolExecutionContext
        from companion_v01.tools.handlers.agent_messages import AgentMessageToolHandler
        from companion_v01.tools.results.feedback import shape_tool_followup

        service = self.build()
        agent_id = self.create_child()
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        with patch.object(service, "submit_host_turn", return_value=HostTurnResult(True, "queued", item_id="question-item")):
            question = service.send(AgentMessageRequest(
                message_id="long-question", sender="subagent", sender_id=agent_id,
                recipient="parent_model", body="Which source should I use?", scope=_scope()))
        self.assertTrue(question["ok"], question)
        prefix, suffix = "FULL-REPLY-BEGIN\n", "\nFULL-REPLY-END"
        answer = prefix + "x" * (24000 - len(prefix) - len(suffix)) + suffix
        for index, body in enumerate(("Earlier complete answer.", answer)):
            accepted = service.send(AgentMessageRequest(
                message_id=f"long-answer-{index}", sender="parent_model", sender_id="parent_model",
                recipient="subagent", recipient_agent_id=agent_id, body=body,
                reply_to="long-question", scope=_scope()))
            self.assertTrue(accepted["ok"], accepted)
        before = copy.deepcopy(service.read(message_id="long-question", scope=_scope()))
        handler = AgentMessageToolHandler(service=service)
        context = ToolExecutionContext(profile_user_id=OWNER.profile_user_id, session_id=OWNER.session_id,
            now_ts=1, visual_payload={}, character_pack_id="cecilia", client_mode="qq_text")
        result = handler.execute(call={"type": "agent_message", "action": "read", "message_id": "long-question"},
                                 context=context)
        visible = shape_tool_followup(result.followup_context, tool_type="agent_message")
        model_receipt = json.loads(visible)
        self.assertEqual(model_receipt["reply"]["messages"], before["reply"]["messages"])
        self.assertEqual(model_receipt["reply"]["status"], "received")
        self.assertNotIn("text", model_receipt["reply"])
        self.assertEqual(visible.count(prefix.strip()), 1)
        self.assertEqual(model_receipt["reply"]["messages"][-1]["body"], answer)
        self.assertEqual(service.read(message_id="long-question", scope=_scope()), before)
        self.assertEqual(before["reply"]["text"], answer)

    def test_model_read_without_reply_preserves_pending_and_failed_receipts(self):
        import json
        from companion_v01.tools.handlers.agent_messages import AgentMessageToolHandler

        handler = AgentMessageToolHandler(service=SimpleNamespace())
        for receipt in ({"ok": True, "accepted": True, "reply": {"status": "not_received", "text": ""}},
                        {"ok": False, "reason": "agent_message_not_found", "message_id": "missing"}):
            with self.subTest(receipt=receipt):
                self.assertEqual(json.loads(handler._result(receipt).followup_context), receipt)

    def test_old_message_and_history_are_available_after_fifty_runs(self):
        service = self.build()
        agent_id = self.create_child()
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        for index in range(60):
            admitted = service.send(AgentMessageRequest(message_id=f"old-{index}", sender="human", sender_id="qq:10001",
                recipient="subagent", recipient_agent_id=agent_id, body=f"Task {index}.", scope=_scope()))
            self.assertTrue(admitted["ok"], admitted)
            claim = self.store.claim(admitted["job_id"], worker_id="test", lease_seconds=30)
            self.assertTrue(self.store.succeed(admitted["job_id"], claim_token=claim["claim_token"], result_summary="Checked.")["ok"])
        self.assertTrue(service.read(message_id="old-0", scope=_scope())["ok"])
        collision = service.send(AgentMessageRequest(message_id="old-0", sender="human", sender_id="qq:10001",
            recipient="subagent", recipient_agent_id=agent_id, body="Changed body.", scope=_scope()))
        self.assertFalse(collision["ok"], collision)
        entries, cursor = [], 0
        while True:
            page = self.runtime.history(agent_id, owner=OWNER, character_pack_id="cecilia", channel="qq_text", cursor=cursor, limit=10)
            self.assertEqual(page["total"], 61)
            entries.extend(page["entries"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(len({entry["job_id"] for entry in entries}), 61)

    def test_next_run_uses_current_shared_model_instead_of_the_previous_run_snapshot(self):
        from dataclasses import replace
        from companion_v01.model_runtime.contracts import ModelBundle
        service = self.build()
        agent_id = self.create_child()
        target = self.engine.llm.target
        self.engine.llm.target = replace(target, model="new-model", bundle=ModelBundle(target.bundle.client, "new-model"))
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        admitted = service.send(AgentMessageRequest(message_id="after-model-change", sender="human", sender_id="qq:10001",
            recipient="subagent", recipient_agent_id=agent_id, body="Continue.", scope=_scope()))
        self.assertTrue(admitted["ok"], admitted)
        self.assertEqual(self.store.get(admitted["job_id"], owner=OWNER).payload["model"], "new-model")

    def test_model_preference_is_admission_only_and_clear_inherits_current_default(self):
        service = self.build()
        agent_id = self.create_child()
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        coordinates = dict(owner=OWNER, character_pack_id="cecilia", channel="qq_text", agent_id=agent_id)
        def choose(model, revision):
            result = self.store.set_agent_model_preference(**coordinates,
                model_override=model, expected_revision=revision)
            self.assertTrue(result["ok"], result)
            return result["revision"]
        def send(number):
            result = service.send(AgentMessageRequest(message_id=f"model-pref-{number}", sender="human",
                sender_id="qq:10001", recipient="subagent", recipient_agent_id=agent_id,
                body=f"Instruction {number}", scope=_scope(actor_stable_id="qq:10001")))
            self.assertTrue(result["ok"], result)
            return result
        revision = choose("selected-a", 0)
        first = send(1)
        revision = choose("selected-b", revision)
        second = send(2)
        self.assertEqual(second["status"], "steered")
        self.assertEqual(second["job_id"], first["job_id"])
        job = self.store.get(first["job_id"], owner=OWNER)
        self.assertEqual(job.payload["model"], "selected-a")
        self.assertEqual(job.checkpoint["inputs"][-1]["next_run"]["payload"]["model"], "selected-b")
        claim = self.store.claim(job.job_id, worker_id="fixture", lease_seconds=30)
        self.assertTrue(self.store.succeed(job.job_id, claim_token=claim["claim_token"], result_summary="Done")["ok"])
        choose("", revision)
        third = send(3)
        self.assertEqual(self.store.get(third["job_id"], owner=OWNER).payload["model"], self.engine.llm.target.model)

    def test_parent_message_keeps_the_active_turn_for_completion_collection(self):
        service = self.build()
        agent_id = self.create_child()
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        admitted = service.send(AgentMessageRequest(message_id="parent-continues-child", sender="parent_model",
            sender_id="parent_model", recipient="subagent", recipient_agent_id=agent_id, body="Continue.",
            scope=_scope(), turn_id="active-parent-turn"))
        self.assertTrue(admitted["ok"], admitted)
        self.assertEqual(self.store.get(admitted["job_id"], owner=OWNER).turn_id, "active-parent-turn")

    def test_concurrent_inputs_create_one_successor_and_share_its_mailbox(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        import time
        service = self.build()
        agent_id = self.create_child()
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        barrier = Barrier(4)
        create = self.store.create
        def slow_create(**kwargs):
            # Keep the create window open so unprotected read/create admissions overlap.
            time.sleep(0.03)
            return create(**kwargs)
        def send(index):
            barrier.wait(timeout=2)
            return service.send(AgentMessageRequest(message_id=f"parallel-{index}", sender="human", sender_id="qq:10001",
                recipient="subagent", recipient_agent_id=agent_id, body=f"Input {index}.", scope=_scope()))
        with patch.object(self.store, "create", side_effect=slow_create), ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(send, range(4)))
        self.assertTrue(all(receipt["ok"] for receipt in receipts), receipts)
        self.assertEqual(len({receipt["job_id"] for receipt in receipts}), 1, receipts)
        run = self.store.get(receipts[0]["job_id"], owner=OWNER)
        self.assertEqual(len(run.checkpoint["inputs"]), 3)


class _NoRouter:
    async def submit(self, intent):  # pragma: no cover - must not be reached
        raise AssertionError("a direct child reply must not start a parent turn")


if __name__ == "__main__":
    unittest.main()
