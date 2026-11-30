"""Workbench memory picks through real admission, temporary MemCore and provider wire."""
import asyncio
import json
import unittest

from fastapi import FastAPI
import httpx

from companion_v01.channels.desktop.auth import DesktopConversationAuth
from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.memcore_integration.retrieval.access import MemoryReadPolicy
from companion_v01.routes.workbench import build_workbench_router
from tests import test_agent_session_runtime as wire_fixtures
from tests.test_workbench_sessions import _Inbound


MARKER = "[用户引用的回忆手账摘要]"
ROLE_MEMORY = "The copper compass points toward Orchid Ridge."
WORK_MEMORY = "A lavender kite marks the northern overlook."
GROUP_MEMORY = "The amber lantern belongs to the group expedition."


class BookmarkVisibilityTests(unittest.TestCase):
    def test_bookmark_cannot_cross_client_generation_or_fork_namespace(self):
        from memcore import Namespace
        from companion_v01.memcore_integration.projection.tool_instructions import (
            BOOKMARK_PREFIX, bookmark_scope_key, client_key, instructions_visible,
        )

        own = bookmark_scope_key(Namespace(user_id="master", conversation_id="master"))
        fork = bookmark_scope_key(Namespace(user_id="agent", conversation_id="agent"))
        group = [f"{BOOKMARK_PREFIX}7:{client_key('desktop_pet')}:{own}:identity"]
        self.assertTrue(instructions_visible(group, generation=7, client_mode="desktop_pet", bookmark_scope=own))
        self.assertFalse(instructions_visible(group, generation=7, client_mode="desktop_pet", bookmark_scope=fork))
        self.assertFalse(instructions_visible(group, generation=8, client_mode="desktop_pet", bookmark_scope=own))
        self.assertFalse(instructions_visible(group, generation=7, client_mode="qq", bookmark_scope=own))


