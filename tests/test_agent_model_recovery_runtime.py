"""Original Jobs + real Agent assembly/HTTP adapter/MemCore recovery, no external IO."""
from dataclasses import replace
import asyncio
import json
import time
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from openai import OpenAI

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.subagents.recovery import next_checkpoint, RouteReferenceRegistry, recovery_checkpoint
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.agent.subagents.model_route import model_route_fingerprint
from tests import test_subagent_engine as fixtures
from tests.test_host_subagent_jobs import _HoldingBackgroundTasks
from tests.test_agent_session_runtime import native


def responses_completion(payload, message, *, index):
    """Responses SSE with a real opaque continuation and optional parallel calls."""
    output = []
    if message.get("tool_calls"):
        output.append({"type": "reasoning", "id": f"reason-{index}", "summary": [],
                       "encrypted_content": f"fixture-continuation-{index}"})
    if message.get("content"):
        output.append({"type": "message", "id": f"message-{index}", "role": "assistant",
                       "status": "completed", "content": [{"type": "output_text",
                       "text": message["content"], "annotations": []}]})
    output.extend({"type": "function_call", "id": f"item-{call['id']}", "call_id": call["id"],
                   "name": call["function"]["name"], "arguments": call["function"]["arguments"],
                   "status": "completed"} for call in message.get("tool_calls", []))
    response = {"id": f"response-{index}", "object": "response", "created_at": 1,
                "status": "completed", "model": payload["model"], "output": output}
    if not payload.get("stream"):
        return httpx.Response(200, json=response)
    events = []
    for position, item in enumerate(output):
        if item["type"] == "function_call":
            events.append({"type": "response.output_item.added", "output_index": position,
                           "item": {**item, "arguments": ""}})
        events.append({"type": "response.output_item.done", "output_index": position, "item": item})
    events.append({"type": "response.completed", "response": response})
    body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)


