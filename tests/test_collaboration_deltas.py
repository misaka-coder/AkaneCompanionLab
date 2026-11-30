"""Exercise the room ledger at the real Agent / MemCore / provider boundary.

All storage is temporary. Only the HTTP transport (not provider JSON shapers)
and the unrelated web-search dependency are substituted.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
import requests
from openai import DefaultHttpxClient

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.agent.loop.room_deltas import ROOM_UPDATES, room_update_text
from companion_v01.agent.subagents.contracts import SubagentStartRequest
from companion_v01.agent.subagents.driver import EngineSubagentDriver
from companion_v01.agent.subagents.model_route import resolve_subagent_route
from companion_v01.collaboration.models import Principal
from companion_v01.collaboration.service import CollaborationService
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.model_runtime.contracts import ModelBundle
from services.llm_client import build_llm_client
from tests.test_capability_adapter_mcp_orchestration import StubWebSearchHandler
from tests.test_orchestration_host import _build_real_engine
from tests.test_subagent_engine import http_completion

_MODEL = "room-test-model"
_REPLY = "<line>Ordinary private answer.</line>"
_DONE = {"role": "assistant", "content": _REPLY}
_OLD = "established QQ canonical memory"
_POSTS = ("private-ledger-amber-17", "private-ledger-blue-28", "private-ledger-coral-39")


def _call(index):
    return {"role": "assistant", "content": None, "tool_calls": [{"id": f"call_{index}", "type": "function",
        "function": {"name": "web_search", "arguments": json.dumps({"action": "search", "query": "fixture"})}}]}


def _anthropic_reply(message, index):
    calls = message.get("tool_calls") or []
    blocks = ([{"type": "tool_use", "id": call["id"], "name": call["function"]["name"],
                "input": json.loads(call["function"]["arguments"])} for call in calls]
              if calls else [{"type": "text", "text": message["content"]}])
    return {"role": "assistant", "id": f"msg_{index}", "model": _MODEL, "type": "message", "content": blocks,
            "stop_reason": "tool_use" if calls else "end_turn", "usage": {"input_tokens": 80, "output_tokens": 25}}


class CollaborationDeltaTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("config.DATA_DIR", self.root))
        self.enterContext(patch("companion_v01.agent.generation.retry.wait_for_retry"))
        self.engine = _build_real_engine(self.root)
        self.enterContext(patch("config.LLM_PROMPT_AUDIT_ENABLED", True))
        self.audit = Path(self.root) / "provider-audit"
        self.enterContext(patch.object(self.engine.llm, "log_dir", self.audit))
        self.engine.tool_handlers["web_search"] = StubWebSearchHandler()
        self.manager = self.engine.memcore_manager
        self.addCleanup(self.manager.close)
        self.addCleanup(self.engine.background_tasks.close)
        self.assertTrue(self.manager.available)
        policy = self.engine.owner_private_policy
        policy.enabled = True
        policy.master_qq = "12345"
        bot_id = str(getattr(self.engine.instance_context, "instance_id", "") or "local_default")
        self.service = self.engine.collaboration = CollaborationService(
            self.engine.store.db_path, bot_id=bot_id,
            engine=self.engine, reference_resolver=policy.references.resolve,
        )
        self.human = Principal(self.service.bot_id, "master", "desktop-session", "cecilia", "human")
        self.role = Principal(self.service.bot_id, "master", "desktop-session", "cecilia", "parent_model")
        self.desktop = {"message": "Trusted desktop ordinary prompt", "user_id": "desktop-session",
                        "real_user_id": "master", "character_pack_id": "cecilia", "client_mode": "desktop_pet"}
        policy.stamp_desktop(self.desktop, owner_authenticated=True, character="cecilia")
        self.assertTrue(policy.resolve(self.desktop).shared)
        self.qq = {"message": "QQ ordinary prompt", "user_id": "master", "real_user_id": "master",
                   "client_mode": "qq_text", "character_pack_id": "cecilia", "qq_user_id": 12345,
                   "_memory_qq_ref": policy.references.issue_qq(profile_user_id="master", session_id="master",
                       character_pack_id="cecilia", user_id=12345, group_id=0)}
        self.assertEqual(policy.resolve(self.desktop).memory_identity, policy.resolve(self.qq).memory_identity)
        self.room = self.service.create_room(self.human, request_id="setup-room", title="working room",
                                            participants=["parent_model"])["room_id"]

    def _post(self, index):
        return self.service.post_message(self.human, self.room, request_id=f"post-{index}", body=_POSTS[index])

    def _watermark(self, participant_ref="parent_model"):
        with self.service.store.read() as conn:
            return conn.execute("SELECT last_delivered_seq FROM room_memberships WHERE room_id=? AND participant_ref=?",
                                (self.room, participant_ref)).fetchone()[0]

    @contextmanager
    def _wire(self, protocol, replies):
        sent = []
        steps = iter(replies)

        def receive(payload):
            sent.append(payload)
            step = next(steps)
            return step(payload) if callable(step) else step

        def sdk_http(request):
            payload = json.loads(request.content)
            result = receive(payload)
            if isinstance(result, int):
                return httpx.Response(result, json={"error": {"message": "offline rejection"}})
            return http_completion(payload, result, index=len(sent))

        def native_http(_, request, **kwargs):
            payload = json.loads(request.body)
            result = receive(payload)
            response = requests.Response()
            response.request, response.url = request, request.url
            response.status_code = result if isinstance(result, int) else 200
            body = ({"error": {"message": "offline rejection"}} if isinstance(result, int)
                    else _anthropic_reply(result, len(sent)))
            response.headers["content-type"] = "application/json"
            response._content, response._content_consumed = json.dumps(body).encode(), True
            return response

        if protocol == "openai":
            def offline(**kwargs):
                return DefaultHttpxClient(transport=httpx.MockTransport(sdk_http), trust_env=False, **kwargs)
            transport = patch("services.llm_client.DefaultHttpxClient", side_effect=offline)
        else:
            transport = patch.object(requests.Session, "send", autospec=True, side_effect=native_http)
        with transport:
            client = build_llm_client(api_key="offline", base_url="https://example.test/v1", protocol=protocol)
            try:
                with patch.object(self.engine.llm, "chat", ModelBundle(client, _MODEL)):
                    yield sent
            finally:
                if protocol == "openai":
                    client.close()

    def _assert_wire(self, protocol):
        initial = self._watermark()
        with patch.object(self.manager, "capture_compaction_request", wraps=self.manager.capture_compaction_request) as capture, \
             patch.object(AkaneMemoryEngine, "record_plugin_timeline_event", autospec=True) as standalone, \
             patch.object(self.service, "ack_room_deltas", wraps=self.service.ack_room_deltas) as ack:
            first = self._post(0)
            self.assertEqual(self._watermark(), initial)
            capture.assert_not_called()
            standalone.assert_not_called()
            ack.assert_not_called()  # posting to an idle role is ledger-only

            def first_reply(payload):
                self.assertEqual(self._watermark(), initial)  # assembly/send alone is not a receipt
                self.assertIn(_POSTS[0], json.dumps(payload))
                self._post(1)
                return _call(1)

            def second_reply(payload):
                self.assertEqual(self._watermark(), first["seq"])
                self.assertIn(_POSTS[1], json.dumps(payload))
                self._post(2)
                return _call(2)

            with self._wire(protocol, [first_reply, second_reply, _DONE]) as sent:
                output = self.engine.process_turn(dict(self.desktop))
            self.assertEqual(output.get("speech"), "Ordinary private answer.", output)
            self.assertEqual(len(sent), 3)
            self.assertEqual(ack.call_count, 3)
            self.assertEqual(self._watermark(), first["seq"] + 2)
            self.assertEqual(capture.call_count, 3)
            standalone.assert_not_called()

        for index, payload in enumerate(sent):
            messages = payload["messages"]
            updates = [(slot, room_update_text(message)) for slot, message in enumerate(messages) if room_update_text(message)]
            self.assertEqual(len(updates), index + 1, payload)
            for number, (_, text) in enumerate(updates):
                decoded = json.loads(text.splitlines()[-1])["updates"][0]
                self.assertRegex(decoded["room_id"], r"^room[1-9][0-9]*$")
                self.assertNotIn(self.room, text)
                self.assertEqual(decoded["events"][-1]["body"], _POSTS[number])
            if index > 0:
                # Prove the old body, its exact slot, all previous tools, and the
                # provider's normal persistent prefix are unchanged on the wire.
                previous = sent[index - 1]["messages"]
                self.assertEqual(messages[:len(previous)], previous)
                first_tool, result, update = messages[len(previous):]
                self.assertEqual(first_tool["role"], "assistant")
                if protocol == "openai":
                    self.assertEqual(first_tool["tool_calls"][0]["id"], result["tool_call_id"])
                else:
                    self.assertEqual(first_tool["content"][0]["id"], result["content"][0]["tool_use_id"])
                self.assertTrue(room_update_text(update))

    def test_openai_real_wire_preserves_room_blocks_before_complete_tool_pairs(self):
        self._assert_wire("openai")

    def test_anthropic_real_wire_preserves_room_blocks_before_complete_tool_pairs(self):
        self._assert_wire("anthropic")

    def test_streaming_member_added_during_first_request_starts_at_join_boundary(self):
        room = self.service.create_room(self.human, request_id="late-room", title="new room")
        self.room = room["room_id"]
        self._post(0)  # before the role was admitted to this room
        seen = {}

        def first_reply(payload):
            self.assertTrue(payload["stream"])
            self.assertNotIn(self.room, json.dumps(payload))
            state = self.service.list_rooms(self.human)["rooms"]
            revision = next(room["revision"] for room in state if room["room_id"] == self.room)
            joined = self.service.invite_members(self.human, self.room, request_id="late-join",
                                                 expected_revision=revision, participants=["parent_model"])
            seen["joined"] = joined["seq"]
            seen["post"] = self._post(1)["seq"]
            return _call(1)

        def second_reply(payload):
            self.assertEqual(self._watermark(), seen["joined"] - 1)
            self.assertIn(_POSTS[1], json.dumps(payload))
            self.assertNotIn(_POSTS[0], json.dumps(payload))
            return _DONE

        # The setUp room can supply its own first request notification; it must
        # neither change admission to the new room nor move its old prefix.
        with self._wire("openai", [first_reply, second_reply]) as sent:
            iterator = self.engine.process_turn_stream(dict(self.desktop))
            self.assertEqual(sent, [])  # building an iterator proves nothing
            list(iterator)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[1]["messages"][:len(sent[0]["messages"])], sent[0]["messages"])
        self.assertEqual(self._watermark(), seen["post"])
        updates = [room_update_text(message) for message in sent[1]["messages"]]
        late = json.loads(updates[-1].splitlines()[-1])["updates"][0]
        self.assertEqual(late['title'], 'new room')
        self.assertEqual(late['events'][0]['kind'], 'member_joined')

    def test_signed_desktop_worker_keeps_its_existing_memcore_session(self):
        self.engine.turn_coordinator = TurnCoordinator()
        runtime = build_subagent_runtime(engine=self.engine, store=self.engine.job_store,
            background_tasks=self.engine.background_tasks, completion_publisher=self.engine.host_tool_jobs.publish_completion,
            completion_work=self.engine.host_tool_jobs.completion_work,
            conversation_ref_issuer=self.engine.owner_private_policy.references.issue)
        ref = self.desktop["_memory_desktop_ref"]
        registered = runtime.register(owner=HostJobOwner("master", "desktop-session"), label="研究",
            character_pack_id="cecilia", channel="desktop_pet", actor_id="desktop:master",
            idempotency_key="room-worker", conversation_ref=ref, working_directory=self.root)
        self.assertTrue(registered["ok"], registered)
        agent_id = registered["agent_id"]
        driver = EngineSubagentDriver(self.engine)

        def run(task):
            route = resolve_subagent_route(self.engine, frozen_model=_MODEL)
            req = SubagentStartRequest(task=task, child_session_id=agent_id, label="研究",
                parent_profile_user_id="master", parent_session_id="desktop-session", model=route.target.model,
                working_directory=self.root, conversation_ref=ref, allowed_tools=("web_search",),
                reasoning_effort=route.reasoning_effort, execution_context={**route.metadata(),
                    "client_mode": "desktop_pet", "character_pack_id": "cecilia", "actor_stable_id": "desktop:master"},
                sender_kind="human", sender_id="desktop:master")
            result = driver(req, cancelled=lambda: False)
            self.assertEqual(result.status, "succeeded", result)

        work_history = "Established working-session memory"
        with self._wire("openai", [_DONE]) as sent:
            run(work_history)
        self.assertNotIn(ROOM_UPDATES, json.dumps(sent))
        self.room = self.service.create_room(self.human, request_id="work-room", title="worker room",
                                            participants=[agent_id])["room_id"]
        post = self._post(2)
        with self._wire("openai", [_DONE]) as sent:
            run("Continue the task with its existing context")
        wire = json.dumps(sent)
        self.assertIn(work_history, wire)
        self.assertIn(_POSTS[2], wire)
        self.assertEqual(self._watermark(agent_id), post["seq"])

        state = self.service.list_rooms(self.human)["rooms"]
        revision = next(room["revision"] for room in state if room["room_id"] == self.room)
        self.service.archive_room(self.human, self.room, request_id="archive-work-room", expected_revision=revision)
        with self._wire("openai", [_DONE]) as sent:
            run("Finish after room archival")
        terminal_updates = [room_update_text(m) for m in sent[0]["messages"] if room_update_text(m)]
        self.assertEqual(len(terminal_updates), 1)
        payload = json.loads(terminal_updates[0].splitlines()[-1])["updates"][0]
        self.assertTrue(payload["terminal"])
        self.assertEqual(payload["events"][-1]["kind"], "archived")
        with self.service.store.read() as conn:
            close_ack = conn.execute(
                "SELECT close_ack FROM room_memberships WHERE room_id=? AND participant_ref=?",
                (self.room, agent_id),
            ).fetchone()[0]
        self.assertEqual(close_ack, 1)
        with self._wire("openai", [_DONE]) as sent:
            run("Next run should not replay archived terminal notice")
        self.assertNotIn(ROOM_UPDATES, json.dumps(sent))

    def test_rejected_http_and_qq_same_memcore_never_advance_room_watermark(self):
        first = self._post(0)
        before = self._watermark()
        self.assertTrue(self.manager.append_standalone_message(
            {"source_id": "initial-qq", "content": _OLD, "timestamp": 1777700000}, role="user",
            profile_user_id="master", session_id="master", character_pack_id="cecilia",
        )["ok"])
        with self._wire("openai", [400] * 8) as sent:
            self.engine.process_turn(dict(self.desktop))
        self.assertTrue(sent)
        self.assertIn(_POSTS[0], json.dumps(sent))
        self.assertEqual(self._watermark(), before)

        with self._wire("openai", []) as sent, patch(
            "companion_v01.model_runtime.providers.execution.current_cancellation_check", return_value=lambda: True,
        ):
            self.engine.process_turn(dict(self.desktop))
        self.assertEqual(sent, [])
        self.assertEqual(self._watermark(), before)

        with patch.object(self.service, "collect_room_deltas", wraps=self.service.collect_room_deltas) as read:
            with self._wire("openai", [_DONE]) as sent:
                output = self.engine.process_turn(dict(self.qq))
            self.assertEqual(len(sent), 1)
            self.assertEqual(output.get("speech"), "Ordinary private answer.", output)
            self.assertIn(self.qq["message"], json.dumps(sent))
            self.assertNotIn(ROOM_UPDATES, json.dumps(sent))
            self.assertNotIn(_POSTS[0], json.dumps(sent))
            self.assertIn(_OLD, json.dumps(sent))
            read.assert_not_called()
        self.assertEqual(self._watermark(), before)

        with self._wire("openai", [_DONE]) as sent:
            self.engine.process_turn(dict(self.desktop))
        self.assertEqual(self._watermark(), first["seq"])
        self.assertIn(_OLD, json.dumps(sent))
        self.assertIn(_POSTS[0], json.dumps(sent))

        with self._wire("openai", [_DONE]) as sent:
            self.engine.process_turn(dict(self.qq))
        wire = json.dumps(sent)
        self.assertIn(self.desktop["message"], wire)  # same canonical conversation, not a fresh domain
        self.assertNotIn(ROOM_UPDATES, wire)
        self.assertNotIn(_POSTS[0], wire)
        system = self.manager._get_system(profile_user_id="master", session_id="master", character_pack_id="cecilia")
        self.assertNotIn(_POSTS[0], json.dumps(system.store.get_unsummarized_messages(namespace=system.namespace),
                                              ensure_ascii=False, default=str))
