"""Recovery handoff crosses the real driver/shared turn and temporary MemCore.

No network or scheduler: the parent owns durable Jobs/CAS/release. The seam
below controls generation outcomes, not memory, finalization or input lifecycle.
"""
from dataclasses import replace
import asyncio
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.agent.contracts import AgentSessionConfig, AgentSessionScope
from companion_v01.agent.subagents.inputs import session_payload
from companion_v01.agent.subagents.model_route import resolve_subagent_route
from companion_v01.agent.turns.preparation import prepare_turn
from tests import test_subagent_engine as fixtures


def exhausted(*, presented=False, eligible=True):
    return {"speech": "Service unavailable.", "_transient_final_failure": True,
        "_service_failure": {"reason": "provider_unreachable"},
        "_model_recovery": {"version": 1, "action": "finish", "reason": "budget_exhausted",
            "eligible_for_defer": eligible, "logical_request_id": "logical-fixture",
            "failure": {"kind": "connection_error", "retryable": True},
            "budget": {"request_count": 5}, "partial": {"presented": presented, "resumable": False}}}


class InputStore:
    """Use the actual input-store signatures without owning Jobs transitions."""
    def __init__(self):
        self.pending = []
        self.sealed = []
        self.closed = []
        self.recorded = []
        self.acknowledged = []

    def registration_snapshot_id(self, agent_id, *, owner):
        return ''

    def subagent_project_instructions(self, run_id, *, owner, snapshot=None):
        return snapshot or {"text": ""}

    def pending_subagent_inputs(self, run_id, *, owner):
        return list(self.pending)

    def mark_subagent_input_recorded(self, run_id, *, owner):
        self.recorded.append(run_id)

    def acknowledge_subagent_inputs(self, job_id, *, owner, source_ids):
        self.acknowledged.extend(source_ids)
        self.pending = [item for item in self.pending if item["source_id"] not in source_ids]

    def seal_subagent_inputs(self, run_id, *, owner, defer_pending=False, execution_epoch=0):
        self.sealed.append(run_id)
        return not self.pending

    def close_subagent_inputs(self, run_id, *, owner):
        self.closed.append(run_id)


