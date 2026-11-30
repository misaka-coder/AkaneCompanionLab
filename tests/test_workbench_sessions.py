"""Real Jobs/inbox/HTTP handoffs, with controlled model and channel fixtures."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
import tempfile
import threading
import unittest

from fastapi import FastAPI
import httpx

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.agent.subagents.contracts import SubagentRunResult
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.channels.desktop.auth import DesktopConversationAuth
from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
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


class _WorkbenchEngine(_Engine):
    def _get_project_workspace_service(self):
        from companion_v01.project_workspaces.service import ProjectWorkspaceService
        if not hasattr(self, "_test_projects"):
            self._test_projects = ProjectWorkspaceService(store=self.store, execution_workspace_root=self.store.base_dir.parent / "execution")
        return self._test_projects

    def __init__(self, store):
        super().__init__(store)
        self.turn_coordinator = TurnCoordinator()
        self.started = threading.Event()
        self.release = threading.Event()
        self.inputs = []

    def _resolve_payload_character_pack_id(self, payload):
        return str(payload.get("character_pack_id") or "")

    def process_turn_stream(self, payload):
        from companion_v01.agent.controls.cancellation import cancellation_requested
        self.inputs.append(dict(payload))
        self.started.set()
        while not self.release.wait(.01):
            if cancellation_requested():
                yield {"type": "final", "payload": {"status": "stopped", "speech": ""}}
                return
        yield {"type": "speech_chunk", "text": "这是原角色回合的结果。"}
        yield {"type": "final", "payload": {"speech": "这是原角色回合的结果。"}}


class WorkbenchSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = HostJobStore(self.root / "jobs.db")
        self.inbox = SessionInboxStore(self.root / "inbox.db")
        self.queue = DurableSessionWorkQueue(self.inbox)
        self.engine = _WorkbenchEngine(self.store)
        self.engine.session_inbox_store = self.inbox
        self.engine.store = MemoryStore(self.root / "conversation")
        self.background = BackgroundTaskRunner({"subagents": 1})
        self.refs = ConversationReferenceAuthority(self.root / "references.key", instance_id="test-instance")
        self.runtime = build_subagent_runtime(engine=self.engine, store=self.store,
            background_tasks=self.background, completion_publisher=None, completion_work=None,
            conversation_ref_issuer=self.refs.issue)
        self.workbench = DesktopWorkbench(engine=self.engine, queue=self.queue, references=self.refs, turn_requests=_Inbound())
        self.engine.agent_reply_senders.register("desktop_workbench", build_workbench_reply_sender(self.workbench))
        self.auth = DesktopConversationAuth(AdminWriteAuth(token="test-admin", require_token=True,
            allow_loopback_without_token=False), route_prefix="/api/bots/one")
        app = FastAPI()
        app.include_router(build_workbench_router(service=self.workbench, auth=self.auth), prefix="/api/bots/one")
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

    async def post(self, route, **body):
        return await self.client.post("/api/bots/one/workbench" + route, json={**self.identity, **body}, headers=self.headers)

    async def get(self, path, **query):
        return await self.client.get("/api/bots/one/workbench" + path,
            params={**self.identity, **query}, headers=self.headers)

    async def wait_for(self, check):
        for _ in range(300):
            value = check()
            if value:
                return value
            await asyncio.sleep(.01)
        self.fail("isolated workbench task did not settle")

    async def test_create_empty_rename_and_archive_share_original_identity(self):
        created = (await self.post("/sessions", name="开发伙伴", request_id="create-one")).json()
        self.assertTrue(created["ok"], created)
        agent_id = created["agent_id"]
        duplicate = (await self.post("/sessions", name="开发伙伴", request_id="create-one")).json()
        self.assertEqual(duplicate["agent_id"], agent_id)
        self.assertEqual(self.engine.llm.requests, [])
        self.assertEqual(self.engine.inputs, [])
        self.assertEqual((await self.get("/history", agent_id=agent_id)).json()["messages"], [])
        await self.post(f"/sessions/{agent_id}/action", action="rename", name="新的名称")
        await self.post(f"/sessions/{agent_id}/action", action="archive")
        page = (await self.get("/sessions")).json()
        self.assertEqual(page["sessions"][0]["label"], "新的名称")
        self.assertTrue(page["sessions"][0]["archived"])
        resolved = self.runtime.resolve_target("新的名称", owner=self.scope.owner,
            character_pack_id="cecilia", channel="desktop_pet")
        self.assertEqual(resolved["agent_id"], agent_id)
        await self.post(f"/sessions/{agent_id}/action", action="restore")
        self.assertFalse((await self.get("/sessions")).json()["sessions"][0]["archived"])

    async def test_tool_batch_archive_and_http_restore_share_visibility_without_deletion(self):
        import json
        from companion_v01.tools.contracts import ToolExecutionContext
        from companion_v01.tools.handlers.subagent import ManageSubagentsToolHandler
        agents = [(await self.post("/sessions", name=f"伙伴{n}", request_id=f"archive-{n}")).json()["agent_id"]
                  for n in range(2)]
        handler = ManageSubagentsToolHandler(runtime=self.runtime, engine=self.engine)
        context = ToolExecutionContext(self.scope.profile, self.scope.session, 1, {},
            character_pack_id="cecilia", client_mode="desktop_pet",
            request_context={"actor_stable_id": self.scope.actor})
        def invoke(action, **kwargs):
            return json.loads(handler.execute(call={"type": "manage_subagents", "action": action, **kwargs},
                context=context).followup_context)
        self.assertTrue(invoke("archive", agent_ids=agents)["ok"])
        self.assertEqual(invoke("list")["agents"], [])
        listed = (await self.get("/sessions")).json()["sessions"]
        self.assertEqual({item["agent_id"] for item in listed}, set(agents))
        self.assertTrue(all(item["archived"] for item in listed))
        self.assertEqual(len(invoke("list", include_archived=True)["agents"]), 2)
        await self.post(f"/sessions/{agents[0]}/action", action="restore")
        self.assertEqual(invoke("list")["agents"][0]["agent_id"], agents[0])
        self.assertTrue(invoke("restore", agent_ids=["伙伴1"])["ok"])
        self.assertFalse(any(item["archived"] for item in (await self.get("/sessions")).json()["sessions"]))
        self.assertEqual(self.engine.llm.requests, [])
        self.assertEqual(self.engine.inputs, [])

    async def test_role_submission_outlives_http_and_duplicate_does_not_rerun(self):
        response = await self.post("/messages", message="请继续处理", request_id="role-one")
        self.assertEqual(response.status_code, 202, response.text)
        receipt = response.json()
        await self.wait_for(self.engine.started.is_set)
        # No viewing HTTP request remains open while the queue's worker runs.
        self.assertEqual(self.inbox.get(receipt["run_id"]).status, "claimed")
        snapshot = (await self.get("/state")).json()
        self.assertEqual(snapshot["job_id"], receipt["run_id"])
        self.assertEqual(snapshot["status"], "running")
        duplicate = await self.post("/messages", message="请继续处理", request_id="role-one")
        self.assertEqual(duplicate.json()["status"], "duplicate")
        self.engine.release.set()
        await self.wait_for(lambda: self.inbox.get(receipt["run_id"]).status == "committed")
        self.assertEqual(len(self.engine.inputs), 1)
        events = (await self.get("/events")).json()["events"]
        self.assertEqual(sum(event["type"] == "input" for event in events), 1)
        final = next(event for event in events if event["type"] == "final")
        content = (await self.get(f"/content/{final['sequence']}")).json()
        self.assertEqual(content["text"], "这是原角色回合的结果。")

    async def test_working_agent_uses_jobs_and_durable_sender_without_a_window(self):
        def run(request, *, cancelled):
            self.engine.publish_subagent_progress(agent_id=request.child_session_id,
                run_id=request.run_id, owner=self.scope.owner,
                event={"type": "progress", "progress_id": "1", "delivery_sequence": 1, "text": "检查中。"})
            self.engine.publish_subagent_progress(agent_id=request.child_session_id,
                run_id=request.run_id, owner=self.scope.owner,
                event={"type": "final", "progress_id": "2", "delivery_sequence": 2,
                       "payload": {"speech": "检查完成。"}})
            return SubagentRunResult("succeeded", request.child_session_id, reply_text="检查完成。", summary="检查完成。")
        self.runtime.providers = _providers(run)
        created = (await self.post("/sessions", name="工作伙伴", request_id="new-agent")).json()
        agent_id = created["agent_id"]
        receipt = (await self.post("/messages", agent_id=agent_id, message="检查一下", request_id="agent-one")).json()
        self.assertTrue(receipt["ok"], receipt)
        job = await self.wait_for(lambda: (job if (job := self.store.get(receipt["run_id"], owner=self.scope.owner)).status == "succeeded" else None))
        result = await _dispatch_host_job_completion(self.engine, None, job)
        self.assertTrue(result.ok, result)
        events = (await self.get("/events", agent_id=agent_id)).json()["events"]
        self.assertTrue(any(event["type"] == "speech_segment" for event in events))
        final = next(event for event in events if event["type"] == "final")
        self.assertEqual(sum(event["type"] == "final" for event in events), 1)
        self.assertEqual(final["data"]["text"], "检查完成。")
        self.assertEqual(final["data"]["status"], "completed")

    async def test_exact_stop_token_cannot_cancel_a_successor(self):
        receipt = (await self.post("/messages", message="慢任务", request_id="slow-one")).json()
        await self.wait_for(self.engine.started.is_set)
        snapshot = (await self.get("/state")).json()
        ticket = dict(expected_execution_epoch=snapshot["execution_epoch"], expected_revision=snapshot["state_revision"])
        stopped = (await self.post("/stop", run_id=receipt["run_id"], **ticket)).json()
        self.assertTrue(stopped["ok"], stopped)
        await self.wait_for(lambda: self.inbox.get(receipt["run_id"]).status == "committed")
        again = (await self.post("/stop", run_id=receipt["run_id"], **ticket)).json()
        self.assertFalse(again["ok"])
        final = next(event for event in (await self.get("/events")).json()["events"] if event["type"] == "final")
        self.assertEqual(final["data"]["status"], "stopped")

    async def test_scope_auth_and_input_boundaries(self):
        unauthorized = await self.client.get("/api/bots/one/workbench/sessions", params=self.identity)
        self.assertEqual(unauthorized.status_code, 401)
        malformed = await self.get("/events", after="invalid")
        self.assertEqual(malformed.status_code, 422)
        invalid = await self.post("/messages", agent_id={"pretend": "parent"}, message="hello", request_id="invalid")
        self.assertEqual(invalid.status_code, 400)
        created = (await self.post("/sessions", name="私有会话", request_id="private")).json()
        other = await self.client.get("/api/bots/one/workbench/events",
            params={**self.identity, "user_id": "other", "agent_id": created["agent_id"]}, headers=self.headers)
        self.assertEqual(other.status_code, 400)


class AgentViewStoreTests(unittest.TestCase):
    def test_stream_observer_fences_attempt_in_one_write_without_decoding_job(self):
        from unittest.mock import patch
        from companion_v01.channels.desktop.workbench.sessions import WorkbenchScope

        with tempfile.TemporaryDirectory() as root:
            store = HostJobStore(Path(root) / "jobs.db")
            wb = DesktopWorkbench.__new__(DesktopWorkbench)
            wb.store = store
            scope = WorkbenchScope("owner", "session", "cecilia", "unused-ref")
            job_id = store.create(owner=scope.owner, capability_source="subagent", capability_id="spawn_subagent",
                payload={"child_session_id": "agent"}, idempotency_key="stream", argument_fingerprint="stream")["job_id"]
            def send(scope, attempt, text):
                wb.observer(scope, "agent", job_id, epoch=attempt, execution_epoch=attempt)(
                    "model_delta", {"kind": "reasoning", "text": text}, text)
            with store._connect() as connection:
                connection.execute("UPDATE host_jobs SET attempts=2 WHERE job_id=?", (job_id,))
            with patch.object(store, "get", side_effect=AssertionError("unexpected full job read")):
                send(scope, 1, "stale")
                send(WorkbenchScope("foreign", "session", "cecilia", "unused-ref"), 2, "foreign")
                send(scope, 2, "accepted")
                send(scope, 2, "accepted")  # identical replay remains idempotent
            events = store.agent_view_events(**scope.view_coordinates("agent"))["events"]
            self.assertEqual([e["data"]["text"] for e in events], ["accepted"])
            with store._connect() as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM agent_view_events").fetchone()[0], 1)

    def test_initial_input_is_resolved_from_original_jobs_for_existing_events(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "jobs.db"
            store = HostJobStore(path)
            coordinates = dict(owner=HostJobOwner("owner", "session"), character_pack_id="cecilia",
                               channel="desktop_pet", agent_id="agent")
            for sender, message_id in (("host", "job-completed:background"), ("human", "initial-human")):
                job = store.create(owner=coordinates["owner"], capability_source="subagent",
                    capability_id="spawn_subagent", character_pack_id="cecilia", channel="desktop_pet",
                    payload={"child_session_id":"agent", "sender_kind":sender, "message_id":message_id},
                    idempotency_key=message_id, argument_fingerprint=message_id)
                for request_id in (message_id if sender == "human" else "first-followup", "later-followup"):
                    store.append_agent_view_event(**coordinates, run_id=job["job_id"], event_key=request_id,
                        kind="input", data={"message_id":request_id, "text":request_id}, content=request_id)
            reopened = HostJobStore(path)
            page = reopened.agent_view_events(**coordinates, latest=True)
            self.assertEqual([event["data"]["initial_input"] for event in page["events"]],
                             [False, False, True, False])
            other = reopened.agent_view_events(**{**coordinates, "agent_id":"other"})
            self.assertEqual(other["events"], [])
            # An observation cannot borrow another Agent's original job identity.
            reopened.append_agent_view_event(**{**coordinates, "agent_id":"other"},
                run_id=job["job_id"], event_key="foreign", kind="input",
                data={"message_id": "initial-human", "initial_input": True})
            foreign = reopened.agent_view_events(**{**coordinates, "agent_id":"other"})
            self.assertFalse(foreign["events"][0]["data"]["initial_input"])
            reopened.append_agent_view_event(**{**coordinates, "agent_id":""},
                run_id="inbox-item", event_key="role", kind="input", data={"message_id":"role-request"})
            role = reopened.agent_view_events(**{**coordinates, "agent_id":""})
            self.assertTrue(role["events"][0]["data"]["initial_input"])

    def test_paging_reopen_content_and_identity_collision(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "jobs.db"
            store = HostJobStore(path)
            coordinates = dict(owner=HostJobOwner("owner", "session"), character_pack_id="cecilia",
                               channel="desktop_pet", agent_id="agent")
            for i in range(75):
                result = store.append_agent_view_event(**coordinates, run_id="run", event_key=str(i),
                    kind="tool_result", data={"index": i}, content="完整的工具返回" * 3000)
                self.assertTrue(result["ok"])
            store = HostJobStore(path)
            first = store.agent_view_events(**coordinates, limit=40)
            second = store.agent_view_events(**coordinates, after=first["cursor"], limit=40)
            self.assertEqual(len(first["events"]) + len(second["events"]), 75)
            self.assertNotIn("完整的工具返回", str(first))
            content = store.agent_view_content(first["events"][0]["sequence"], **coordinates, limit=15)
            self.assertEqual(len(content["text"]), 15)
            self.assertEqual(content["next_offset"], 15)
            collision = store.append_agent_view_event(**coordinates, run_id="run", event_key="0",
                kind="tool_result", data={"index": 0}, content="different")
            self.assertFalse(collision["ok"])
            self.assertFalse(store.agent_view_content(first["events"][0]["sequence"],
                **{**coordinates, "agent_id": "other"})["ok"])
