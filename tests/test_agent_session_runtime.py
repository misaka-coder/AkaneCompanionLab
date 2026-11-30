"""Working sessions enter the real shared loop, Jobs and request observers."""
from dataclasses import asdict, replace
import asyncio
import json
import threading
import unittest
from unittest.mock import patch

import httpx
from openai import OpenAI

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.contracts import AgentSessionConfig, AgentSessionScope
from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.agent.subagents.model_route import model_route_fingerprint
from companion_v01.tools.contracts import ToolExecutionContext, ToolExecutionResult
from companion_v01.tools.definitions.browser import WEB_SEARCH_TOOL_SPEC
from tests import test_subagent_engine as fixtures


def native(name, arguments, identifier="same-call"):
    return {"role": "assistant", "content": None, "tool_calls": [{"id": identifier,
        "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}


class AgentSessionRuntimeTests(unittest.TestCase):
    setUp = fixtures.SubagentEngineTests.setUp

    def wire_model(self, outcomes, *, usage_by_request=None):
        self.wire_requests = []
        def respond(request):
            payload = json.loads(request.content)
            self.wire_requests.append(payload)
            outcome = outcomes.pop(0)
            message = outcome(payload) if callable(outcome) else outcome
            index = len(self.wire_requests)
            return fixtures.http_completion(payload, message, index=index, usage=(usage_by_request or {}).get(index))
        client = OpenAI(api_key="fixture", base_url="http://fixture.invalid/v1", max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(respond)))
        self.addCleanup(client.close)
        client._akane_protocol = "openai"
        bundle = ModelBundle(client, "deepseek-fixture")
        with patch.object(LLMRuntime, "_build_chat_bundle", return_value=bundle), \
             patch.object(LLMRuntime, "_build_aux_bundle", return_value=bundle), \
             patch.object(LLMRuntime, "_build_memcore_summary_bundle", return_value=bundle), \
             patch.object(LLMRuntime, "_build_vision_bundle", return_value=None):
            self.engine.llm = LLMRuntime(settings=BotSettingsView(), log_dir=self.root / "wire-logs")
        target = self.engine.llm.resolve_turn_execution_target(has_real_images=False)
        self.request = replace(self.request, model=target.model, execution_context={
            **self.request.execution_context, "client_mode": "qq_text", "actor_stable_id": "qq:101",
            "authorization_profile_user_id": "alice", "route_fingerprint": model_route_fingerprint(target)})

    def wire_jobs(self):
        self.background = BackgroundTaskRunner({"subagents": 2, "host-jobs": 2})
        self.addCleanup(self.background.close)
        self.jobs = HostJobStore(self.root / "shared-jobs.db")
        self.terminals = []
        self.tools = HostToolJobRuntime(engine=self.engine, store=self.jobs, background_tasks=self.background,
            terminal_callback=lambda job: self.terminals.append(job) or True)
        self.engine.host_tool_jobs, self.engine.job_store = self.tools, self.jobs
        self.runtime = build_subagent_runtime(engine=self.engine, store=self.jobs, background_tasks=self.background,
            completion_publisher=self.tools.publish_completion, completion_work=self.tools.completion_work,
            conversation_ref_issuer=lambda _: "parent-ref")
        self.sent = []
        self.engine.agent_reply_senders.register("qq", lambda **kwargs: self.sent.append(kwargs) or {"ok": True, "status": "sent"})
        self.owner = HostJobOwner("alice", "parent")

    def submit(self, task="First task", **kwargs):
        return self.runtime.submit(owner=self.owner, task=task, label=task,
            working_directory=str(self.root), allowed_tools=("web_search",), model=self.request.model,
            reasoning_effort="high", execution_context=dict(self.request.execution_context),
            conversation_ref="parent-ref", channel="qq_text", sender_kind="human", sender_id="qq:101",
            reply_delivery={"channel": "qq", "context": {"target_id": 101}}, **kwargs)

    def test_late_background_is_read_once_by_original_agent_after_another_agent_runs(self):
        tool_thought = "Reason about tool selection. "
        final_thought = "Reason about what to report. "
        self.wire_model([{**native("web_search", {"query": "slow", "background": True}),
                          "reasoning_content": tool_thought},
            {"role": "assistant", "content": "Work continues in the background.", "reasoning_content": final_thought},
            {"role": "assistant", "content": "Other session answered."},
            {"role": "assistant", "content": "The late result is verified."}])
        self.wire_jobs()
        release = threading.Event()
        self.addCleanup(release.set)
        handler = self.engine.tool_handlers["web_search"]
        handler.tool_spec = lambda: replace(WEB_SEARCH_TOOL_SPEC, execution_class="long_task")
        def execute(**_kwargs):
            self.assertTrue(release.wait(5))
            return ToolExecutionResult(tool_type="web_search", followup_context="late original result")
        handler.execute = execute
        first = self.submit(idempotency_key="first")
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=4))
        self.assertEqual(self.jobs.get(first["job_id"], owner=self.owner).status, "succeeded")
        other = self.submit("Other task", idempotency_key="other")
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=4))
        self.assertNotEqual(first["agent_id"], other["agent_id"])
        release.set()
        self.assertTrue(self.background.wait_idle(lane="host-jobs", timeout=4))
        self.assertTrue(self.background.wait_idle(lane="host-job-completions", timeout=4))
        late = next(job for job in self.terminals if job.capability_source == "tool")
        self.assertFalse(late.model_consumed_by)
        resumed = asyncio.run(_dispatch_host_job_completion(self.engine, None, late))
        self.assertTrue(resumed.ok, resumed)
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=4))
        current = self.jobs.get(late.job_id, owner=self.owner)
        self.assertTrue(current.model_consumed_by, current)
        self.assertEqual(len(self.wire_requests), 4)
        self.assertNotIn(tool_thought, str(self.wire_requests[2]["messages"]))
        self.assertNotIn(final_thought, str(self.wire_requests[2]["messages"]))
        replayed = [message.get("reasoning_content") for message in self.wire_requests[-1]["messages"]]
        self.assertIn(tool_thought, replayed)
        self.assertIn(final_thought, replayed)
        self.assertIn("late original result", str(self.wire_requests[-1]["messages"]))
        self.assertNotIn("Other session answered", str(self.wire_requests[-1]["messages"]))
        repeat = asyncio.run(_dispatch_host_job_completion(self.engine, None, late))
        self.assertTrue(repeat.ok, repeat)
        self.assertEqual(repeat.status, "consumed")
        self.assertEqual(len(self.wire_requests), 4)
        self.assertEqual(len(self.jobs.subagent_session_record(first["agent_id"], owner=self.owner)["runs"]), 2)
        self.assertEqual(len(self.jobs.subagent_session_record(other["agent_id"], owner=self.owner)["runs"]), 1)

    def test_same_tool_call_id_in_different_agents_executes_each_and_cannot_consume_sibling(self):
        self.wire_model([native("web_search", {"query": "first"}), {"role": "assistant", "content": "First done."},
            native("web_search", {"query": "second"}), {"role": "assistant", "content": "Second done."}])
        self.wire_jobs()
        executed = []
        handler = self.engine.tool_handlers["web_search"]
        handler.execute = lambda **kwargs: executed.append(kwargs["context"].agent_session.agent_id) or ToolExecutionResult(
            tool_type="web_search", followup_context="result:" + kwargs["call"]["query"])
        first = self.submit(idempotency_key="a")
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=4))
        second = self.submit(idempotency_key="b")
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=4))
        self.assertEqual(executed, [first["agent_id"], second["agent_id"]])
        self.assertIn("result:second", str(self.wire_requests[-1]["messages"]))
        self.assertNotIn("result:first", str(self.wire_requests[-1]["messages"]))

    def test_consumed_completion_in_mailbox_does_not_restart_a_streamed_final(self):
        notices = []

        def reply_with_queued_notice(payload):
            self.assertIn("already included result", str(payload["messages"]))
            job = self.jobs.pending_completions(capability_source="tool")[0]
            self.assertFalse(job.model_consumed_by)
            receipt = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
            self.assertTrue(receipt.ok, receipt)
            notices.append(job)
            return {"role": "assistant", "content": "The requested answer is complete."}

        self.wire_model([native("web_search", {"query": "ready"}), reply_with_queued_notice,
                         {"role": "assistant", "content": "Unexpected duplicate answer."}])
        self.wire_jobs()
        self.engine.tool_handlers["web_search"].execute = lambda **kwargs: ToolExecutionResult(
            tool_type="web_search", followup_context="already included result")
        admitted = self.submit(idempotency_key="completion-during-final")
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=6))
        job = self.jobs.get(admitted["job_id"], owner=self.owner)
        self.assertEqual(job.status, "succeeded", job)
        self.assertTrue(self.jobs.get(notices[0].job_id, owner=self.owner).model_consumed_by)
        self.assertEqual(len(self.wire_requests), 2, "an acknowledged result must not create a third model request")
        self.assertEqual(job.result_summary, "The requested answer is complete.")
        self.assertEqual(self.jobs.pending_subagent_inputs(job.job_id, owner=self.owner), [])

    def test_cancelled_completion_in_mailbox_does_not_restart_a_streamed_final(self):
        notices = []

        def reply_with_queued_notice(payload):
            job = self.jobs.pending_completions(capability_source="tool")[0]
            receipt = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
            self.assertTrue(receipt.ok, receipt)
            self.jobs.request_cancel(job.job_id, owner=job.owner)
            notices.append(job)
            return {"role": "assistant", "content": "The task is complete; the redundant task was cancelled."}

        self.wire_model([native("web_search", {"query": "ready"}), reply_with_queued_notice,
                         {"role": "assistant", "content": "Unexpected cancelled followup."}])
        self.wire_jobs()
        self.engine.tool_handlers["web_search"].execute = lambda **kwargs: ToolExecutionResult(
            tool_type="web_search", followup_context="already available")
        admitted = self.submit(idempotency_key="cancel-completion-during-final")
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=6))
        job = self.jobs.get(admitted["job_id"], owner=self.owner)
        self.assertEqual(job.status, "succeeded", job)
        self.assertEqual(len(notices), 1)
        self.assertEqual(len(self.wire_requests), 2)
        self.assertEqual(self.jobs.pending_subagent_inputs(job.job_id, owner=self.owner), [])

    def test_common_sync_entry_accepts_plain_text_and_native_tools_without_json_repair(self):
        from companion_v01.agent.subagents.inputs import session_payload
        self.wire_model([native("web_search", {"query": "verify"}),
            {"role": "assistant", "content": "Checked source.\n\n```python\nanswer = 42\n```"}])
        scope = AgentSessionScope(self.request.child_session_id, "研究", "alice", "parent", "",
            conversation_ref="parent-ref", working_directory=str(self.root))
        target = self.engine.llm.resolve_turn_execution_target(has_real_images=False)
        config = AgentSessionConfig(scope, self.engine.llm, target, "Work with native tools and ordinary text.")
        result = self.engine._process_turn_scoped(session_payload(self.request, config))
        self.assertEqual(result["speech"], "Checked source.\n\n```python\nanswer = 42\n```")
        self.assertEqual(len(self.wire_requests), 2)
        self.assertTrue(all(not request.get("stream", False) and "response_format" not in request for request in self.wire_requests))
        self.assertIn("tool_call_id", str(self.wire_requests[-1]["messages"]))

    def test_empty_spawn_registration_is_idempotent_only_within_its_sender_agent(self):
        self.wire_jobs()
        handler = self.engine.tool_handlers["spawn_subagent"]
        context = ToolExecutionContext("alice", "parent", 1, {}, client_mode="qq_text",
            current_user_source_id="same-source", invocation_id="same-native-call")
        contexts = [context]
        for label in ("研究", "编程"):
            source = self.runtime.register(owner=self.owner, label=label, character_pack_id="", channel="qq_text",
                actor_id="qq:101", idempotency_key=label, conversation_ref="parent-ref")
            self.assertTrue(source["ok"], source)
            scope = AgentSessionScope(source["agent_id"], label, "alice", "parent", "", conversation_ref="parent-ref")
            contexts.append(replace(context, agent_session=scope))
        targets = []
        for sender_context in contexts:
            first = handler.execute(call={"type": "spawn_subagent", "label": "新助手"}, context=sender_context)
            receipt = json.loads(first.followup_context)
            self.assertTrue(receipt["ok"], receipt)
            targets.append(receipt["agent_id"])
            repeated = handler.execute(call={"type": "spawn_subagent", "label": "新助手"}, context=sender_context)
            duplicate = json.loads(repeated.followup_context)
            self.assertTrue(duplicate["ok"], duplicate)
            self.assertTrue(duplicate["duplicate"], duplicate)
            self.assertEqual(duplicate["agent_id"], receipt["agent_id"])
        self.assertEqual(len(set(targets)), 3)
        self.assertEqual(self.engine.llm.requests, [])

    def test_silent_and_revoked_completions_use_own_timeline_without_waking_a_model(self):
        self.wire_model([])
        self.wire_jobs()
        scope = AgentSessionScope("working-fixture", "研究", "alice", "parent", "", conversation_ref="parent-ref")
        for reason in ("silent", "revoked"):
            with self.subTest(reason=reason):
                created = self.jobs.create(owner=self.owner, capability_source="tool", capability_id="web_search",
                    payload={"agent_session": asdict(scope), "followup": {"default": "none" if reason == "silent" else "required"}},
                    idempotency_key=reason, argument_fingerprint=reason, channel="qq_text", delivery_target="parent-ref",
                    completion_mode="agent", memory_mode="timeline")
                claim = self.jobs.claim(created["job_id"], worker_id="fixture")
                self.assertTrue(self.jobs.succeed(created["job_id"], claim_token=claim["claim_token"],
                    result_summary="terminal:" + reason)["ok"])
                if reason == "revoked":
                    self.jobs.revoke_job_capability(created["job_id"], owner=self.owner)
                job = self.jobs.get(created["job_id"], owner=self.owner)
                result = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
                self.assertTrue(result.ok, result)
                self.assertEqual(result.delivery_status, "not_requested")
        self.assertFalse(self.wire_requests)
        self.assertFalse(self.sent)
        own = self.engine.memcore_manager.build_context_projection(provider_profile="openai_chat", **scope.memory_coordinates)
        parent = self.engine.memcore_manager.build_context_projection(provider_profile="openai_chat", **scope.parent_coordinates)
        self.assertIn("terminal:silent", str(own))
        self.assertIn("terminal:revoked", str(own))
        self.assertNotIn("terminal:silent", str(parent))

    def test_direct_background_artifact_keeps_explicit_mode_and_delivery_receipt(self):
        self.wire_model([])
        self.wire_jobs()
        scope = AgentSessionScope("working-fixture", "研究", "alice", "parent", "", conversation_ref="parent-ref")
        event = {"type": "generated_file_ready", "generated_file": {
            "generated_id": "generated::fixture", "generated_handle": "gen_fixture"},
            "send_to_user": True, "delivery_mode": "voice"}
        created = self.jobs.create(owner=self.owner, capability_source="tool", capability_id="fixture_media",
            payload={"agent_session": asdict(scope), "followup": {"default": "none"},
                     "reply_delivery": {"channel": "qq", "context": {"target_id": 101}}},
            idempotency_key="media", argument_fingerprint="media", channel="qq_text", delivery_target="parent-ref",
            completion_mode="agent", memory_mode="current_turn")
        claim = self.jobs.claim(created["job_id"], worker_id="fixture")
        self.assertTrue(self.jobs.succeed(created["job_id"], claim_token=claim["claim_token"],
            result={"tool_result": {"stream_events": [event]}})["ok"])
        job = self.jobs.get(created["job_id"], owner=self.owner)
        for _ in range(2):
            result = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
            self.assertTrue(result.ok, result)
        self.assertFalse(self.wire_requests)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["deliveries"], [{"handle": "gen_fixture", "delivery_mode": "voice"}])
        self.assertEqual(self.jobs.get(job.job_id, owner=self.owner).delivery_receipt["model_status"], "not_requested")

    def test_plugin_artifact_event_delivers_during_tools_and_is_not_repeated_at_final(self):
        self.wire_model([native("web_search", {"query": "produce"}), {"role": "assistant", "content": "File sent."}])
        self.wire_jobs()
        # The channel port owns idempotent sends from durable receipts. A stub
        # that only returns aggregate ok cannot model the real retry contract.
        def send(**kwargs):
            receipts = dict((kwargs.get("prior_delivery") or {}).get("file_receipts") or {})
            pending = [item for item in kwargs.get("deliveries") or [] if not receipts.get(item["handle"], {}).get("ok")]
            self.sent.append({**kwargs, "deliveries": pending})
            for item in pending:
                receipts[item["handle"]] = {"ok": True}
            return {"ok": True, "status": "sent", "file_receipts": receipts}
        self.engine.agent_reply_senders.register("qq", send)
        self.engine.tool_handlers["web_search"].execute = lambda **_: ToolExecutionResult(tool_type="web_search",
            followup_context="Artifact is ready.", stream_events=[{"type": "generated_file_ready",
                "generated_file": {"generated_id": "generated::fixture", "generated_handle": "gen_fixture"},
                "send_to_user": True, "delivery_mode": "both"}])
        submitted = self.submit(idempotency_key="plugin-file")
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=4))
        job = self.jobs.get(submitted["job_id"], owner=self.owner)
        self.assertEqual(job.status, "succeeded", job)
        result = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
        self.assertTrue(result.ok, result)
        file_sends = [item for item in self.sent if item.get("deliveries")]
        self.assertEqual(len(file_sends), 1, self.sent)
        self.assertEqual(file_sends[0]["deliveries"][0]["handle"], "gen_fixture")
        self.assertEqual(file_sends[0]["deliveries"][0]["delivery_mode"], "both")
        self.assertEqual(job.result["deliveries"][0]["handle"], "gen_fixture")

    def test_completion_revoked_after_admission_does_not_start_queued_model(self):
        from tests.test_agent_messages import _HoldingBackgroundTasks
        self.wire_model([])
        self.wire_jobs()
        # Register the session, then hold the resumed model before execution.
        registered = self.runtime.register(owner=self.owner, label="研究", character_pack_id="", channel="qq_text",
            actor_id="qq:101", idempotency_key="register", conversation_ref="parent-ref")
        self.assertTrue(registered["ok"], registered)
        self.runtime.background_tasks = _HoldingBackgroundTasks()
        scope = AgentSessionScope(registered["agent_id"], "研究", "alice", "parent", "", conversation_ref="parent-ref")
        created = self.jobs.create(owner=self.owner, capability_source="tool", capability_id="web_search",
            payload={"agent_session": asdict(scope)}, idempotency_key="late", argument_fingerprint="late",
            channel="qq_text", delivery_target="parent-ref", completion_mode="agent", memory_mode="current_turn")
        claim = self.jobs.claim(created["job_id"], worker_id="fixture")
        self.assertTrue(self.jobs.succeed(created["job_id"], claim_token=claim["claim_token"], result_summary="Late result.")["ok"])
        job = self.jobs.get(created["job_id"], owner=self.owner)
        result = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
        self.assertTrue(result.ok, result)
        self.jobs.revoke_job_capability(job.job_id, owner=self.owner)
        record = self.jobs.subagent_record(scope.agent_id, owner=self.owner, character_pack_id="", channel="qq_text")
        self.runtime._run(record["job"].job_id)
        self.assertFalse(self.wire_requests)
        self.assertFalse(self.sent)

    def test_open_working_turn_pins_the_handoff_to_the_measured_request_boundary(self):
        rules_path = self.root / "AGENTS.md"
        rules_path.write_text("COMPACTION_RULE_V1: preserve the project contract.", encoding="utf-8")
        manager = self.engine.memcore_manager
        manager._memory_config = replace(manager._memory_config, compaction_request_mode="chat_prefix")
        summarized = threading.Event()
        forks = []
        evidence = "verified-source-detail"
        large = (evidence + " ") * 5000
        handoff = "Source reviewed; continue the second check."

        def summarize(**kwargs):
            forks.append(kwargs["chat_prefix"])
            summarized.set()
            return {"tool_card_handoff": handoff}

        self.wire_model([
            native("web_search", {"query": "first"}),
            native("web_search", {"query": "second"}, identifier="second-call"),
            native("web_search", {"query": "third"}, identifier="third-call"),
            {"role": "assistant", "content": "All checks completed."},
        ], usage_by_request={2: {"prompt_tokens": 200_000, "completion_tokens": 1, "total_tokens": 200_001}})
        manager.llm = self.engine.llm
        handler = self.engine.tool_handlers["web_search"]
        def execute(**kwargs):
            query = kwargs["call"]["query"]
            if query == "first":
                rules_path.write_text("COMPACTION_RULE_V2: only for the next run.", encoding="utf-8")
                return ToolExecutionResult(tool_type="web_search", followup_context=large)
            if query == "second":
                self.assertTrue(summarized.wait(4), "level one did not start after measured usage")
                with manager._lock:
                    futures = tuple(manager._background_compactions.values())
                for future in futures:
                    future.result(timeout=4)
            return ToolExecutionResult(tool_type="web_search", followup_context=f"{query} result")

        handler.execute = execute
        with patch.object(LLMRuntime, "call_memcore_prefix_json", side_effect=summarize):
            result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(len(forks), 1)
        measured, first_after, last = [request["messages"] for request in self.wire_requests[1:]]
        self.assertGreater(str(measured).count(evidence), 1_000)
        self.assertIn("compact_reloadable", str(first_after))
        self.assertIn("second result", str(first_after))
        self.assertIn("third result", str(last))
        self.assertLess(str(last).count(evidence), 10)
        self.assertEqual(last[:len(first_after)], first_after)
        note_index, = (i for i, message in enumerate(last) if handoff in str(message.get("content")))
        second_index = next(i for i, message in enumerate(last) if message.get("tool_call_id") == "second-call")
        self.assertLess(note_index, second_index)
        systems = [[m for m in request['messages'] if m['role']=='system'] for request in self.wire_requests]
        self.assertTrue(all(system == systems[0] for system in systems))
        self.assertIn('COMPACTION_RULE_V1',str(systems[-1]))
        self.assertNotIn('COMPACTION_RULE_V2',str(systems[-1]))
        parent = manager.build_context_projection(provider_profile="openai_chat", profile_user_id="alice",
            session_id="parent", character_pack_id="")
        self.assertNotIn("Source reviewed", str(parent))

    def test_pause_resume_and_stop_use_the_shared_coordinator_only_for_that_agent(self):
        from concurrent.futures import ThreadPoolExecutor
        gate, reached = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        def at_model(_kwargs):
            reached.set()
            self.assertTrue(gate.wait(4))
            return fixtures.response({"text": "Done."})
        self.engine.llm.responses = [at_model]
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.driver, self.request, cancelled=lambda: False)
            self.assertTrue(reached.wait(2))
            self.assertTrue(self.driver.control(self.request.child_session_id, "pause")["ok"])
            gate.set()
            self.assertFalse(future.done())
            self.assertTrue(self.driver.control(self.request.child_session_id, "resume")["ok"])
            self.assertEqual(future.result(timeout=3).status, "succeeded")
        reached.clear()
        gate.clear()
        self.engine.llm.responses = [at_model]
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.driver, self.request, cancelled=lambda: False)
            self.assertTrue(reached.wait(2))
            self.assertTrue(self.driver.control(self.request.child_session_id, "stop")["ok"])
            gate.set()
            self.assertEqual(future.result(timeout=3).status, "cancelled")
        self.engine.llm.responses = [fixtures.response({"text": "Independent session is healthy."})]
        other = replace(self.request, child_session_id="subagent_" + "e" * 32)
        self.assertEqual(self.driver(other, cancelled=lambda: False).status, "succeeded")