class SubagentRecoveryDriverTests(unittest.TestCase):
    setUp = fixtures.SubagentEngineTests.setUp

    def wire_inputs(self):
        self.inputs = InputStore()
        self.engine.host_subagent_jobs = SimpleNamespace(store=self.inputs)
        self.request = replace(self.request, run_id="run-fixture", execution_epoch=1)
        self.published = []
        self.engine.publish_subagent_progress = lambda **kwargs: self.published.append(kwargs["event"]) or {"ok": True}

    @property
    def coordinates(self):
        return {"profile_user_id": self.request.child_session_id, "session_id": self.request.child_session_id,
            "character_pack_id": ""}

    def turn_status(self, turn_id):
        system = self.engine.memcore_manager._get_system(**self.coordinates)
        return str(system.get_turn(turn_id).status)

    def run_failure(self, callback, *, frame=None, late_input=False, cancel=None):
        frame = frame or exhausted()
        request = replace(self.request, recovery_stage=callback,
            recovery_route=lambda route: {"ok": True, "route_ref": "private-route-fixture"})
        def generate(engine, turn, *, state):
            if late_input:
                self.inputs.pending.append({"job_id": request.run_id, "source_id": "late-source",
                    "task": "New owner constraint.", "message": {"sender_kind": "human"}})
            if cancel is not None:
                cancel[0] = True
            yield from ()
            return dict(frame)
        with patch("companion_v01.agent.loop.rounds.generate_initial_round", generate):
            return self.driver(request, cancelled=(lambda: cancel[0]) if cancel is not None else lambda: False)

    def test_successful_stage_precedes_abort_keeps_inputs_and_never_publishes_failure(self):
        self.wire_inputs()
        captured = []
        def stage(candidate):
            self.assertEqual(self.turn_status(candidate["anchors"]["turn_id"]), "open")
            self.assertEqual(candidate["route_ref"], "private-route-fixture")
            captured.append(candidate)
            return {"ok": True, "stage_revision": 7}
        result = self.run_failure(stage, late_input=True)
        self.assertEqual(result.recovery_stage_receipt, {"ok": True, "stage_revision": 7})
        self.assertTrue(result.recovery_resources_released)
        self.assertEqual(result.model_recovery, exhausted()["_model_recovery"])
        self.assertEqual(self.turn_status(captured[0]["anchors"]["turn_id"]), "aborted")
        self.assertFalse(self.inputs.closed)
        self.assertFalse(self.inputs.sealed)
        self.assertFalse(self.inputs.acknowledged)
        self.assertEqual(len(self.inputs.pending), 1)
        self.assertFalse([event for event in self.published if event["type"] in {"final", "final_ui"}])
        self.assertFalse(self.engine.turn_coordinator.active_token(self.request.child_session_id, self.request.child_session_id))

    def test_stage_rejection_and_exception_keep_failure_final_and_close_inputs(self):
        for index, outcome in enumerate(({"ok": False}, {"ok": True}, {"ok": True, "stage_revision": True}, RuntimeError("store down"))):
            with self.subTest(outcome=outcome):
                # Each admitted execution has a new original input key.
                self.wire_inputs()
                self.request = replace(self.request, run_id="reject-" + str(index))
                def stage(candidate):
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome
                result = self.run_failure(stage)
                self.assertEqual(result.status, "failed")
                self.assertFalse(result.recovery_stage_receipt)
                self.assertFalse(result.recovery_resources_released)
                self.assertEqual(self.inputs.closed, [self.request.run_id])
                self.assertTrue([event for event in self.published if event["type"] == "final"])

    def test_partial_or_ineligible_is_not_staged_and_is_sealed(self):
        self.wire_inputs()
        calls = []
        result = self.run_failure(lambda candidate: calls.append(candidate), frame=exhausted(presented=True))
        self.assertEqual(result.status, "failed")
        self.assertFalse(calls)
        self.assertEqual(self.inputs.closed, [self.request.run_id])
        self.assertEqual(self.inputs.sealed, [self.request.run_id])

    def test_stage_is_not_resource_release_when_any_owning_scope_raises(self):
        coordinator_hold = self.engine.turn_coordinator.hold

        @asynccontextmanager
        async def broken_hold(*args, **kwargs):
            async with coordinator_hold(*args, **kwargs) as token:
                yield token
            raise RuntimeError("coordinator cleanup failed")

        patches = [
            patch.object(self.engine, "_abort_memcore_input_turn", side_effect=RuntimeError("abort failed")),
            patch.object(self.engine, "_abort_memcore_input_turn", return_value={"ok": False, "status": "failed"}),
            patch.object(self.engine.memcore_manager, "abort_input_turn", side_effect=RuntimeError("writer failed")),
            patch.object(self.engine, "_abort_memcore_input_turn", return_value={"ok": True, "status": "open"}),
            patch("companion_v01.agent.turns.finalization._build_completion_debug", side_effect=RuntimeError("debug failed")),
            patch.object(self.engine.turn_coordinator, "hold", broken_hold),
        ]
        for index, boundary in enumerate(patches):
            with self.subTest(boundary=index):
                self.wire_inputs()
                self.request = replace(self.request, run_id=f"cleanup-{index}")
                saved = []
                def stage(candidate):
                    saved.append(candidate)
                    return {"ok": True, "stage_revision": index + 1}
                with boundary, self.assertLogs("akane.agent", level="ERROR"):
                    result = self.run_failure(stage)
                self.assertEqual(result.status, "failed")
                self.assertTrue(result.recovery_stage_receipt)
                self.assertFalse(result.recovery_resources_released)
                self.assertEqual(self.inputs.closed, [self.request.run_id])
                # The injected abort failure intentionally bypassed the real
                # writer; clear that fixture slice after proving no release.
                self.engine.memcore_manager.abort_input_turn(turn_id=saved[0]["anchors"]["turn_id"],
                    reason="fixture_cleanup", **self.coordinates)

    def test_cancel_after_stage_does_not_authorize_release(self):
        self.wire_inputs()
        cancelled = [False]
        def stage(candidate):
            cancelled[0] = True
            return {"ok": True, "stage_revision": 1}
        # Flip cancellation only after a successful durable stage, not during
        # generation (the other cancellation test exercises that earlier edge).
        def generate(engine, turn, *, state):
            yield from ()
            return exhausted()
        with patch("companion_v01.agent.loop.rounds.generate_initial_round", generate):
            result = self.driver(replace(self.request, recovery_stage=stage), cancelled=lambda: cancelled[0])
        self.assertEqual(result.status, "cancelled")
        self.assertTrue(result.recovery_stage_receipt)
        self.assertFalse(result.recovery_resources_released)
        self.assertEqual(self.inputs.closed, [self.request.run_id])

    def test_cancellation_does_not_stage_and_finally_closes(self):
        self.wire_inputs()
        calls, cancelled = [], [False]
        result = self.run_failure(lambda candidate: calls.append(candidate), cancel=cancelled)
        self.assertEqual(result.status, "cancelled")
        self.assertFalse(calls)
        self.assertEqual(self.inputs.closed, [self.request.run_id])

    def test_exception_finally_closes_and_guard_aborts_open_turn(self):
        self.wire_inputs()
        opened = []
        def generate(engine, turn, *, state):
            opened.append(turn.memory.turn_id)
            raise RuntimeError("fixture generation crashed")
            yield
        with patch("companion_v01.agent.loop.rounds.generate_initial_round", generate):
            result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "failed")
        self.assertEqual(self.inputs.closed, [self.request.run_id])
        self.assertEqual(self.turn_status(opened[0]), "aborted")

    def test_recovery_uses_hidden_epoch_references_and_consumes_only_new_owner_input(self):
        self.wire_inputs()
        candidates = []
        def stage(candidate):
            candidates.append(candidate)
            return {"ok": True, "stage_revision": 1}
        self.run_failure(stage, late_input=True)
        original = self.engine.memcore_manager._store.get_record_by_source_id(candidates[0]["anchors"]["input_source_id"])
        request = replace(self.request, recovery_context={"anchors": candidates[0]["anchors"]}, execution_epoch=2,
            recovery_route=lambda route: {"ok": True, "route_ref": "private-route-fixture"})
        self.engine.llm.responses = [fixtures.response({"speech": "Recovered result."})]
        with patch.object(self.engine.memcore_manager, "begin_input_turn", side_effect=AssertionError("old task replayed")), \
                patch.object(self.engine, "_generate_round", wraps=self.engine._generate_round) as generated:
            result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(self.inputs.acknowledged, ["late-source"])
        self.assertEqual(self.inputs.recorded, [self.request.run_id])
        self.assertEqual(self.inputs.closed, [self.request.run_id])
        system = self.engine.memcore_manager._get_system(**self.coordinates)
        hidden_turn = system.get_turn("agent-recovery:run-fixture:2")
        self.assertEqual(str(hidden_turn.status), "closed")
        hidden = self.engine.memcore_manager._store.get_record_by_source_id(hidden_turn.stimuli[0].source_id)
        self.assertEqual(hidden["kind"], "event.host_turn")
        self.assertFalse(hidden["prompt_visible"])
        self.assertEqual(hidden["payload"]["referenced_source_ids"], [original["source_id"]])
        current = self.engine.memcore_manager._store.get_record_by_source_id(original["source_id"])
        self.assertEqual(current["turn_id"], original["turn_id"])
        self.assertEqual(current["relation_status"], original["relation_status"])
        self.assertIn("New owner constraint.", str(self.engine.llm.requests[-1]))
        self.assertEqual(generated.call_args.kwargs["inputs"].user_message, "")
        epoch_events = [event for event in self.published if event.get("execution_epoch") == 2]
        self.assertTrue(epoch_events)
        self.assertTrue(all(event["progress_id"] == f"recovery-v2:2:{event['delivery_sequence']}"
            for event in epoch_events))
        # A closed epoch cannot be resumed, even though its source facts remain.
        again = self.engine.memcore_manager.begin_hidden_host_turn(
            referenced_source_ids=[original["source_id"]], turn_id=hidden_turn.turn_id, **self.coordinates)
        self.assertFalse(again["ok"], again)
        self.assertEqual(again["reason"], "turn_idempotency_conflict")
        self.assertEqual(str(system.get_turn(hidden_turn.turn_id).status), "closed")

    def test_hidden_recovery_exception_is_guarded_and_closes_inputs(self):
        self.wire_inputs()
        original = self.engine.memcore_manager.begin_input_turn(
            {"source_id": "original-source", "content": "Original task", "timestamp": 1}, **self.coordinates)
        self.engine.memcore_manager.abort_input_turn(turn_id=original["turn_id"], reason="fixture", **self.coordinates)
        request = replace(self.request, recovery_context={"anchors": {
            "input_source_id": "original-source", "turn_id": original["turn_id"]}}, execution_epoch=2,
            recovery_route=lambda route: {"ok": True, "route_ref": "private-route-fixture"})
        def generate(engine, turn, *, state):
            raise RuntimeError("hidden generation crashed")
            yield
        with patch("companion_v01.agent.loop.rounds.generate_initial_round", generate):
            result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.status, "failed")
        self.assertEqual(self.turn_status("agent-recovery:run-fixture:2"), "aborted")
        self.assertEqual(self.inputs.closed, [self.request.run_id])
        self.assertFalse(self.inputs.recorded)

    def test_hidden_preparation_has_no_new_human_tail(self):
        self.wire_inputs()
        first = self.engine.memcore_manager.begin_input_turn(
            {"source_id": "original-source", "content": "Original task", "timestamp": 1}, **self.coordinates)
        self.engine.memcore_manager.abort_input_turn(turn_id=first["turn_id"], reason="fixture", **self.coordinates)
        scope = AgentSessionScope(self.request.child_session_id, "Worker", "alice", "parent", "", run_id=self.request.run_id)
        config = AgentSessionConfig(scope, self.engine.llm, self.engine.llm.target, "fixture",
            recovery_context={"anchors": {"input_source_id": "original-source", "turn_id": first["turn_id"]}},
            recovery_turn_id="agent-recovery:run-fixture:2")
        payload = session_payload(self.request, config)
        turn = prepare_turn(self.engine, payload, mode="stream")
        self.assertEqual(turn.request.user_message, "")
        self.assertIsNone(turn.request.plugin_external_event)
        self.assertTrue(turn.persistence.current_input_transient)
        self.assertEqual(turn.prompt.recent_raw, [])
        self.assertEqual(turn.prompt.request_projection_state["current_user_source_id"], "")
        self.engine.memcore_manager.abort_input_turn(turn_id=turn.memory.turn_id, reason="fixture", **self.coordinates)

    def test_route_identity_unverifiable_blocks_without_turn_or_input_close(self):
        self.wire_inputs()
        request = replace(self.request, recovery_context={"anchors": {"input_source_id": "original", "turn_id": "old"}},
            execution_epoch=2, recovery_route=lambda route: {"ok": False, "reason": "route_identity_unverifiable"})
        result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.status, "recovery_blocked")
        self.assertTrue(result.recovery_resources_released)
        self.assertEqual(result.reason, "route_identity_unverifiable")
        self.assertFalse(self.engine.llm.requests)
        self.assertFalse(self.inputs.recorded)
        self.assertFalse(self.inputs.closed)
        self.assertFalse(self.published)

    def test_unverifiable_anchors_never_prepare_or_call_model(self):
        self.wire_inputs()
        manager = self.engine.memcore_manager
        root = manager.begin_input_turn(
            {"source_id": "root-source", "content": "Original task", "timestamp": 1}, **self.coordinates)
        other_coordinates = {"profile_user_id": "subagent_other", "session_id": "subagent_other", "character_pack_id": ""}
        other = manager.begin_input_turn(
            {"source_id": "other-source", "content": "Other task", "timestamp": 1}, **other_coordinates)
        manager.abort_input_turn(turn_id=other["turn_id"], reason="fixture", **other_coordinates)
        anchors = [
            {"input_source_id": "root-source", "turn_id": root["turn_id"]},  # root still open
            {"input_source_id": "other-source", "turn_id": other["turn_id"]},  # other namespace
            {"input_source_id": "missing-source", "turn_id": "missing-turn"},
        ]
        def assert_blocked(anchor, *, child=None):
            request = replace(self.request, child_session_id=child or self.request.child_session_id,
                recovery_context={"anchors": anchor}, execution_epoch=2,
                recovery_route=lambda route: {"ok": True, "route_ref": "route"})
            with patch.object(manager, "prepare_subagent_run", side_effect=AssertionError("must not abort open turn")), \
                    patch.object(manager, "_get_system", side_effect=AssertionError("must not initialize namespace")), \
                    patch.object(manager, "bind_subagent_runtime", side_effect=AssertionError("must not bind runtime")):
                result = self.driver(request, cancelled=lambda: False)
            self.assertEqual((result.status, result.reason), ("recovery_blocked", "anchors_unavailable"))
            self.assertTrue(result.recovery_resources_released)
            self.assertFalse(self.engine.llm.requests)
            self.assertFalse(self.inputs.closed)
            self.assertFalse(self.inputs.recorded)
            self.assertFalse(self.published)
        for anchor in anchors:
            with self.subTest(anchor=anchor):
                assert_blocked(anchor)
        self.assertEqual(self.turn_status(root["turn_id"]), "open")
        manager.abort_input_turn(turn_id=root["turn_id"], reason="fixture", **self.coordinates)
        assert_blocked({"input_source_id": "root-source", "turn_id": "missing-turn"})
        last = manager.begin_hidden_host_turn(referenced_source_ids=["root-source"], **self.coordinates)
        assert_blocked({"input_source_id": "root-source", "turn_id": last["turn_id"]})
        self.assertEqual(self.turn_status(last["turn_id"]), "open")
        manager.abort_input_turn(turn_id=last["turn_id"], reason="fixture", **self.coordinates)
        manager._store.delete_namespace(namespace=manager._memcore_module.Namespace(
            user_id=self.request.child_session_id, conversation_id=self.request.child_session_id))
        assert_blocked({"input_source_id": "root-source", "turn_id": root["turn_id"]})
        before = set(manager._systems)
        assert_blocked({"input_source_id": "root-source", "turn_id": root["turn_id"]}, child="subagent_never_created")
        self.assertEqual(set(manager._systems), before)

    def test_persisted_root_and_closed_hidden_anchors_support_repeated_epochs(self):
        self.wire_inputs()
        manager = self.engine.memcore_manager
        root = manager.begin_input_turn(
            {"source_id": "root-source", "content": "Original task", "timestamp": 1}, **self.coordinates)
        manager.abort_input_turn(turn_id=root["turn_id"], reason="fixture", **self.coordinates)
        anchor = {"input_source_id": "root-source", "turn_id": root["turn_id"]}
        # Public store reads must work even with no cached MemorySystem; do not
        # prove anchors by manufacturing an empty system in this process.
        with patch.dict(manager._systems, {}, clear=True), \
                patch.object(manager, "_get_system", side_effect=AssertionError("validation must be read-only")):
            self.assertTrue(manager.validate_subagent_recovery_anchors(self.request.child_session_id, **anchor)["ok"])
        for epoch in (2, 3, 4):
            captured = []
            self.request = replace(self.request, recovery_context={"anchors": anchor}, execution_epoch=epoch)
            result = self.run_failure(lambda candidate: captured.append(candidate) or {"ok": True, "stage_revision": epoch})
            self.assertTrue(result.recovery_resources_released, result)
            self.assertEqual(captured[0]["anchors"]["input_source_id"], "root-source")
            anchor = captured[0]["anchors"]
            self.assertEqual(anchor["turn_id"], f"agent-recovery:run-fixture:{epoch}")
            self.assertTrue(manager.validate_subagent_recovery_anchors(self.request.child_session_id, **anchor)["ok"])

        unrelated = manager.begin_hidden_host_turn(referenced_source_ids=["some-other-source"], **self.coordinates)
        manager.abort_input_turn(turn_id=unrelated["turn_id"], reason="fixture", **self.coordinates)
        self.assertFalse(manager.validate_subagent_recovery_anchors(self.request.child_session_id,
            input_source_id="root-source", turn_id=unrelated["turn_id"])["ok"])

    def test_exact_run_epoch_control_cannot_hit_successor_or_other_run(self):
        self.wire_inputs()
        coordinator = self.engine.turn_coordinator
        agent = self.request.child_session_id
        async def exercise():
            async with coordinator.hold(agent, agent) as first:
                with self.driver._control_scope(self.request, first):
                    self.assertTrue(self.driver.control(agent, "pause", run_id=self.request.run_id, execution_epoch=1)["ok"])
                    self.assertTrue(coordinator.is_paused(first))
                    self.assertTrue(self.driver.control(agent, "resume", run_id=self.request.run_id, execution_epoch=1)["ok"])
            successor = replace(self.request, execution_epoch=2)
            async with coordinator.hold(agent, agent) as second:
                with self.driver._control_scope(successor, second):
                    for action in ("pause", "resume", "stop", "cancel"):
                        stale = self.driver.control(agent, action, run_id=self.request.run_id, execution_epoch=1)
                        self.assertFalse(stale["ok"], stale)
                        other = self.driver.control(agent, action, run_id="other-run", execution_epoch=2)
                        self.assertFalse(other["ok"], other)
                    self.assertFalse(coordinator.is_paused(second))
                    self.assertFalse(coordinator.stop_requested(second))
                    self.assertTrue(self.driver.control(agent, "pause", run_id=self.request.run_id, execution_epoch=2)["ok"])
                    self.assertTrue(coordinator.is_paused(second))
            self.assertFalse(self.driver._execution_tokens)
        asyncio.run(exercise())

    def test_only_host_manual_confirmation_can_adopt_current_route(self):
        self.wire_inputs()
        original = self.engine.memcore_manager.begin_input_turn(
            {"source_id": "original-source", "content": "Original task", "timestamp": 1}, **self.coordinates)
        self.engine.memcore_manager.abort_input_turn(turn_id=original["turn_id"], reason="fixture", **self.coordinates)
        anchors = {"input_source_id": "original-source", "turn_id": original["turn_id"]}
        self.engine.llm.target = replace(self.engine.llm.target, model="current-model")
        self.engine.llm.target.bundle.client.base_url = "http://changed-service"
        captured = []
        request = replace(self.request, recovery_context={"anchors": anchors}, execution_epoch=2,
            execution_context={**self.request.execution_context, "max_output_tokens": "99", "request_timeout": "99"},
            recovery_route=lambda route: captured.append(route) or {"ok": True, "route_ref": "confirmed-current"})
        blocked = self.driver(request, cancelled=lambda: False)
        self.assertEqual(blocked.status, "recovery_blocked")
        self.assertEqual(blocked.reason, "model_route_changed")
        self.assertFalse(captured)
        self.engine.llm.responses = [fixtures.response({"speech": "Current configuration confirmed."})]
        with patch("companion_v01.agent.subagents.driver.resolve_subagent_route",
                wraps=resolve_subagent_route) as resolved:
            adopted = self.driver(replace(request, model="current-model",
                recovery_context={"anchors": anchors, "confirm_current_route": True}),
                cancelled=lambda: False)
        self.assertEqual(adopted.status, "succeeded", adopted)
        self.assertEqual(resolved.call_args.kwargs["frozen_model"], "current-model")
        self.assertEqual(captured[0].target.model, "current-model")
        self.assertEqual(captured[0].reasoning_effort, "low")
        self.assertNotEqual(captured[0].max_output_tokens, 99)
        self.assertNotEqual(captured[0].timeout_seconds, 99)


if __name__ == "__main__":
    unittest.main()
