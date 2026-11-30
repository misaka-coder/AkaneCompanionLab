"""Workbench observations around the actual Agent loop and real MemCore fold."""
import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest

from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.channels.desktop.workbench.sessions import WorkbenchScope
from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.observations import observation_scope
from companion_v01.tools.contracts import ToolExecutionResult
from tests import test_agent_session_runtime as agent_fixtures
from tests import test_memcore_chat_prefix as memory_fixtures
from tests import test_turn_mainline_contract as turn_fixtures


class WorkbenchModelObservationTests(unittest.TestCase):
    def test_unavailable_image_model_keeps_real_failure_without_a_model_request_event(self):
        harness=turn_fixtures._Harness([])
        engine=harness.engine
        target={"status":"unavailable","reason":"multimodal_model_unavailable"}
        engine._resolve_turn_execution_target=lambda **_:target
        # Keep the original generation failure boundary; no provider is called.
        engine._stream_model_response=type(engine)._stream_model_response.__get__(engine)
        observed=[]
        with observation_scope(lambda *event:observed.append(event)):
            events=harness.run_stream(harness.payload())
        final=next(event["payload"] for event in events if event["type"]=="final")
        self.assertTrue(final["_transient_final_failure"])
        self.assertEqual(final["_multimodal_unavailable"]["reason"],"multimodal_model_unavailable")
        self.assertFalse(any(event[0]=="model_request" for event in observed))
        self.assertEqual(harness.script.generation_calls,[])


class WorkbenchSharedAgentTests(unittest.TestCase):
    setUp = agent_fixtures.AgentSessionRuntimeTests.setUp
    wire_model = agent_fixtures.AgentSessionRuntimeTests.wire_model
    wire_jobs = agent_fixtures.AgentSessionRuntimeTests.wire_jobs

    def test_workbench_human_input_reaches_shared_plugin_management_without_qq_context(self):
        from unittest.mock import Mock, patch
        from companion_v01.tools.handlers.extensions import ManageExtensionToolHandler

        self.wire_model([agent_fixtures.native("capability_invoke",
            {"capability_id": "manage_extension", "arguments": {"action": "list"}}),
            {"role": "assistant", "content": "Plugin list checked."}])
        self.wire_jobs()
        management = Mock()
        management.execute_sync.return_value = {"ok": True, "status": "active", "plugins": []}
        handler = ManageExtensionToolHandler(service=management)
        self.engine.tool_handlers["manage_extension"] = handler
        service = DesktopWorkbench(engine=self.engine,
            queue=SimpleNamespace(register_handler=lambda *a, **k: None), references=None, turn_requests=None)
        self.engine.desktop_workbench = service
        self.engine.agent_reply_senders.register("desktop_workbench", build_workbench_reply_sender(service))
        scope = WorkbenchScope("alice", "parent", "", "parent-ref")
        registered = service.sessions.create(scope, name="插件伙伴", request_id="create-plugin-agent",
            working_directory=str(self.root))
        self.assertTrue(registered["ok"], registered)
        with patch.object(handler, "execute", wraps=handler.execute) as executed:
            receipt = asyncio.run(service.submit(scope, agent_id=registered["agent_id"],
                text="查看插件列表", request_id="inspect-plugins"))
            self.assertTrue(receipt["ok"], receipt)
            self.assertTrue(self.background.wait_idle(lane="subagents", timeout=8))
        self.assertEqual(self.jobs.get(receipt["job_id"], owner=scope.owner).status, "succeeded")
        management.execute_sync.assert_called_once()
        context = executed.call_args.kwargs["context"]
        self.assertEqual(context.client_mode, "desktop_pet")
        self.assertNotIn("qq_delivery_context", context.request_context)
        self.assertEqual(context.request_context["actor_stable_id"], scope.actor)
        self.assertEqual(context.request_context["actor_profile_user_id"], scope.profile)
        self.assertEqual(context.agent_session.agent_id, registered["agent_id"])
        tool_messages = [item for item in self.wire_requests[-1]["messages"] if item["role"] == "tool"]
        self.assertIn('"ok":true', tool_messages[-1]["content"])

    def test_actual_driver_observes_tools_and_final_in_original_desktop_session(self):
        self.wire_model([agent_fixtures.native("web_search",{"query":"verify"}),
            {"role":"assistant","content":"完成核对。\n\n```python\nvalue = 42\n```"}])
        self.request=replace(self.request,execution_context={**self.request.execution_context,"client_mode":"desktop_pet"})
        self.wire_jobs()
        service=DesktopWorkbench(engine=self.engine,queue=SimpleNamespace(register_handler=lambda *a,**k:None),references=None,turn_requests=None)
        self.engine.desktop_workbench=service
        self.engine.agent_reply_senders.register("desktop_workbench",build_workbench_reply_sender(service))
        scope=WorkbenchScope("alice","parent","","parent-ref")
        self.engine.tool_handlers["web_search"].execute=lambda **kwargs:ToolExecutionResult(
            tool_type="web_search",followup_context="checked actual shared handler")
        receipt=self.runtime.submit(owner=scope.owner,task="核对",label="工作伙伴",working_directory=str(self.root),
            allowed_tools=("web_search",),model=self.request.model,reasoning_effort="high",
            execution_context=dict(self.request.execution_context),conversation_ref="parent-ref",channel="desktop_pet",
            sender_kind="human",sender_id="desktop:alice",idempotency_key="actual-workbench",
            reply_delivery={"channel":"desktop_workbench","context":{"profile":"alice","session":"parent","character":""}})
        self.assertTrue(receipt["ok"],receipt)
        self.assertTrue(self.background.wait_idle(lane="subagents",timeout=8))
        job=self.jobs.get(receipt["job_id"],owner=scope.owner)
        self.assertEqual(job.status,"succeeded")
        self.assertTrue(asyncio.run(_dispatch_host_job_completion(self.engine,None,job)).ok)
        events=service.events(scope,receipt["agent_id"])["events"]
        self.assertIn("tool_start",[e["type"] for e in events])
        self.assertIn("tool_result",[e["type"] for e in events])
        self.assertIn("model_request",[e["type"] for e in events])
        starts=[e for e in events if e["type"]=="model_start"]
        ends=[e for e in events if e["type"]=="model_end"]
        self.assertEqual(len(starts),2)
        self.assertEqual({e["data"]["request_id"] for e in starts},{e["data"]["request_id"] for e in ends})
        finals=[e for e in events if e["type"]=="final"]
        self.assertEqual(len(finals),1)
        self.assertIn("```python",finals[0]["data"]["text"])
        self.assertEqual(service.events(scope,"")["events"],[])


    def test_silent_room_wake_stores_one_final_only_in_original_child_view(self):
        text = "这是工作会话的回复。" * 120
        self.wire_model([{"role": "assistant", "content": text}])
        self.request = replace(self.request, execution_context={**self.request.execution_context, "client_mode": "desktop_pet"})
        self.wire_jobs()
        service = DesktopWorkbench(engine=self.engine, queue=SimpleNamespace(register_handler=lambda *a, **k: None),
            references=None, turn_requests=None)
        self.engine.desktop_workbench = service
        scope = WorkbenchScope("alice", "parent", "", "parent-ref")
        receipt = self.runtime.submit(owner=scope.owner, task="在工作会话回我", label="工作伙伴", working_directory=str(self.root),
            allowed_tools=("web_search",), model=self.request.model, reasoning_effort="high", execution_context=dict(self.request.execution_context),
            conversation_ref="parent-ref", channel="desktop_pet", sender_kind="host", sender_id="host.collaboration",
            message_id="room-wake:wake-1", input_record={"_room_wake": {"room_id": "room-1", "wake_id": "wake-1"}},
            idempotency_key="wake-1", reply_delivery={},
            completion_mode="silent", separate_turn=True)
        self.assertTrue(receipt["ok"], receipt)
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=8))
        child, run = receipt["agent_id"], receipt["job_id"]
        job = self.jobs.get(run, owner=scope.owner)
        self.assertEqual((job.status, job.completion_mode), ("succeeded", "silent"))
        def finals():
            return [e for e in service.events(scope, child)["events"] if e["type"] == "final"]
        final, = finals()
        self.assertEqual(final["run_id"], run)
        self.assertEqual(final["data"]["text"], text[:1000])
        self.assertEqual(service.content(scope, child, final["sequence"])["text"], text)
        observer = service.observer(scope, child, run, epoch=job.recovery_epoch, execution_epoch=job.attempts)
        observer("room_wake_final", {}, text)
        self.assertEqual(finals(), [final])
        self.assertEqual(service.events(scope, "")["events"], [])