class WorkbenchMemoryPreloadTests(unittest.IsolatedAsyncioTestCase):
    setUp = wire_fixtures.AgentSessionRuntimeTests.setUp
    wire_model = wire_fixtures.AgentSessionRuntimeTests.wire_model
    wire_jobs = wire_fixtures.AgentSessionRuntimeTests.wire_jobs

    async def asyncSetUp(self):
        self.wire_jobs()
        self.refs = ConversationReferenceAuthority(self.root / "workbench-refs.key", instance_id="fixture")
        self.engine.owner_private_policy = OwnerPrivateSessionPolicy(enabled=True, master_qq="12345",
            references=self.refs, manager=self.engine.memcore_manager, store=self.engine.store)
        self.engine.memory_read_policy = MemoryReadPolicy(store=self.engine.store, bot_id="fixture", master_qq="12345",
            enabled=lambda: True, resolve_origin=self.refs.resolve, key=b"w" * 32,
            private_policy=self.engine.owner_private_policy)
        inbox = SessionInboxStore(self.root / "workbench-inbox.db")
        self.engine.session_inbox_store = inbox
        self.queue = DurableSessionWorkQueue(inbox)
        self.inbound = _Inbound()
        self.workbench = DesktopWorkbench(engine=self.engine, queue=self.queue, references=self.refs,
                                          turn_requests=self.inbound)
        self.engine.desktop_workbench = self.workbench
        self.engine.agent_reply_senders.register("desktop_workbench", build_workbench_reply_sender(self.workbench))
        self.identity = {"real_user_id": "master", "user_id": "desktop-fixture", "character_pack_id": "cecilia"}
        self.scope = self.workbench.scope(self.identity)
        self.auth = DesktopConversationAuth(AdminWriteAuth(token="test-admin", require_token=True,
            allow_loopback_without_token=False), route_prefix="/api/bots/fixture")
        self.headers = {"X-Akane-Desktop-Chat-Token": self.auth.issue()["token"]}
        app = FastAPI()
        app.include_router(build_workbench_router(service=self.workbench, auth=self.auth), prefix="/api/bots/fixture")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture.invalid")
        self.addAsyncCleanup(self.client.aclose)

    async def asyncTearDown(self):
        self.queue.request_shutdown()
        await self.queue.close(timeout=3)

    def seed_card(self, profile, session, character, memory_id, summary):
        system = self.engine.memcore_manager._get_system(profile_user_id=profile, session_id=session,
                                                        character_pack_id=character)
        raw_id = memory_id + "-source"
        system.store.add_message(namespace=system.namespace, source_id=raw_id, role="user", timestamp=100,
                                 content="Raw source must stay out of the selected summary.")
        system.store.add_summary(namespace=system.namespace, record={"summary_id": memory_id, "timestamp": 300,
            "memory_title": "Fixture field notes", "diary_summary": summary, "source_ids": [raw_id]})

    async def post(self, path, *, headers=None, **body):
        return await self.client.post("/api/bots/fixture/workbench" + path, json={**self.identity, **body},
                                      headers=self.headers if headers is None else headers)

    async def run_role(self, message, request_id, **body):
        completed = len(self.inbound.completed)
        receipt = await self.post("/messages", message=message, request_id=request_id, **body)
        self.assertEqual(receipt.status_code, 202, receipt.text)
        for _ in range(500):
            if len(self.inbound.completed) > completed:
                self.assertEqual(self.inbound.completed[-1][1]["model_status"], "completed")
                return
            await asyncio.sleep(.02)
        self.fail("Role run did not settle")

    async def run_agent(self, agent, message, request_id, **body):
        receipt = await self.post("/messages", agent_id=agent, message=message, request_id=request_id, **body)
        self.assertEqual(receipt.status_code, 202, receipt.text)
        self.assertTrue(await asyncio.to_thread(self.background.wait_idle, lane="subagents", timeout=8))
        job = self.jobs.get(receipt.json()["job_id"], owner=self.scope.owner)
        self.assertEqual(job.status, "succeeded", job)

    @staticmethod
    def wire_text(messages):
        return json.dumps(messages, ensure_ascii=False)

    def assert_first_wire(self, baseline, selected, user_text, memory_text):
        messages = selected["messages"]
        current = next(i for i, msg in enumerate(messages) if msg["role"] == "user" and user_text in str(msg["content"]))
        # The same seeded card can independently appear in automatic recall.
        self.assertFalse(any(MARKER in str(msg.get("content")) for msg in messages[:current + 1]))
        suffix = self.wire_text(messages[current + 1:])
        self.assertEqual(suffix.count(MARKER), 1, "expected exactly one explicit post-input memory block")
        self.assertEqual(suffix.count(memory_text), 1)
        self.assertNotIn("Raw source must stay out", suffix)
        self.assertEqual(baseline.get("tools"), selected.get("tools"))
        self.assertEqual([msg for msg in baseline["messages"] if msg["role"] == "system"],
                         [msg for msg in messages if msg["role"] == "system"])
        self.assertFalse(any(msg["role"] == "tool" or msg.get("tool_calls") for msg in messages))

    async def test_role_first_wire_followup_and_identity_dedup(self):
        final = {"role": "assistant", "content": '{"speech":"Completed.","emotion":"neutral"}'}
        self.wire_model([final] * 4)
        memory_id = "role-memory"
        self.seed_card("master", "master", "cecilia", memory_id,
                       ROLE_MEMORY + " Authorization: Bearer fixture-private-credential")
        pick = {"memory_id": memory_id, "conversation": "current"}
        unauthenticated = await self.post("/messages", headers={}, message="Unauthenticated", request_id="blocked",
                                          requested_memories=[pick])
        self.assertIn(unauthenticated.status_code, (401, 403))
        self.assertEqual(self.wire_requests, [])
        await self.run_role("Baseline role", "rb")
        await self.run_role("Selected role", "rs", requested_memories=[
            {**pick, "title": "Forged client title"}, {"memory_id": memory_id},
        ])
        await self.run_role("Follow up role", "rf")
        await self.run_role("Repeat selected role", "rr", requested_memories=[pick])
        self.assertEqual(len(self.wire_requests), 4)
        baseline, first, next_turn, repeat = self.wire_requests
        self.assert_first_wire(baseline, first, "Selected role", ROLE_MEMORY)
        for request in (first, next_turn, repeat):
            blocks = [str(msg.get("content")) for msg in request["messages"] if MARKER in str(msg.get("content"))]
            self.assertEqual(len(blocks), 1, "expected one persisted explicit memory block")
            self.assertEqual(blocks[0].count(MARKER), 1)
            self.assertFalse("fixture-private-credential" in blocks[0], "credential survived in the explicit memory block")
            self.assertFalse("Forged client title" in blocks[0], "unverified client title became evidence")

    async def test_working_first_wire_only_accepts_own_current_card(self):
        final = {"role": "assistant", "content": "Completed."}
        self.wire_model([final] * 3)
        created = await self.post("/sessions", name="Memory fixture", request_id="new-agent")
        self.assertEqual(created.status_code, 200, created.text)
        agent = created.json()["agent_id"]
        memory_id, group_id = "work-memory", "group-memory"
        self.seed_card(agent, agent, "", memory_id, WORK_MEMORY)
        group = "qq_group_shared_100"
        self.engine.store.add_message(profile_user_id=group, session_id=group, character_pack_id="cecilia",
            role="user", content="Trusted group fixture", memory_metadata={"client_mode": "qq_text"}, index_in_vector=False)
        self.seed_card(group, group, "cecilia", group_id, GROUP_MEMORY)
        forbidden = {"memory_id": group_id, "conversation": "group:100"}
        await self.run_agent(agent, "Baseline agent", "ab", requested_memories=[forbidden])
        await self.run_agent(agent, "Selected agent", "as", requested_memories=[{"memory_id": memory_id}, forbidden])
        await self.run_agent(agent, "Follow up agent", "af")
        self.assertEqual(len(self.wire_requests), 3)
        baseline, first, next_turn = self.wire_requests
        self.assert_first_wire(baseline, first, "Selected agent", WORK_MEMORY)
        self.assertNotIn(MARKER, self.wire_text(baseline["messages"]))
        self.assertEqual(self.wire_text(next_turn["messages"]).count(MARKER), 1)
        self.assertNotIn(GROUP_MEMORY, self.wire_text([request["messages"] for request in self.wire_requests]))