class AgentModelRecoveryRuntimeTests(unittest.TestCase):
    setUp = fixtures.SubagentEngineTests.setUp

    def wire(self, outcomes, *, protocol="openai"):
        self.wire_requests = []
        def respond(request):
            payload = json.loads(request.content)
            self.wire_requests.append(payload)
            outcome = outcomes.pop(0)
            outcome = outcome(payload) if callable(outcome) else outcome
            if outcome == "503":
                return httpx.Response(503, json={"error": {"type": "server_error", "code": "server_error"}}, request=request)
            completion = responses_completion if protocol == "responses" else fixtures.http_completion
            return completion(payload, outcome, index=len(self.wire_requests))
        client = OpenAI(api_key="fixture", base_url="http://fixture.invalid/v1", max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(respond)))
        self.addCleanup(client.close)
        client._akane_protocol = protocol
        bundle = ModelBundle(client, "deepseek-fixture")
        with patch.object(LLMRuntime, "_build_chat_bundle", return_value=bundle), \
             patch.object(LLMRuntime, "_build_aux_bundle", return_value=bundle), \
             patch.object(LLMRuntime, "_build_memcore_summary_bundle", return_value=bundle), \
             patch.object(LLMRuntime, "_build_vision_bundle", return_value=None):
            self.engine.llm = LLMRuntime(settings=BotSettingsView(), log_dir=self.root / "wire-logs")
        target = self.engine.llm.resolve_turn_execution_target(has_real_images=False)
        self.request = replace(self.request, model=target.model, execution_context={
            **self.request.execution_context, "route_fingerprint": model_route_fingerprint(target),
            "actor_stable_id": "desktop:alice", "authorization_profile_user_id": "alice"})
        self.jobs = HostJobStore(self.root / "recovery-jobs.db")
        self.tasks = _HoldingBackgroundTasks()
        self.runtime = build_subagent_runtime(engine=self.engine, store=self.jobs, background_tasks=self.tasks,
            completion_publisher=None, completion_work=None, conversation_ref_issuer=lambda _: "parent-ref")
        self.addCleanup(self.runtime.request_shutdown)
        self.addCleanup(self.runtime.due_port.close)
        self.owner = HostJobOwner("alice", "parent")
        self.sent = []
        self.recovery_events = []
        self.runtime.bind_recovery_observer(lambda job, snapshot: self.recovery_events.append((job.status, snapshot)))
        self.engine.publish_subagent_progress = lambda **kwargs: self.sent.append(kwargs["event"]) or {"ok": True}

    def submit(self):
        return self.runtime.submit(owner=self.owner, task="Original task - perform the search once.",
            label="recovery fixture", working_directory=str(self.root), allowed_tools=("web_search",),
            model=self.request.model, reasoning_effort="high", execution_context=dict(self.request.execution_context),
            conversation_ref="parent-ref", channel="desktop_pet", sender_kind="human", sender_id="desktop:alice",
            idempotency_key="original-task")

    def job(self, job_id):
        return self.jobs.get(job_id, owner=self.owner)

    def restart_runtime(self):
        self.runtime.request_shutdown()
        self.runtime.due_port.close()
        self.tasks = _HoldingBackgroundTasks()
        self.runtime = build_subagent_runtime(engine=self.engine, store=self.jobs, background_tasks=self.tasks,
            completion_publisher=None, completion_work=None, conversation_ref_issuer=lambda _: "parent-ref")
        self.addCleanup(self.runtime.request_shutdown)
        self.addCleanup(self.runtime.due_port.close)

    def first_failure(self, *, with_tool=False):
        outcomes = ([native("web_search", {"query": "safe evidence"}, "original-tool")] if with_tool else [])
        outcomes += ["503"] * 5
        self.wire(outcomes)
        accepted = self.submit()
        self.runtime._run(accepted["job_id"])
        job = self.job(accepted["job_id"])
        self.assertEqual(job.status, "queued", job)
        self.assertEqual(recovery_checkpoint(job)["stage"], "waiting_service")
        self.assertEqual(recovery_checkpoint(job)["episode"]["actual_requests"], 5)
        self.assertEqual(self.recovery_events[-1][0], "queued")
        self.assertEqual(self.recovery_events[-1][1]["recovery"]["stage"], "waiting_service")
        self.assertFalse(job.claim_token)
        self.assertFalse([item for item in self.sent if item["type"] in {"final", "final_ui"}])
        return job, outcomes

    def _late_lane(self, offset, reason):
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            first, outcomes = self.first_failure()
        time.sleep(.005)
        self.runtime._wake_due(first.job_id)
        self.assertEqual(len(self.tasks.calls), 2)
        queued = self.tasks.calls[-1]
        self.assertEqual(queued["args"], (first.job_id,))
        outcomes.append({"role": "assistant", "content": "Must not be requested automatically"})
        late = recovery_checkpoint(first)["episode"]["started_at"] + offset
        with patch("companion_v01.agent.subagents.jobs.time.time", return_value=late):
            queued["fn"](*queued["args"])
        final = self.job(first.job_id)
        self.assertEqual(len(self.wire_requests), 5)
        self.assertEqual(final.attempts, first.attempts)
        self.assertEqual(final.status, "paused", final)
        self.assertEqual(recovery_checkpoint(final)["manual_reason"], reason)
        self.assertEqual(recovery_checkpoint(final)["episode"], recovery_checkpoint(first)["episode"])
        return final, outcomes, late

    def test_admitted_lane_worker_rechecks_episode_before_claim(self):
        self._late_lane(1801, "episode_exhausted")

    def test_admitted_lane_worker_rechecks_clock_before_claim(self):
        self._late_lane(-1, "clock_discontinuity")

    def _late_hold(self, offset, reason, change_route=False):
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            first, outcomes = self.first_failure()
        time.sleep(.005)
        entered, release = threading.Event(), threading.Event()
        async def delay_after_hold(**kwargs):
            entered.set()
            if not release.wait(8):
                raise RuntimeError("test hold release timed out")
        self.engine.turn_coordinator.bind_before_turn_listener(delay_after_hold)
        outcomes.append({"role": "assistant", "content": "Must not be requested after hold"})
        worker = threading.Thread(target=self.runtime._run, args=(first.job_id,))
        worker.start()
        try:
            self.assertTrue(entered.wait(5), "real coordinator hold was not reached")
            self.assertEqual(self.job(first.job_id).attempts, 2)
            self.assertEqual(len(self.wire_requests), 5)
            late = recovery_checkpoint(first)["episode"]["started_at"] + offset
            if change_route:
                # Same model name, changed real SDK client identity after the
                # driver froze its route and acquired the coordinator lock.
                old = self.engine.llm.resolve_turn_execution_target(has_real_images=False).bundle.client
                old.api_key = "changed-fixture-key"
            with patch("companion_v01.agent.subagents.jobs.time.time", return_value=late):
                release.set()
                worker.join(8)
                self.assertFalse(worker.is_alive(), "late worker did not drain")
        finally:
            release.set()
            worker.join(8)
        final = self.job(first.job_id)
        self.assertEqual(len(self.wire_requests), 5)
        self.assertEqual(final.status, "paused", final)
        self.assertEqual(recovery_checkpoint(final)["manual_reason"], reason)
        self.assertEqual(recovery_checkpoint(final)["episode"], recovery_checkpoint(first)["episode"])
        self.assertFalse(self.runtime._due_handles)
        self.assertFalse(self.engine.turn_coordinator.active_token(final.payload["child_session_id"], final.payload["child_session_id"]))

    def test_real_coordinator_hold_rechecks_episode_before_generation(self):
        self._late_hold(1801, "episode_exhausted")

    def test_real_coordinator_hold_rechecks_clock_before_generation(self):
        self._late_hold(-1, "clock_discontinuity")

    def test_real_coordinator_hold_rechecks_route_before_generation(self):
        self._late_hold(10, "model_route_changed", change_route=True)

    def test_actual_manual_confirmation_allows_one_finite_probe_after_episode(self):
        manual, outcomes, late = self._late_lane(1801, "episode_exhausted")
        outcomes.clear()
        outcomes.extend(["503", {"role": "assistant", "content": "No second probe"}])
        with patch("companion_v01.agent.subagents.jobs.time.time", return_value=late):
            receipt = self.runtime.continue_recovery(manual.job_id, owner=self.owner,
                expected_execution_epoch=manual.attempts, expected_revision=recovery_checkpoint(manual)["revision"],
                request_id="actual-late-confirmation")
            self.assertTrue(receipt["ok"], receipt)
            self.tasks.calls[-1]["fn"](*self.tasks.calls[-1]["args"])
        final = self.job(manual.job_id)
        self.assertEqual(len(self.wire_requests), 6)
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(final.status, "paused", final)
        self.assertEqual(recovery_checkpoint(final)["episode"]["actual_requests"], 6)
        self.assertEqual(recovery_checkpoint(final)["manual_reason"], "episode_exhausted")
        self.assertNotIn(manual.job_id, self.runtime._manual_confirmations)

    def test_tool_effect_then_failure_wait_due_hidden_resume_does_not_replay(self):
        outcomes = [native("web_search", {"query": "safe evidence"}, "original-tool"), *(["503"] * 5),
                    {"role": "assistant", "content": "Verified result after recovery."}]
        self.wire(outcomes)
        handler = self.engine.tool_handlers["web_search"]
        async def run():
            self.runtime.bind_loop(asyncio.get_running_loop())
            accepted = self.submit()
            with patch.object(handler, "execute", wraps=handler.execute) as execute:
                await asyncio.to_thread(self.runtime._run, accepted["job_id"])
                first = self.job(accepted["job_id"])
                self.assertEqual(first.status, "queued", first)
                anchor = recovery_checkpoint(first)["anchors"]
                for _ in range(100):
                    if len(self.tasks.calls) >= 2:
                        break
                    await asyncio.sleep(.01)
                self.assertGreaterEqual(len(self.tasks.calls), 2)
                self.assertFalse(self.engine.turn_coordinator.active_token(accepted["agent_id"], accepted["agent_id"]))
                await asyncio.to_thread(self.runtime._run, accepted["job_id"])
                final = self.job(accepted["job_id"])
                self.assertEqual(final.status, "succeeded", final)
                self.assertEqual(final.attempts, 2)
                self.assertEqual(execute.call_count, 1)
                self.assertEqual(recovery_checkpoint(final)["stage"], "cleared")
                self.assertEqual(len(self.wire_requests), 7)
                last_messages = self.wire_requests[-1]["messages"]
                self.assertIn("safe evidence", str(last_messages))
                self.assertIn("original-tool", str(last_messages))
                self.assertEqual(sum("Original task - perform" in str(m.get("content")) for m in last_messages), 1)
                system = self.engine.memcore_manager._get_system(profile_user_id=accepted["agent_id"],
                    session_id=accepted["agent_id"], character_pack_id="")
                self.assertEqual(str(system.get_turn(anchor["turn_id"]).status), "aborted")
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.02,)):
            asyncio.run(run())

    def test_confirmed_model_survives_later_preference_edit_and_another_failed_probe(self):
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            first, outcomes = self.first_failure()
            self.restart_runtime()
            self.runtime.recover()
            manual = self.job(first.job_id)
            self.assertEqual(recovery_checkpoint(manual)["manual_reason"], "route_identity_unverifiable")
            coordinates = dict(owner=self.owner, character_pack_id="", channel="desktop_pet",
                agent_id=manual.payload["child_session_id"])
            saved = self.jobs.set_agent_model_preference(**coordinates, model_override="confirmed-model", expected_revision=0)
            self.assertTrue(saved["ok"], saved)
            time.sleep(.01)
            confirmed = self.runtime.continue_recovery(manual.job_id, owner=self.owner,
                expected_execution_epoch=manual.attempts, expected_revision=recovery_checkpoint(manual)["revision"],
                request_id="confirm-model-once")
            self.assertTrue(confirmed["ok"], confirmed)
            self.assertTrue(self.jobs.set_agent_model_preference(**coordinates, model_override="later-preference",
                expected_revision=saved["revision"])["ok"])
            outcomes.append("503")
            self.runtime._run(manual.job_id)
            failed = self.job(manual.job_id)
            self.assertEqual(failed.status, "queued", failed)
            self.assertEqual(self.wire_requests[-1]["model"], "confirmed-model")
            self.assertNotIn(manual.job_id, self.runtime._manual_confirmations)
            self.assertEqual(failed.payload["model"], first.payload["model"])
            time.sleep(.01)
            outcomes.append({"role": "assistant", "content": "Recovered with the confirmed model."})
            self.runtime._run(manual.job_id)
            self.assertEqual(self.job(manual.job_id).status, "succeeded")
            self.assertEqual(self.wire_requests[-1]["model"], "confirmed-model")

    def test_restart_unverifiable_route_becomes_manual_without_model(self):
        first, outcomes = self.first_failure()
        old_count = len(self.wire_requests)
        self.restart_runtime()
        self.runtime.recover()
        current = self.job(first.job_id)
        self.assertEqual(current.status, "paused")
        self.assertEqual(recovery_checkpoint(current)["manual_reason"], "route_identity_unverifiable")
        self.assertEqual(len(self.wire_requests), old_count)
        self.assertFalse(self.runtime.recovery_snapshot(current)["continuable"])
        stopped = self.runtime.control(first.job_id, owner=self.owner, action="stop",
            expected_execution_epoch=current.attempts, expected_revision=recovery_checkpoint(current)["revision"])
        self.assertTrue(stopped["ok"], stopped)
        self.assertEqual(self.job(first.job_id).status, "cancelled")

    def test_stale_epoch_control_and_repeated_continue_do_not_touch_new_claim(self):
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            first, outcomes = self.first_failure()
        self.restart_runtime()
        self.runtime.recover()
        manual = self.job(first.job_id)
        recovery = recovery_checkpoint(manual)
        time.sleep(.005)
        continued = self.runtime.continue_recovery(first.job_id, owner=self.owner,
            expected_execution_epoch=manual.attempts, expected_revision=recovery["revision"], request_id="continue-1")
        self.assertTrue(continued["ok"], continued)
        repeated = self.runtime.continue_recovery(first.job_id, owner=self.owner,
            expected_execution_epoch=manual.attempts, expected_revision=recovery["revision"], request_id="continue-1")
        self.assertEqual(continued, repeated)
        self.assertEqual(self.job(first.job_id).attempts, 1)
        rejected = self.runtime.control(first.job_id, owner=self.owner, action="stop", expected_execution_epoch=0)
        self.assertFalse(rejected["ok"])
        self.assertEqual(self.job(first.job_id).status, "queued")

    def test_long_retry_after_and_episode_clock_are_not_clipped_or_reset(self):
        first, outcomes = self.first_failure()
        recovery = recovery_checkpoint(first)
        handoff = dict(recovery["handoff"])
        handoff["failure"] = {**handoff["failure"], "retry_after_s": 4000, "received_at": time.time()}
        checkpoint, reason = next_checkpoint(first, {"handoff": handoff, "anchors": recovery["anchors"]}, now=time.time())
        self.assertEqual(reason, "retry_after_exceeds_episode")
        self.assertGreater(checkpoint["next_attempt_at"], time.time() + 3900)
        self.assertEqual(checkpoint["episode"]["started_at"], recovery["episode"]["started_at"])
        _, reason = next_checkpoint(first, {"handoff": handoff}, now=recovery["episode"]["started_at"] - 1)
        self.assertEqual(reason, "clock_discontinuity")

    def test_persistent_probe_is_one_send_and_does_not_reset_episode_counts(self):
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            first, outcomes = self.first_failure()
            outcomes.append("503")
            time.sleep(.005)
            self.runtime._run(first.job_id)
        current = self.job(first.job_id)
        self.assertEqual(current.status, "queued", current)
        episode = recovery_checkpoint(current)["episode"]
        self.assertEqual(episode["actual_requests"], 6)
        self.assertEqual(episode["probe_index"], 1)
        self.assertEqual(episode["started_at"], recovery_checkpoint(first)["episode"]["started_at"])
        self.assertEqual(len(self.wire_requests), 6)

    def test_successful_probe_tool_exits_single_send_budget_for_next_generation(self):
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            first, outcomes = self.first_failure()
            outcomes.extend([native("web_search", {"query": "new valid work"}, "probe-tool"),
                "503", {"role": "assistant", "content": "New work completed."}])
            time.sleep(.005)
            with patch.object(self.engine.tool_handlers["web_search"], "execute",
                              wraps=self.engine.tool_handlers["web_search"].execute) as execute:
                self.runtime._run(first.job_id)
        final = self.job(first.job_id)
        self.assertEqual(final.status, "succeeded", final)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(len(self.wire_requests), 8)
        for request in self.wire_requests[-2:]:
            messages = request["messages"]
            self.assertEqual(sum(call["id"] == "probe-tool" for message in messages
                                 for call in message.get("tool_calls") or []), 1, messages)
            self.assertEqual(sum(message.get("role") == "tool" and message.get("tool_call_id") == "probe-tool"
                                 for message in messages), 1, messages)

    def test_hidden_recovery_parallel_responses_tools_keep_one_signed_batch(self):
        outcomes = ["503"] * 5
        self.wire(outcomes, protocol="responses")
        accepted = self.submit()
        batch = native("web_search", {"query": "first evidence"}, "recovery-a")
        batch["content"] = "I will check both sources."
        batch["tool_calls"].extend(native("web_search", {"query": "second evidence"}, "recovery-b")["tool_calls"])
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            self.runtime._run(accepted["job_id"])
            self.assertEqual(self.job(accepted["job_id"]).status, "queued")
            outcomes.extend([batch, {"role": "assistant", "content": "Both sources checked."}])
            time.sleep(.005)
            with patch.object(self.engine.tool_handlers["web_search"], "execute",
                              wraps=self.engine.tool_handlers["web_search"].execute) as execute:
                self.runtime._run(accepted["job_id"])
        self.assertEqual(self.job(accepted["job_id"]).status, "succeeded")
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(len(self.wire_requests), 7)
        self.assertFalse(outcomes)
        wire = self.wire_requests[-1]["input"]
        for call_id in ("recovery-a", "recovery-b"):
            self.assertEqual(sum(item.get("type") == "function_call" and item.get("call_id") == call_id
                                 for item in wire), 1)
            self.assertEqual(sum(item.get("type") == "function_call_output" and item.get("call_id") == call_id
                                 for item in wire), 1)
        self.assertEqual(sum(item.get("encrypted_content") == "fixture-continuation-6" for item in wire), 1)
        self.assertEqual(sum("Original task - perform" in str(item.get("content")) for item in wire), 1)
        self.assertTrue(any(event.get("type") == "final" and event.get("payload", {}).get("speech")
                            == "Both sources checked." for event in self.sent))

    def test_first_failure_with_unarmed_goal_is_manual_wait_not_cancellation(self):
        self._unarmed_goal_failure()

    def _unarmed_goal_failure(self):
        from companion_v01.goals.continuation import GoalContinuationService
        from companion_v01.goals.service import GoalService

        self.request = replace(self.request, execution_context={**self.request.execution_context,
            "actor_stable_id":"desktop:alice", "actor_profile_user_id":"alice"})
        self.wire(["503"] * 5)
        self.engine.goal_service = GoalService(store=self.engine.store)
        continuation = GoalContinuationService(goal_service=self.engine.goal_service)
        continuation.bind_runtime(coordinator=self.engine.turn_coordinator, engine=self.engine)
        self.engine.goal_continuation = self.runtime.goal_continuation = continuation
        accepted = self.submit()
        coordinates = dict(profile_user_id=accepted["agent_id"], session_id=accepted["agent_id"],
                           character_pack_id="")
        self.engine.goal_service.create("Earlier unfinished work without a live automatic grant", **coordinates)

        self.runtime._run(accepted["job_id"])

        final = self.job(accepted["job_id"])
        self.assertEqual(final.status, "paused", final)
        self.assertEqual(recovery_checkpoint(final)["stage"], "manual_required")
        self.assertEqual(recovery_checkpoint(final)["manual_reason"], "goal_authority_changed")
        self.assertFalse(final.cancel_requested)
        self.assertFalse([event for event in self.sent if event["type"] in {"final", "final_ui"}])
        return final, coordinates

    def test_human_message_after_manual_failure_runs_once_without_rearming_old_goal(self):
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            failed, coordinates = self._unarmed_goal_failure()
        self.wire([{"role":"assistant", "content":"The saved work is available."}])
        arguments = dict(owner=self.owner, agent_id=failed.payload["child_session_id"],
            task="Check the saved work", working_directory=str(self.root), allowed_tools=("web_search",),
            model=self.request.model, execution_context=dict(self.request.execution_context),
            conversation_ref="parent-ref", channel="desktop_pet", sender_kind="human", sender_id="desktop:alice",
            message_id="fresh-human", idempotency_key="fresh-human", origin="dialogue")
        accepted = self.runtime.submit(**arguments)
        self.assertTrue(accepted["ok"], accepted)
        self.assertNotEqual(accepted["job_id"], failed.job_id)
        self.assertEqual(self.runtime.submit(**arguments)["job_id"], accepted["job_id"])
        self.assertFalse(self.engine.goal_continuation.execution_state(**coordinates)["armed"])
        time.sleep(.005)
        self.runtime._run(accepted["job_id"])
        self.assertEqual(self.job(accepted["job_id"]).status, "succeeded")
        self.assertEqual(self.job(failed.job_id).status, "failed")
        self.assertEqual(len(self.wire_requests), 1)
        self.assertIn("Check the saved work", str(self.wire_requests[0]))
        self.assertFalse(self.engine.goal_continuation.execution_state(**coordinates)["armed"])

    def test_human_message_after_long_cooldown_and_restart_schedules_immediately(self):
        from companion_v01.model_runtime.cooldown import RouteCooldownCoordinator
        from companion_v01.model_runtime.failures import ModelFailure

        self.wire([])
        coordinator = RouteCooldownCoordinator(clock=time.monotonic, wall_clock=time.time, jitter=lambda: 0.0)
        llm = self.engine.llm
        llm.route_coordinator = coordinator
        registration = coordinator.register(llm.chat.client, scope=llm._route_scope,
            base_url="http://fixture.invalid/v1", protocol="openai", credential="fixture")
        for _ in range(3):
            coordinator.acquire(registration, self.request.model).settle(
                ModelFailure("http_status", 429, retry_after_s=3600.0, received_at=time.time()))
        accepted = self.submit()
        self.runtime._run(accepted["job_id"])
        paused = self.job(accepted["job_id"])
        self.assertEqual(paused.status, "paused", paused)
        self.assertEqual(recovery_checkpoint(paused)["manual_reason"], "retry_after_exceeds_episode")
        self.assertGreater(recovery_checkpoint(paused)["next_attempt_at"], time.time() + 3500.0)

        self.runtime.request_shutdown()
        self.runtime.due_port.close()
        self.wire([{"role": "assistant", "content": "Processed immediately after restart."}])
        self.runtime.recover()
        fresh = self.runtime.submit(owner=self.owner, agent_id=paused.payload["child_session_id"],
            task="Continue after restart", working_directory=str(self.root), allowed_tools=("web_search",),
            model=self.request.model, execution_context=dict(self.request.execution_context),
            conversation_ref="parent-ref", channel="desktop_pet", sender_kind="human", sender_id="desktop:alice",
            message_id="fresh-after-restart", idempotency_key="fresh-after-restart", origin="dialogue")
        self.assertTrue(fresh["ok"], fresh)
        self.assertNotEqual(fresh["job_id"], paused.job_id)
        self.assertFalse(self.runtime._due_handles)
        self.assertEqual(self.tasks.calls[-1]["args"], (fresh["job_id"],))
        self.runtime._run(fresh["job_id"])
        self.assertEqual(self.job(fresh["job_id"]).status, "succeeded")
        self.assertEqual(self.job(paused.job_id).status, "failed")
        self.assertEqual(len(self.wire_requests), 1)
        self.assertIn("Continue after restart", str(self.wire_requests[0]))

    def test_manual_failure_handoff_schedules_earlier_actor_without_mixing_inputs(self):
        failed, _ = self._unarmed_goal_failure()
        common = dict(owner=self.owner, agent_id=failed.payload["child_session_id"],
            working_directory=str(self.root), allowed_tools=("web_search",), model=self.request.model,
            conversation_ref="parent-ref", channel="desktop_pet", sender_kind="human", origin="dialogue")
        other = self.runtime.submit(**common, task="Bob's separate question", message_id="bob-input",
            sender_id="desktop:bob", execution_context={**self.request.execution_context,"actor_stable_id":"desktop:bob"})
        self.assertEqual(self.job(failed.job_id).status, "paused")
        self.assertEqual(self.jobs.subagent_inputs(failed.job_id, owner=self.owner), [])
        accepted = self.runtime.submit(**common, task="Alice's new question", message_id="alice-input",
            sender_id="desktop:alice", execution_context=dict(self.request.execution_context))
        self.assertEqual(self.tasks.calls[-1]["args"], (other["job_id"],))
        self.assertEqual(self.jobs.subagent_run_head(accepted["job_id"]).job_id, other["job_id"])
        self.assertEqual(self.job(accepted["job_id"]).payload["task"], "Alice's new question")
        self.assertEqual(self.jobs.subagent_inputs(other["job_id"], owner=self.owner), [])

    def _goal_recovery_failure(self, *, create_before_failure=True):
        from companion_v01.goals.service import GoalService
        from companion_v01.goals.continuation import GoalContinuationService
        from companion_v01.tools.handlers.goals import ManageGoalToolHandler

        outcomes = ([native("manage_goal", {"action": "create", "objective": "Complete authorized work"},
                            "create-goal")] if create_before_failure else []) + ["503"] * 5
        self.wire(outcomes)
        self.engine.goal_service = GoalService(store=self.engine.store)
        continuation = GoalContinuationService(goal_service=self.engine.goal_service)
        continuation.bind_runtime(coordinator=self.engine.turn_coordinator, engine=self.engine)
        self.engine.goal_continuation = self.runtime.goal_continuation = continuation
        self.engine.tool_handlers["manage_goal"] = ManageGoalToolHandler(
            service=self.engine.goal_service, continuation=continuation)
        accepted = self.runtime.submit(owner=self.owner, task="Create the authorized goal, update progress and report.",
            label="goal recovery", working_directory=str(self.root), allowed_tools=("manage_goal",),
            model=self.request.model, reasoning_effort="high", execution_context=dict(self.request.execution_context),
            conversation_ref="parent-ref", channel="desktop_pet", sender_kind="human", sender_id="desktop:alice",
            idempotency_key="original-goal-task")
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            self.runtime._run(accepted["job_id"])
        first = self.job(accepted["job_id"])
        self.assertEqual(first.status, "queued", first)
        self.assertEqual(recovery_checkpoint(first)["stage"], "waiting_service")
        coordinates = dict(profile_user_id=accepted["agent_id"], session_id=accepted["agent_id"], character_pack_id="")
        return first, outcomes, coordinates

    def test_recovered_run_can_update_its_goal_and_finish(self):
        first, outcomes, coordinates = self._goal_recovery_failure()
        goal = self.engine.goal_service.get_current(**coordinates)
        outcomes.extend([native("manage_goal", {"action": "update", "goal_id": goal["goal_id"],
            "expected_revision": goal["revision"], "changes": {"progress": "Resumed work progressed."}}, "update-goal"),
            {"role": "assistant", "content": "Work completed and progress saved."}])
        time.sleep(.005)
        self.runtime._run(first.job_id)
        final = self.job(first.job_id)
        self.assertEqual(self.engine.goal_service.get_current(**coordinates)["revision"], 2)
        self.assertEqual(final.status, "succeeded", final)
        self.assertEqual(recovery_checkpoint(final)["stage"], "cleared")
        self.assertEqual(len(self.wire_requests), 8)
        self.assertFalse(outcomes)

    def test_recovered_run_can_create_a_goal_when_old_episode_had_none(self):
        first, outcomes, coordinates = self._goal_recovery_failure(create_before_failure=False)
        self.assertEqual(recovery_checkpoint(first)["goal_ref"], {})
        outcomes.extend([native("manage_goal", {"action": "create", "objective": "Complete authorized work"},
                                "create-resumed-goal"), {"role": "assistant", "content": "Goal saved."}])
        time.sleep(.005)
        self.runtime._run(first.job_id)
        self.assertEqual(self.job(first.job_id).status, "succeeded")
        self.assertEqual(self.engine.goal_service.get_current(**coordinates)["revision"], 1)
        self.assertEqual(len(self.wire_requests), 7)
        self.assertFalse(outcomes)

    def test_new_failure_after_recovery_captures_updated_goal_authority(self):
        first, outcomes, coordinates = self._goal_recovery_failure()
        goal = self.engine.goal_service.get_current(**coordinates)
        outcomes.extend([native("manage_goal", {"action": "update", "goal_id": goal["goal_id"],
            "expected_revision": goal["revision"], "changes": {"progress": "New progress before another outage."}},
            "update-goal"), *(["503"] * 5)])
        time.sleep(.005)
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            self.runtime._run(first.job_id)
        second = self.job(first.job_id)
        recovery = recovery_checkpoint(second)
        self.assertEqual(second.status, "queued", second)
        self.assertEqual(recovery["stage"], "waiting_service")
        self.assertEqual(recovery["goal_ref"]["revision"], 2)
        self.assertEqual(recovery["episode"]["probe_index"], 0)
        self.assertEqual(recovery["episode"]["actual_requests"], 5)
        self.assertEqual(recovery["anchors"]["input_source_id"], recovery_checkpoint(first)["anchors"]["input_source_id"])
        outcomes.append({"role": "assistant", "content": "Finished after the second outage."})
        time.sleep(.005)
        self.runtime._run(first.job_id)
        self.assertEqual(self.job(first.job_id).status, "succeeded")
        self.assertFalse(outcomes)

    def test_unconfirmed_memcore_close_never_publishes_waiting(self):
        self.wire(["503"] * 5)
        accepted = self.submit()
        with patch.object(self.engine, "_abort_memcore_input_turn", return_value={"ok": False}):
            self.runtime._run(accepted["job_id"])
        final = self.job(accepted["job_id"])
        self.assertEqual(final.status, "failed", final)
        self.assertNotEqual(recovery_checkpoint(final).get("stage"), "waiting_service")
        self.assertFalse(any(snapshot["recovery"].get("stage") == "waiting_service" for _, snapshot in self.recovery_events))
        self.assertFalse(self.runtime._due_handles)

    def test_explicit_manual_continue_confirms_current_route_once(self):
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            first, outcomes = self.first_failure()
        self.restart_runtime()
        self.runtime.recover()
        current = self.job(first.job_id)
        outcomes.append({"role": "assistant", "content": "Explicitly confirmed current route."})
        time.sleep(.005)
        receipt = self.runtime.continue_recovery(first.job_id, owner=self.owner,
            expected_execution_epoch=current.attempts,
            expected_revision=recovery_checkpoint(current)["revision"], request_id="confirm-route")
        self.assertTrue(receipt["ok"], receipt)
        self.runtime._run(first.job_id)
        final = self.job(first.job_id)
        self.assertEqual(final.status, "succeeded", final)
        repeated = self.runtime.continue_recovery(first.job_id, owner=self.owner,
            expected_execution_epoch=current.attempts,
            expected_revision=recovery_checkpoint(current)["revision"], request_id="confirm-route")
        self.assertEqual(receipt, repeated)
        self.assertNotIn(first.job_id, self.runtime._manual_confirmations)
        self.assertEqual(len(self.wire_requests), 6)

    def test_original_goal_grant_survives_wait_but_revision_change_blocks_same_job(self):
        from companion_v01.goals.service import GoalService
        from companion_v01.goals.continuation import GoalContinuationService
        from companion_v01.agent.contracts import AgentSessionScope
        from companion_v01.tools.contracts import ToolExecutionContext
        outcomes = ["503"] * 5
        self.wire(outcomes)
        service = GoalService(store=self.engine.store)
        continuation = GoalContinuationService(goal_service=service)
        continuation.bind_runtime(coordinator=self.engine.turn_coordinator, engine=self.engine)
        self.engine.goal_continuation = self.runtime.goal_continuation = continuation
        accepted = self.submit()
        agent = accepted["agent_id"]
        coords = dict(profile_user_id=agent, session_id=agent, character_pack_id="")
        goal = service.create("Finish this original task", **coords)["goal"]
        def arm_before_failure(payload):
            turn_token = self.engine.turn_coordinator.active_token(agent, agent)
            scope = AgentSessionScope(agent_id=agent, label="fixture", parent_profile_user_id="alice",
                parent_session_id="parent", parent_character_pack_id="", conversation_ref="parent-ref", run_id=accepted["job_id"])
            context = ToolExecutionContext(**coords, now_ts=1, visual_payload={}, client_mode="desktop_pet",
                agent_session=scope, request_context={"actor_stable_id": "desktop:alice", "_turn_control_id": turn_token})
            self.assertTrue(continuation.arm(context=context, goal=goal)["armed"])
            return "503"
        outcomes[0] = arm_before_failure
        with patch.object(continuation, "after_agent_job", wraps=continuation.after_agent_job) as after_job:
            self.runtime._run(accepted["job_id"])
        waiting = self.job(accepted["job_id"])
        self.assertEqual(waiting.status, "queued", waiting)
        reference = recovery_checkpoint(waiting)["goal_ref"]
        self.assertTrue(continuation.validate_recovery_authority(agent_id=agent, reference=reference))
        self.assertEqual(after_job.call_count, 0, "waiting is neither terminal success nor failure")
        self.assertEqual(len(self.tasks.calls), 1, "no extra goal Job while waiting")
        service.update(goal["goal_id"], goal["revision"], {"progress": "human revised the task"}, **coords)
        self.runtime.recover()
        manual = self.job(waiting.job_id)
        self.assertEqual(manual.status, "paused")
        self.assertEqual(recovery_checkpoint(manual)["manual_reason"], "goal_authority_changed")
        rejected = self.runtime.continue_recovery(manual.job_id, owner=self.owner,
            expected_execution_epoch=manual.attempts, expected_revision=recovery_checkpoint(manual)["revision"],
            request_id="must-not-rearm")
        self.assertFalse(rejected["ok"])
        self.assertEqual(len(self.wire_requests), 5)

    def test_manual_confirmation_does_not_accept_later_configuration_change(self):
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            first, outcomes = self.first_failure()
        self.restart_runtime()
        self.runtime.recover()
        manual = self.job(first.job_id)
        time.sleep(.005)
        receipt = self.runtime.continue_recovery(first.job_id, owner=self.owner,
            expected_execution_epoch=manual.attempts, expected_revision=recovery_checkpoint(manual)["revision"],
            request_id="pin-current-route")
        self.assertTrue(receipt["ok"], receipt)
        client = OpenAI(api_key="different-fixture", base_url="http://fixture.invalid/v1", max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(lambda req: self.fail("new configuration was sent"))))
        self.addCleanup(client.close)
        client._akane_protocol = "openai"
        self.engine.llm.chat = ModelBundle(client, self.engine.llm.chat.model)
        self.runtime._run(first.job_id)
        changed = self.job(first.job_id)
        self.assertEqual(changed.status, "paused", changed)
        self.assertEqual(recovery_checkpoint(changed)["manual_reason"], "model_route_changed")
        self.assertEqual(len(self.wire_requests), 5)

    def test_second_failure_after_probe_success_keeps_recovery_totals_not_full_task_usage(self):
        with patch("companion_v01.agent.subagents.recovery.PERSISTENT_DELAYS", (.001,)):
            first, outcomes = self.first_failure()
            outcomes.extend([native("web_search", {"query": "new scope"}, "new-episode-tool"), *(["503"] * 5)])
            time.sleep(.005)
            with patch.object(self.engine.tool_handlers["web_search"], "execute",
                              wraps=self.engine.tool_handlers["web_search"].execute) as execute:
                self.runtime._run(first.job_id)
        second = self.job(first.job_id)
        recovery = recovery_checkpoint(second)
        self.assertEqual(second.status, "queued", second)
        self.assertEqual(recovery["episode"]["actual_requests"], 5)
        self.assertEqual(recovery["episode"]["probe_index"], 0)
        self.assertGreater(recovery["episode"]["started_at"], recovery_checkpoint(first)["episode"]["started_at"])
        self.assertEqual(recovery["recovery_totals"]["actual_requests"], 11)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(len(self.wire_requests), 11)  # This MockTransport fixture, not the counter's global meaning.