class WorkbenchCompactionEvidenceTests(unittest.TestCase):
    setUp = memory_fixtures.PrefixManagerTests.setUp
    scope = memory_fixtures.PrefixManagerTests.scope
    tools = memory_fixtures.PrefixManagerTests.tools
    context = memory_fixtures.PrefixManagerTests.context
    capture = memory_fixtures.PrefixManagerTests.capture

    def test_measured_tool_card_compaction_preserves_durable_full_tool_body(self):
        store=HostJobStore(Path(self.temp.name)/"display.db")
        coordinates=dict(owner=HostJobOwner(self.scope["profile_user_id"],self.scope["session_id"]),
            character_pack_id=self.scope["character_pack_id"],channel="desktop_pet",agent_id="")
        body="verified original output "*4000
        self.tools(identifier="actual-operation",body=body)
        saved=store.append_agent_view_event(**coordinates,run_id=self.turn_id,event_key="actual-operation",kind="tool_result",
            data={"call_ref":"actual-operation","tool_type":"lookup"},content=body)
        context,payloads=self.context()
        before = memory_fixtures.measure_main(self, context, payloads, tokens=200_000)
        self.llm._create_completion.return_value = memory_fixtures.tool_card_handoff_stream()
        observed=[]
        with observation_scope(lambda *event:observed.append(event)):
            stats=self.manager.compact_due_sync(provider_profile="openai_chat",**self.scope)["stats"]
        self.assertFalse(any(event[0] in {"model_start","model_end"} for event in observed))
        self.assertEqual(stats["compaction_stage"], "tool_cards", stats)
        self.assertEqual(stats["status"], "compacted", stats)
        after = self.capture(*self.context())
        self.assertIn(body.strip(), str(before.messages))
        self.assertIn("compact_reloadable", str(after.payload["messages"]))
        self.assertNotIn(body.strip(), str(after.payload["messages"]))
        reconstructed=""
        while True:
            page=store.agent_view_content(saved["sequence"],**coordinates,offset=len(reconstructed),limit=16000)
            reconstructed+=page["text"]
            if page["next_offset"] is None:break
        self.assertEqual(reconstructed,body)
        self.assertNotIn(body,repr(store.agent_view_events(**coordinates)))
