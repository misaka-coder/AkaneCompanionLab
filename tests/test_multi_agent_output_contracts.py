"""Real handler, orchestration bridge, and TypeScript contract tests for multi-agent tools."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from capcore import CapabilityResult

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.channels.modes import ModeProfileRegistry
from companion_v01.conversation.agent_messages import (
    AgentMessageRequest,
    AgentMessageService,
    AgentReplySenders,
)
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.exposure.typescript_view import (
    render_tool_output_description,
    render_tool_spec_typescript,
)
from companion_v01.tools.handlers.agent_messages import (
    AGENT_MESSAGE_SPEC,
    AgentMessageToolHandler,
)
from companion_v01.tools.handlers.subagent import (
    MANAGE_SUBAGENTS_SPEC,
    SPAWN_SUBAGENT_SPEC,
    ManageSubagentsToolHandler,
    SpawnSubagentToolHandler,
)
from companion_v01.tools.orchestration.bridge import BridgeInvokeRequest, BridgeWaitRequest, OrchestrationBridge
from companion_v01.tools.orchestration.host import OrchestrationHostExecutor
from companion_v01.tools.protocol.schema import build_openai_native_tool_from_spec
from companion_v01.tools.results.envelopes import ToolInvocation, tool_execution_result_to_envelope
from companion_v01.model_runtime.contracts import ModelBundle, ModelExecutionTarget
from tests.test_host_subagent_jobs import _HoldingBackgroundTasks, _providers


class _FakeLlm:
    def _settings_view(self):
        return SimpleNamespace(
            subagent=SimpleNamespace(mode="inherit"),
            llm_thinking_mode="auto",
            llm_chat_max_output_tokens=2048,
        )

    def resolve_turn_execution_target(self, **_kwargs):
        return ModelExecutionTarget(
            bundle=ModelBundle(client=object(), model="gpt-test"),
            model="gpt-test",
            role="chat",
            reason="test",
        )

    def _configured_reasoning_effort(self, _bundle):
        return ""

    def chat_supports_native_tools(self, **_kwargs):
        return True


class _FakeTurnRequests:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def resolve_reference(self, _target):
        return {"channel": "desktop"}

    def submit_host_turn(self, intent):
        self.calls.append({"trace_id": intent.trace_id, "message": intent.message})
        return SimpleNamespace(ok=True, item_id="item_parent_1", status="queued", reason="")


class MultiAgentOutputContractsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = HostJobStore(Path(self.temp.name) / "jobs.db")
        self.owner = HostJobOwner("owner", "parent")
        self.runtime = HostSubagentJobRuntime(
            store=self.store,
            providers=_providers(lambda *_a, **_k: None),
            provider_name="in_process",
            background_tasks=_HoldingBackgroundTasks(),
            memory_deleter=lambda *_a, **_k: {"ok": True, "status": "deleted"},
        )
        self.modes = ModeProfileRegistry()
        self.turn_requests = _FakeTurnRequests()
        from tests.test_subagent_policy import SubagentPolicyTests
        self.engine = SimpleNamespace(
            job_store=self.store,
            tool_handlers={},
            llm=_FakeLlm(),
            owner_private_policy=SimpleNamespace(master_qq="123456"),
            agent_reply_senders=AgentReplySenders(),
            record_plugin_timeline_event=lambda payload: {"ok": True, "status": "recorded"},
            _get_project_workspace_service=lambda: None,
            _resolve_client_protocol_context=lambda payload: self.modes.resolve_from_payload(payload),
            _resolve_capability_selection=lambda **_kw: SubagentPolicyTests().selection(("project_inspect",)),
            _resolve_turn_speaker_identity=lambda _client, _pack: {"assistant_name": "塞西莉亚"},
        )
        issuer = lambda *_a, **_kw: "conv_ref_1"
        self.service = AgentMessageService(
            engine=self.engine,
            subagent_jobs=self.runtime,
            turn_requests=self.turn_requests,
            conversation_ref_issuer=issuer,
        )
        self.service.submit_host_turn = self.turn_requests.submit_host_turn
        self.engine.agent_messages = self.service
        self.spawn_handler = SpawnSubagentToolHandler(
            runtime=self.runtime,
            engine=self.engine,
            conversation_ref_issuer=issuer,
        )
        self.message_handler = AgentMessageToolHandler(service=self.service)
        self.manage_handler = ManageSubagentsToolHandler(runtime=self.runtime, engine=self.engine)
        self.handlers = {
            "spawn_subagent": self.spawn_handler,
            "agent_message": self.message_handler,
            "manage_subagents": self.manage_handler,
        }
        self._seq = 0

    def _ctx(
        self,
        *,
        client_mode: str = "desktop_pet",
        actor_id: str = "desktop:owner",
        agent_session=None,
        invocation_id: str | None = None,
    ) -> ToolExecutionContext:
        self._seq += 1
        return ToolExecutionContext(
            profile_user_id="owner",
            session_id="parent",
            now_ts=1700000000 + self._seq,
            visual_payload={},
            character_pack_id="cecilia",
            client_mode=client_mode,
            invocation_id=f"inv_{self._seq}" if invocation_id is None else invocation_id,
            current_user_source_id="u_src_1",
            agent_session=agent_session,
            request_context={"actor_stable_id": actor_id},
        )

    def _validate_via_host(self, tool_name: str, result):
        spec = self.handlers[tool_name].tool_spec()
        cap = result.capability_result
        self.assertIsInstance(cap, CapabilityResult)
        if not cap.is_error:
            violation = OrchestrationHostExecutor._validate_output_contract(
                spec=spec,
                result=result,
                task_ref="",
                job_id="",
            )
            self.assertIsNone(
                violation,
                f"{tool_name} failed output_schema validation: {violation}",
            )
        return cap

    def _make_bridge(self, ctx_factory):
        wait_calls: list[dict] = []

        def invoke_tool(req: BridgeInvokeRequest):
            handler = self.handlers[req.tool_name]
            ctx = ctx_factory()
            res = handler.execute(call={"type": req.tool_name, **req.arguments}, context=ctx)
            spec = handler.tool_spec()
            if res.capability_result is not None and not res.capability_result.is_error:
                violation = OrchestrationHostExecutor._validate_output_contract(
                    spec=spec,
                    result=res,
                    task_ref="",
                    job_id="",
                )
                if violation is not None:
                    return violation
            return res

        def wait_task(req: BridgeWaitRequest):
            wait_calls.append({"task_ref": req.task_ref, "wait_seconds": req.wait_seconds})
            raise AssertionError(f"sync multi-agent tool must never trigger bridge wait/poll: {req.task_ref}")

        bridge = OrchestrationBridge(
            invoke_tool=invoke_tool,
            wait_task=wait_task,
            cancel_task=lambda _req: {"status": "cancelled"},
        )
        return bridge, wait_calls

    def test_spawn_subagent_real_branches_and_failure_visibility(self) -> None:
        # 1. Create idle session -> status=registered
        r_idle = self.spawn_handler.execute(
            call={"type": "spawn_subagent", "label": "workerA"},
            context=self._ctx(),
        )
        cap_idle = self._validate_via_host("spawn_subagent", r_idle)
        self.assertEqual(cap_idle.status, "ok")
        self.assertTrue(cap_idle.value["ok"])
        self.assertEqual(cap_idle.value["status"], "registered")
        aid1 = cap_idle.value["agent_id"]
        self.assertTrue(aid1)

        # Native envelope must not duplicate JSON when capability_result is populated
        env = tool_execution_result_to_envelope(
            invocation=ToolInvocation(id="inv_native_1", name="spawn_subagent", arguments={"label": "workerA"}),
            result=r_idle,
        )
        self.assertEqual(env.model_feedback, r_idle.followup_context)
        self.assertEqual(json.loads(env.model_feedback), cap_idle.value)

        # 2. Resolve existing session without task -> status=resolved
        r_res = self.spawn_handler.execute(
            call={"type": "spawn_subagent", "agent_id": aid1},
            context=self._ctx(),
        )
        cap_res = self._validate_via_host("spawn_subagent", r_res)
        self.assertEqual(cap_res.status, "ok")
        self.assertEqual(cap_res.value["status"], "resolved")
        self.assertEqual(cap_res.value["agent_id"], aid1)

        # 3. Dispatch initial task -> domain status=accepted, CapabilityResult.status=ok
        r_task = self.spawn_handler.execute(
            call={"type": "spawn_subagent", "agent_id": aid1, "task": "run step 1"},
            context=self._ctx(),
        )
        cap_task = self._validate_via_host("spawn_subagent", r_task)
        self.assertEqual(cap_task.status, "ok")
        self.assertEqual(cap_task.value["status"], "accepted")
        self.assertEqual(cap_task.value["job_status"], "queued")
        self.assertTrue(cap_task.value["message_id"])

        # 4. Claim running -> steer via spawn_subagent -> domain status=steered
        claim = self.store.claim(cap_task.value["job_id"], worker_id="w1")
        self.assertTrue(claim["ok"], claim)
        r_steer = self.spawn_handler.execute(
            call={"type": "spawn_subagent", "agent_id": aid1, "task": "follow up"},
            context=self._ctx(),
        )
        cap_steer = self._validate_via_host("spawn_subagent", r_steer)
        self.assertEqual(cap_steer.status, "ok")
        self.assertEqual(cap_steer.value["status"], "steered")

        # 5. Failure branches: not found, missing invocation_id, and ambiguous name
        r_nf = self.spawn_handler.execute(
            call={"type": "spawn_subagent", "agent_id": "missing_agent"},
            context=self._ctx(),
        )
        self.assertTrue(r_nf.capability_result.is_error)
        self.assertEqual(r_nf.capability_result.reason, "subagent_not_found")
        self.assertFalse(r_nf.capability_result.has_value)

        r_no_inv = self.spawn_handler.execute(
            call={"type": "spawn_subagent", "label": "no_inv"},
            context=self._ctx(invocation_id=""),
        )
        self.assertTrue(r_no_inv.capability_result.is_error)
        self.assertEqual(r_no_inv.capability_result.reason, "subagent_admission_context_required")

        # Duplicate label -> subagent_target_ambiguous
        self.spawn_handler.execute(call={"type": "spawn_subagent", "label": "dupName"}, context=self._ctx())
        self.spawn_handler.execute(call={"type": "spawn_subagent", "label": "dupName"}, context=self._ctx())
        r_amb = self.spawn_handler.execute(
            call={"type": "spawn_subagent", "agent_id": "dupName"},
            context=self._ctx(),
        )
        self.assertTrue(r_amb.capability_result.is_error)
        self.assertEqual(r_amb.capability_result.reason, "subagent_target_ambiguous")
        self.assertIn("candidates", r_amb.capability_result.content)
        # Native followup_context stays compact <tool_use_error> for backward compatibility
        self.assertIn("<tool_use_error>子任务未启动：subagent_target_ambiguous。", r_amb.followup_context)

        # In capability_exec bridge: verify honest failure boundary (error.code set, data is None, message comes from followup_context)
        bridge, _ = self._make_bridge(lambda: self._ctx())
        amb_call = asyncio.run(bridge.call("spawn_subagent", {"agent_id": "dupName"}))
        self.assertEqual(amb_call.kind, "error")
        self.assertIsNone(amb_call.data)
        self.assertEqual(amb_call.error["code"], "subagent_target_ambiguous")
        self.assertIn("subagent_target_ambiguous", amb_call.error["message"])

    def test_agent_message_real_branches_finish_turn_and_bridge_no_wait(self) -> None:
        r_idle = self.spawn_handler.execute(call={"type": "spawn_subagent", "label": "msgWorker"}, context=self._ctx())
        aid = r_idle.capability_result.value["agent_id"]

        bridge, wait_calls = self._make_bridge(lambda: self._ctx())

        # 1. send -> subagent (dialogue) through bridge: domain status=accepted must NOT trigger wait
        c_sub = asyncio.run(bridge.call("agent_message", {
            "action": "send", "recipient": "subagent", "agent_id": aid, "body": "start work",
        }))
        self.assertEqual(c_sub.kind, "ok", c_sub)
        self.assertEqual(c_sub.status, "succeeded")
        self.assertEqual(c_sub.data["status"], "accepted")
        self.assertEqual(c_sub.data["agent_id"], aid)
        self.assertEqual(wait_calls, [])
        mid_to_sub = c_sub.data["message_id"]
        jid = c_sub.data["job_id"]

        # 2. Claim job -> running -> send steered & memory_only
        self.assertTrue(self.store.claim(jid, worker_id="w1")["ok"])
        c_steer = asyncio.run(bridge.call("agent_message", {
            "action": "send", "recipient": "subagent", "agent_id": aid, "body": "update",
        }))
        self.assertEqual(c_steer.kind, "ok", c_steer)
        self.assertEqual(c_steer.data["status"], "steered")
        self.assertEqual(wait_calls, [])

        r_mem = self.message_handler.execute(
            call={"type": "agent_message", "action": "send", "recipient": "subagent",
                  "agent_id": aid, "body": "silent note", "disposition": "memory_only", "finish_turn": True},
            context=self._ctx(),
        )
        cap_mem = self._validate_via_host("agent_message", r_mem)
        self.assertEqual(cap_mem.value["status"], "recorded")
        self.assertIs(cap_mem.value["read"], False)
        self.assertIsNotNone(r_mem.followup)
        self.assertFalse(r_mem.followup.requires_model)

        # 3. send -> parent_model from subagent via bridge: no job_id, domain status=accepted -> MUST NOT fail with missing_task_reference!
        child_session = AgentSessionScope(
            agent_id=aid,
            label="msgWorker",
            parent_profile_user_id="owner",
            parent_session_id="parent",
            parent_character_pack_id="cecilia",
            conversation_ref="conv_ref_1",
            run_id=jid,
        )
        child_bridge, child_waits = self._make_bridge(lambda: self._ctx(agent_session=child_session))
        c_parent = asyncio.run(child_bridge.call("agent_message", {
            "action": "send", "reply_to": mid_to_sub, "body": "finished part 1",
        }))
        self.assertEqual(c_parent.kind, "ok", c_parent)
        self.assertEqual(c_parent.status, "succeeded")
        self.assertEqual(c_parent.data["status"], "accepted")
        self.assertEqual(c_parent.data["item_id"], "item_parent_1")
        self.assertEqual(c_parent.data["queue_status"], "queued")
        self.assertEqual(child_waits, [])

        # 4. read while job is running AND reply.messages present -> text stripped, no bridge wait
        c_read = asyncio.run(bridge.call("agent_message", {"action": "read", "message_id": mid_to_sub}))
        self.assertEqual(c_read.kind, "ok", c_read)
        self.assertEqual(c_read.data["status"], "running")
        self.assertEqual(c_read.data["direction"], "to_subagent")
        self.assertEqual(c_read.data["reply"]["status"], "received")
        self.assertIn("messages", c_read.data["reply"])
        self.assertNotIn("text", c_read.data["reply"])
        self.assertEqual(wait_calls, [])

        # 5. Failure paths: message not found, invalid args, finish_turn not ending turn on error
        r_err = self.message_handler.execute(
            call={"type": "agent_message", "action": "send", "recipient": "subagent",
                  "agent_id": "nonexistent", "body": "hello", "finish_turn": True},
            context=self._ctx(),
        )
        self.assertTrue(r_err.capability_result.is_error)
        self.assertEqual(r_err.capability_result.reason, "subagent_not_found")
        self.assertIsNotNone(r_err.followup)
        self.assertTrue(r_err.followup.requires_model)

        c_read_miss = asyncio.run(bridge.call("agent_message", {"action": "read", "message_id": "msg_missing"}))
        self.assertEqual(c_read_miss.kind, "error")
        self.assertEqual(c_read_miss.error["code"], "agent_message_not_found")

    def test_manage_subagents_all_actions_states_partial_failure_and_qq_permissions(self) -> None:
        # Create two idle agents
        aid_a = self.spawn_handler.execute(call={"type": "spawn_subagent", "label": "Alpha"}, context=self._ctx()).capability_result.value["agent_id"]
        aid_b = self.spawn_handler.execute(call={"type": "spawn_subagent", "label": "Beta"}, context=self._ctx()).capability_result.value["agent_id"]

        bridge, wait_calls = self._make_bridge(lambda: self._ctx())

        # 1. list paginated (limit=1 -> int cursor -> next page -> None)
        c_list1 = asyncio.run(bridge.call("manage_subagents", {"action": "list", "limit": 1}))
        self.assertEqual(c_list1.kind, "ok", c_list1)
        self.assertEqual(len(c_list1.data["agents"]), 1)
        self.assertIsInstance(c_list1.data["next_cursor"], int)
        c_list2 = asyncio.run(bridge.call("manage_subagents", {"action": "list", "limit": 1, "cursor": c_list1.data["next_cursor"]}))
        self.assertEqual(c_list2.kind, "ok", c_list2)
        self.assertIsNone(c_list2.data["next_cursor"])

        # 2. view & history on idle session
        c_view_idle = asyncio.run(bridge.call("manage_subagents", {"action": "view", "agent_id": aid_a}))
        self.assertEqual(c_view_idle.kind, "ok", c_view_idle)
        self.assertEqual(c_view_idle.data["status"], "idle")
        self.assertEqual(c_view_idle.data["recovery"], {})

        c_hist_idle = asyncio.run(bridge.call("manage_subagents", {"action": "history", "agent_id": aid_a}))
        self.assertEqual(c_hist_idle.kind, "ok", c_hist_idle)
        self.assertEqual(c_hist_idle.data["entries"], [])
        self.assertEqual(c_hist_idle.data["total"], 0)
        self.assertIsNone(c_hist_idle.data["next_cursor"])

        # 3. view across queued -> running -> paused states via bridge (NEVER triggers wait!)
        admitted = self.spawn_handler.execute(
            call={"type": "spawn_subagent", "agent_id": aid_a, "task": "long job"},
            context=self._ctx(),
        ).capability_result.value
        jid = admitted["job_id"]

        c_view_q = asyncio.run(bridge.call("manage_subagents", {"action": "view", "agent_id": aid_a}))
        self.assertEqual(c_view_q.kind, "ok", c_view_q)
        self.assertEqual(c_view_q.data["status"], "queued")

        paused = self.store.control(jid, owner=self.owner, action="pause")
        self.assertTrue(paused["ok"], paused)
        c_view_p = asyncio.run(bridge.call("manage_subagents", {"action": "view", "agent_id": aid_a}))
        self.assertEqual(c_view_p.kind, "ok", c_view_p)
        self.assertEqual(c_view_p.data["status"], "paused")

        resumed = self.store.control(jid, owner=self.owner, action="resume")
        self.assertTrue(resumed["ok"], resumed)
        self.assertTrue(self.store.claim(jid, worker_id="w1")["ok"])
        c_view_r = asyncio.run(bridge.call("manage_subagents", {"action": "view", "agent_id": aid_a}))
        self.assertEqual(c_view_r.kind, "ok", c_view_r)
        self.assertEqual(c_view_r.data["status"], "running")
        self.assertEqual(wait_calls, [])

        # 4. history with real run entry
        c_hist_run = asyncio.run(bridge.call("manage_subagents", {"action": "history", "agent_id": aid_a}))
        self.assertEqual(c_hist_run.kind, "ok", c_hist_run)
        self.assertEqual(c_hist_run.data["total"], 1)
        self.assertEqual(c_hist_run.data["entries"][0]["job_id"], jid)

        # 5. archive & restore success
        c_arch = asyncio.run(bridge.call("manage_subagents", {"action": "archive", "agent_ids": [aid_b]}))
        self.assertEqual(c_arch.kind, "ok", c_arch)
        self.assertEqual(c_arch.data["results"][0]["status"], "archived")
        c_rest = asyncio.run(bridge.call("manage_subagents", {"action": "restore", "agent_ids": [aid_b]}))
        self.assertEqual(c_rest.kind, "ok", c_rest)
        self.assertEqual(c_rest.data["results"][0]["status"], "restored")

        # 6. Batch partial failure: aid_b (idle -> deleted ok) + aid_a (paused -> stop_before_delete error)
        c_part = asyncio.run(bridge.call("manage_subagents", {"action": "delete", "agent_ids": [aid_b, aid_a]}))
        self.assertEqual(c_part.kind, "error")
        self.assertIsNone(c_part.data)
        self.assertEqual(c_part.error["code"], "subagent_stop_before_delete")
        # Full per-item results JSON is preserved inside error.message!
        parsed_err = json.loads(c_part.error["message"])
        self.assertFalse(parsed_err["ok"])
        by_id = {row["agent_id"]: row for row in parsed_err["results"]}
        self.assertTrue(by_id[aid_b]["ok"])
        self.assertEqual(by_id[aid_b]["status"], "deleted")
        self.assertFalse(by_id[aid_a]["ok"])
        self.assertEqual(by_id[aid_a]["reason"], "subagent_stop_before_delete")

        # 7. QQ non-master permission failure on archive
        qq_bridge, _ = self._make_bridge(
            lambda: self._ctx(client_mode="qq_text", actor_id="qq:999999")
        )
        # Create a qq_text-scoped session first
        qq_aid = self.spawn_handler.execute(
            call={"type": "spawn_subagent", "label": "QQWorker"},
            context=self._ctx(client_mode="qq_text", actor_id="qq:123456"),
        ).capability_result.value["agent_id"]
        c_denied = asyncio.run(qq_bridge.call("manage_subagents", {"action": "archive", "agent_ids": [qq_aid]}))
        self.assertEqual(c_denied.kind, "error")
        self.assertIsNone(c_denied.data)
        self.assertEqual(c_denied.error["code"], "subagent_control_not_authorized")

    def test_typescript_return_contracts_and_native_projection(self) -> None:
        expected = {
            "spawn_subagent": (SPAWN_SUBAGENT_SPEC, "interface SpawnSubagentOutput", ("agent_id: string;", "status: string;")),
            "agent_message": (AGENT_MESSAGE_SPEC, "interface AgentMessageOutput", ("ok: boolean;", "message_id?: string;", "direction?: \"to_parent\" | \"to_subagent\";")),
            "manage_subagents": (MANAGE_SUBAGENTS_SPEC, "interface ManageSubagentsOutput", ("agents?: Array<{", "next_cursor?: number | null;", "results?: Array<{")),
        }
        for name, (spec, iface, tokens) in expected.items():
            out_desc = render_tool_output_description(spec)
            self.assertIn(iface, out_desc)
            self.assertNotIn("= unknown;", out_desc)
            for tok in tokens:
                self.assertIn(tok, out_desc)

            wire = build_openai_native_tool_from_spec(spec)
            self.assertEqual(wire["function"]["name"], name)
            self.assertIn("Return contract (TypeScript; capability_exec result.data value, not native display):", wire["function"]["description"])
            self.assertIn(iface, wire["function"]["description"])

            ts_doc = render_tool_spec_typescript(spec)
            self.assertIn(iface, ts_doc)
            self.assertIn("ToolCallResult", ts_doc)

    def test_catalog_revision_changes_when_output_schema_added(self) -> None:
        from dataclasses import replace
        from companion_v01.tools.exposure.discovery import build_capability_discovery_handlers

        class _StaticSpecHandler:
            def __init__(self, spec):
                self._spec = spec
                self.tool_type = spec.capability_id

            def tool_spec(self):
                return self._spec

        old_handlers = {
            "spawn_subagent": _StaticSpecHandler(replace(SPAWN_SUBAGENT_SPEC, output_schema={}, schema_hash="")),
            "agent_message": _StaticSpecHandler(replace(AGENT_MESSAGE_SPEC, output_schema={}, schema_hash="")),
            "manage_subagents": _StaticSpecHandler(replace(MANAGE_SUBAGENTS_SPEC, output_schema={}, schema_hash="")),
        }
        new_handlers = {
            "spawn_subagent": _StaticSpecHandler(SPAWN_SUBAGENT_SPEC),
            "agent_message": _StaticSpecHandler(AGENT_MESSAGE_SPEC),
            "manage_subagents": _StaticSpecHandler(MANAGE_SUBAGENTS_SPEC),
        }
        _, old_catalog = build_capability_discovery_handlers(old_handlers, profile_user_id="p", session_id="s")
        _, new_catalog = build_capability_discovery_handlers(new_handlers, profile_user_id="p", session_id="s")
        self.assertNotEqual(old_catalog.revision, new_catalog.revision)
        for tid in ("spawn_subagent", "agent_message", "manage_subagents"):
            self.assertNotEqual(
                old_handlers[tid].tool_spec().schema_hash,
                new_handlers[tid].tool_spec().schema_hash,
            )


if __name__ == "__main__":
    unittest.main()
