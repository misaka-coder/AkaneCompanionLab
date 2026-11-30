"""Durable agent model recovery uses the original SQLite jobs and claims."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore


class AgentJobRecoveryStoreTests(unittest.TestCase):
    owner = HostJobOwner("profile", "parent")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "jobs.db"
        self.now = 100.0
        self.store = HostJobStore(self.path, clock=lambda: self.now)
        self.serial = 0

    def create(self, *, child="child", due=None, pack="pack", channel="desktop", source="subagent"):
        self.serial += 1
        return self.store.create(owner=self.owner, capability_source=source, capability_id="agent_run",
            payload={"child_session_id": child}, idempotency_key=f"run-{self.serial}",
            argument_fingerprint=f"fingerprint-{self.serial}", character_pack_id=pack,
            channel=channel, available_at=due)["job_id"]

    def claim(self, job_id):
        receipt = self.store.claim(job_id, worker_id="worker", lease_seconds=50)
        self.assertTrue(receipt["ok"], receipt)
        return receipt["job"]

    def human_input(self, job_id, source="new-human"):
        return self.store.append_subagent_input(job_id, owner=self.owner, source_id=source,
            task="Please check the saved work", message={"sender_kind":"human", "sender_id":"desktop:owner",
                "message_id":source}, next_run={"payload":{"model":"current-model",
                "execution_context":{"actor_stable_id":"desktop:owner"}}, "delivery_target":"human-target"})

    def test_manual_failure_hands_human_input_and_pending_system_result_to_one_fresh_run(self):
        job = self.claim(self.create())
        self.release(job, self.stage(job), manual="goal_authority_changed")
        self.store.append_subagent_input(job.job_id, owner=self.owner, source_id="system-result",
            task="Completed tool evidence", message={"sender_kind":"host", "message_id":"system-result"})
        self.assertEqual(self.get(job.job_id).status, "paused")
        accepted = self.human_input(job.job_id)
        self.assertTrue(accepted["ok"], accepted)
        self.assertNotEqual(accepted["job_id"], job.job_id)
        successor = self.get(accepted["job_id"])
        self.assertEqual(successor.payload["task"], "Please check the saved work")
        self.assertEqual(successor.payload["model"], "current-model")
        self.assertEqual(successor.delivery_target, "human-target")
        self.assertNotIn("agent_model_recovery", successor.checkpoint)
        self.assertEqual(successor.available_at, 100.0)
        self.assertEqual([item["source_id"] for item in self.store.subagent_inputs(successor.job_id, owner=self.owner)],
                         ["system-result"])
        original = self.get(job.job_id)
        self.assertEqual(original.status, "failed")
        self.assertEqual(original.last_error, "goal_authority_changed")
        self.assertTrue(all(item["deferred_job_id"] == successor.job_id for item in original.checkpoint["inputs"]))
        self.assertEqual(self.store.pending_completions(), [])
        reopened = HostJobStore(self.path, clock=lambda: self.now)
        duplicate = reopened.handoff_agent_recovery_input(job.job_id, owner=self.owner, source_id="new-human",
            expected_attempts=job.attempts, expected_revision=2)
        self.assertTrue(duplicate["duplicate"], duplicate)
        self.assertEqual(duplicate["job_id"], successor.job_id)
        self.assertTrue(reopened.claim(successor.job_id, worker_id="immediate")["ok"])

    def test_manual_handoff_does_not_inherit_service_cooldown_or_retry_after(self):
        from companion_v01.model_runtime.failures import ModelFailure

        cooldown_job = self.claim(self.create(child="cooldown-child"))
        cooldown_business = self.business()
        cooldown_failure = {name: None for name in ModelFailure.__dataclass_fields__}
        cooldown_failure.update(kind="service_cooldown", received_at=90.0,
            route_ref="a" * 32, route_generation=1, next_attempt_at=5000.0)
        cooldown_business["handoff"] = {"version": 2, "action": "finish", "eligible_for_defer": True,
            "reason": "service_cooldown", "logical_request_id": "logical_cooldown",
            "failure": cooldown_failure,
            "budget": cooldown_business["handoff"]["budget"],
            "partial": {"presented": False, "resumable": False}}
        cooldown_business["next_attempt_at"] = 5000.0
        cooldown_business["retry_after_at"] = 0.0
        self.release(cooldown_job, self.stage(cooldown_job, cooldown_business),
            manual="retry_after_exceeds_episode", due=5000.0)
        cooldown_accepted = self.human_input(cooldown_job.job_id, source="human-after-cooldown")
        self.assertTrue(cooldown_accepted["ok"], cooldown_accepted)
        cooldown_successor = self.get(cooldown_accepted["job_id"])
        self.assertEqual(cooldown_successor.available_at, 100.0)
        self.assertTrue(self.store.claim(cooldown_successor.job_id, worker_id="immediate")["ok"])

        retry_after_job = self.claim(self.create(child="retry-after-child"))
        retry_after_business = self.business()
        retry_after_business["handoff"]["failure"].update(kind="http_status", status_code=429,
            error_code="rate_limit_exceeded", received_at=90.0, retry_after_s=5000.0)
        retry_after_business["next_attempt_at"] = 5090.0
        retry_after_business["retry_after_at"] = 5090.0
        self.release(retry_after_job, self.stage(retry_after_job, retry_after_business),
            manual="retry_after_exceeds_episode", due=5090.0)
        retry_after_accepted = self.human_input(retry_after_job.job_id, source="human-after-429")
        self.assertTrue(retry_after_accepted["ok"], retry_after_accepted)
        retry_after_successor = self.get(retry_after_accepted["job_id"])
        self.assertEqual(retry_after_successor.available_at, 100.0)
        self.assertTrue(self.store.claim(retry_after_successor.job_id, worker_id="immediate")["ok"])

    def test_manual_handoff_failure_rolls_back_new_input_and_successor(self):
        job = self.claim(self.create())
        self.release(job, self.stage(job), manual="goal_authority_changed")
        with patch.object(self.store, "_agent_save", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.human_input(job.job_id)
        self.assertEqual(self.get(job.job_id).status, "paused")
        self.assertEqual(self.store.subagent_inputs(job.job_id, owner=self.owner), [])
        self.assertEqual(len(self.store.subagent_history("child", owner=self.owner)["runs"]), 1)
        self.assertTrue(self.human_input(job.job_id)["ok"])
        self.assertEqual(len(self.store.subagent_history("child", owner=self.owner)["runs"]), 2)

    def test_explicit_user_pause_keeps_mailbox_and_cannot_be_replaced(self):
        job = self.claim(self.create())
        released = self.release(job, self.stage(job), manual="user_paused")
        receipt = self.human_input(job.job_id)
        self.assertNotIn("job_id", receipt)
        repair = self.store.handoff_agent_recovery_input(job.job_id, owner=self.owner, source_id="new-human",
            expected_attempts=job.attempts, expected_revision=released["revision"])
        self.assertFalse(repair["ok"])
        self.assertEqual(self.get(job.job_id).status, "paused")

    def test_existing_stranded_input_requires_exact_owner_attempt_and_revision(self):
        job = self.claim(self.create())
        released = self.release(job, self.stage(job), manual="goal_authority_changed")
        with patch.object(self.store, "_handoff_agent_recovery_input", return_value=None):
            self.human_input(job.job_id)
        for owner, attempts, revision in ((HostJobOwner("other", "parent"), job.attempts, released["revision"]),
                (self.owner, job.attempts + 1, released["revision"]), (self.owner, job.attempts, released["revision"] + 1)):
            result = self.store.handoff_agent_recovery_input(job.job_id, owner=owner, source_id="new-human",
                expected_attempts=attempts, expected_revision=revision)
            self.assertFalse(result["ok"], result)
        result = self.store.handoff_agent_recovery_input(job.job_id, owner=self.owner, source_id="new-human",
            expected_attempts=job.attempts, expected_revision=released["revision"])
        self.assertTrue(result["ok"], result)

    def test_input_handoff_survives_reopen_and_precedes_later_queued_runs(self):
        job = self.claim(self.create())
        for source in ("first-input", "second-input"):
            self.assertTrue(self.store.append_subagent_input(job.job_id, owner=self.owner,
                source_id=source, task=source)["ok"])
        later = self.create()
        self.store.append_subagent_input(job.job_id, owner=self.owner, source_id="after-later", task="after-later")
        self.assertTrue(self.store.seal_subagent_inputs(job.job_id, owner=self.owner,
            defer_pending=True, execution_epoch=job.attempts))
        self.assertTrue(self.store.seal_subagent_inputs(job.job_id, owner=self.owner,
            defer_pending=True, execution_epoch=job.attempts))
        reopened = HostJobStore(self.path, clock=lambda: self.now)
        self.assertEqual(reopened.subagent_inputs(job.job_id, owner=self.owner), [])
        self.assertTrue(reopened.succeed(job.job_id, claim_token=job.claim_token)["ok"])
        for source in ("first-input", "second-input"):
            head = reopened.subagent_run_head(job.job_id)
            self.assertEqual(head.payload["task"], source)
            self.assertEqual(reopened.subagent_input_receipt("child", source,
                owner=self.owner)["job_id"], head.job_id)
            self.assertFalse(reopened.claim(later, worker_id="later")["ok"])
            claim = reopened.claim(head.job_id, worker_id="next")
            self.assertTrue(claim["ok"], claim)
            self.assertTrue(reopened.succeed(head.job_id, claim_token=claim["claim_token"])["ok"])
        self.assertEqual(reopened.subagent_run_head(job.job_id).job_id, later)
        claim = reopened.claim(later, worker_id="later")
        self.assertTrue(claim["ok"], claim)
        reopened.succeed(later, claim_token=claim["claim_token"])
        self.assertEqual(reopened.subagent_run_head(job.job_id).payload["task"], "after-later")

    def test_input_handoff_rolls_back_all_successors_with_the_admission_gate(self):
        job = self.claim(self.create())
        for source in ("one", "two"):
            self.store.append_subagent_input(job.job_id, owner=self.owner, source_id=source, task=source)
        original = self.store._defer_subagent_input
        def fail_second(connection, row, binding, item):
            original(connection, row, binding, item)
            if item["source_id"] == "two":
                raise RuntimeError("transaction interrupted")
        with patch.object(self.store, "_defer_subagent_input", side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError, "transaction interrupted"):
                self.store.seal_subagent_inputs(job.job_id, owner=self.owner,
                    defer_pending=True, execution_epoch=job.attempts)
        saved = self.store.get(job.job_id, owner=self.owner)
        self.assertFalse(saved.checkpoint.get("closed_to_input"))
        self.assertEqual(len(self.store.subagent_inputs(job.job_id, owner=self.owner)), 2)
        self.assertEqual(len(self.store.subagent_history("child", owner=self.owner)["runs"]), 1)
        self.assertTrue(self.store.seal_subagent_inputs(job.job_id, owner=self.owner,
            defer_pending=True, execution_epoch=job.attempts))
        self.assertEqual(len(self.store.subagent_history("child", owner=self.owner)["runs"]), 3)

    def test_input_handoff_rejects_stale_execution_and_revoked_authority(self):
        job = self.claim(self.create())
        self.store.append_subagent_input(job.job_id, owner=self.owner, source_id="one", task="one")
        self.assertFalse(self.store.seal_subagent_inputs(job.job_id, owner=self.owner,
            defer_pending=True, execution_epoch=job.attempts + 1))
        self.store.request_cancel(job.job_id, owner=self.owner)
        self.assertFalse(self.store.seal_subagent_inputs(job.job_id, owner=self.owner,
            defer_pending=True, execution_epoch=job.attempts))
        self.assertEqual(len(self.store.subagent_inputs(job.job_id, owner=self.owner)), 1)
        self.assertEqual(len(self.store.subagent_history("child", owner=self.owner)["runs"]), 1)

    def test_input_handoff_uses_the_incoming_frozen_authority_and_model(self):
        created = self.store.create(owner=self.owner, capability_source="subagent", capability_id="agent_run",
            payload={"child_session_id": "child", "model": "old-model", "execution_context": {
                "actor_stable_id": "qq:original", "authorization_profile_user_id": "original-grant"}},
            idempotency_key="original", argument_fingerprint="original")
        job = self.claim(created["job_id"])
        incoming = {"actor_stable_id": "qq:operator", "authorization_profile_user_id": "operator-grant"}
        self.store.append_subagent_input(job.job_id, owner=self.owner, source_id="operator-input",
            task="next question", message={"message_id": "message-next", "sender_id": "qq:operator"},
            next_run={"payload": {"execution_context": incoming, "model": "new-model"}})
        self.assertTrue(self.store.seal_subagent_inputs(job.job_id, owner=self.owner,
            defer_pending=True, execution_epoch=job.attempts))
        self.store.succeed(job.job_id, claim_token=job.claim_token)
        next_job = self.store.subagent_run_head(job.job_id)
        self.assertEqual(next_job.payload["execution_context"], incoming)
        self.assertEqual(next_job.payload["model"], "new-model")
        self.assertEqual(next_job.payload["message_id"], "message-next")

    def test_input_handoff_preserves_the_latest_deferred_project_selection(self):
        job = self.claim(self.create())
        self.store.rebind_subagent_project("child", owner=self.owner, working_directory="old-project",
            project_id="old", defer_if_busy=True)
        self.store.append_subagent_input(job.job_id, owner=self.owner, source_id="one", task="one")
        later = self.create()
        self.store.rebind_subagent_project("child", owner=self.owner, working_directory="new-project",
            project_id="new", defer_if_busy=True)
        self.store.append_subagent_input(job.job_id, owner=self.owner, source_id="two", task="two")
        self.assertTrue(self.store.seal_subagent_inputs(job.job_id, owner=self.owner,
            defer_pending=True, execution_epoch=job.attempts))
        binding = self.store.rebind_subagent_project_state("child", owner=self.owner)
        self.assertEqual(binding, {"working_directory": "new-project", "project_id": "new"})
        for item in self.store.get(job.job_id, owner=self.owner).checkpoint["inputs"]:
            successor = self.store.get(item["deferred_job_id"], owner=self.owner)
            self.assertEqual(successor.payload["working_directory"], "new-project")
            self.assertEqual(successor.checkpoint["project_binding"]["project_id"], "new")
        self.assertEqual(self.store.get(later, owner=self.owner).checkpoint["next_project_binding"]["project_id"], "new")

    def business(self):
        return {"anchors": {"input_source_id": "source_1", "turn_id": "turn_1"},
            "route_ref": "route_opaque", "project_ref": "proj_opaque",
            "episode": {"started_at": 90.0, "probe_index": 0, "actual_requests": 5,
                "transport_failures": 5, "timeout_failures": 0, "timeout_followup_requests": 0,
                "format_repairs": 0, "compatibility_adjustments": 0},
            "handoff": {"version": 1, "action": "finish", "eligible_for_defer": True,
                "reason": "budget_exhausted", "logical_request_id": "logical_1",
                "failure": {"kind": "connection", "status_code": None, "error_code": None,
                    "retry_after_s": None, "received_at": None, "timeout_phase": None,
                    "response_elapsed_s": None, "first_output_elapsed_s": None,
                    "last_progress_elapsed_s": None, "elapsed_s": None, "compatibility": None},
                "budget": {"window_s": 120.0, "max_requests": 5, "include_first": False,
                    "actual_requests": 5, "transport_failures": 5, "timeout_failures": 0,
                    "timeout_followup_requests": 0, "format_repairs": 0, "compatibility_adjustments": 0,
                    "elapsed_s": 30.0, "remaining_s": 90.0},
                "partial": {"presented": False, "resumable": False}},
            "next_attempt_at": 150.0, "retry_after_at": 160.0}

    def stage(self, job, business=None):
        receipt = self.store.stage_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=job.attempts, checkpoint=self.business() if business is None else business)
        self.assertTrue(receipt["ok"], receipt)
        return receipt

    def release(self, job, stage, *, manual="", due=120.0):
        receipt = self.store.release_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=job.attempts, expected_revision=stage["revision"], available_at=due,
            manual_reason=manual)
        self.assertTrue(receipt["ok"], receipt)
        return receipt

    def get(self, job_id):
        return self.store.get(job_id, owner=self.owner)

    def test_stage_is_running_and_release_is_same_queued_job_without_completion(self):
        job = self.claim(self.create())
        stage = self.stage(job)
        staged = self.get(job.job_id)
        self.assertEqual(staged.status, "running")
        self.assertEqual(staged.claim_token, job.claim_token)
        self.assertEqual(stage["execution_epoch"], 1)
        self.assertEqual(staged.checkpoint["agent_model_recovery"]["stage"], "staged")
        self.assertFalse(self.store.claim(job.job_id, worker_id="other")["ok"])
        released = self.release(job, stage)
        persisted = self.get(job.job_id)
        self.assertEqual(persisted.status, "queued")
        self.assertEqual(persisted.available_at, 160.0)
        self.assertEqual(persisted.attempts, 1)
        self.assertEqual(persisted.recovery_epoch, 0)
        self.assertEqual(persisted.claim_token, "")
        self.assertEqual(persisted.lease_until, 0)
        self.assertEqual(persisted.completion_event_id, job.completion_event_id)
        self.assertEqual(persisted.completion_status, job.completion_status)
        self.assertEqual(persisted.checkpoint["agent_model_recovery"]["stage"], "waiting_service")
        self.assertGreater(released["revision"], stage["revision"])
        self.assertEqual(self.store.pending_completions(), [])

    def test_recovery_totals_survive_episodes_and_count_sdk_admission_not_http(self):
        from companion_v01.model_runtime.retry import RequestBudget
        job = self.claim(self.create())
        released = self.release(job, self.stage(job))
        self.now = 160
        resumed = self.claim(job.job_id)
        budget = RequestBudget.generation(max_requests=1)
        budget.admit()  # No SDK transport/create implementation is invoked here.
        http_calls = 0
        cleared = self.store.clear_agent_recovery(job.job_id, claim_token=resumed.claim_token,
            expected_attempts=2, expected_revision=released["revision"], budget_snapshot=budget.snapshot())
        self.assertTrue(cleared["ok"], cleared)
        self.assertEqual(http_calls, 0)
        self.assertEqual(self.get(job.job_id).checkpoint["agent_model_recovery"]["recovery_totals"]["actual_requests"], 6)
        for epoch, revision in ((1, cleared["revision"]), (2, released["revision"]), (2, cleared["revision"])):
            self.assertFalse(self.store.clear_agent_recovery(job.job_id, claim_token=resumed.claim_token,
                expected_attempts=epoch, expected_revision=revision, budget_snapshot=budget.snapshot())["ok"])
        second = self.business()
        second["handoff"]["logical_request_id"] = "second-failure-scope"
        second["handoff"]["budget"].update(actual_requests=2, transport_failures=2)
        second["episode"].update(started_at=160, actual_requests=2, transport_failures=2)
        staged = self.stage(resumed, second)
        self.assertEqual(self.get(job.job_id).checkpoint["agent_model_recovery"]["recovery_totals"]["actual_requests"], 8)
        self.assertFalse(self.store.stage_agent_recovery(job.job_id, claim_token=resumed.claim_token,
            expected_attempts=2, checkpoint=second)["ok"])
        self.assertEqual(self.get(job.job_id).checkpoint["agent_model_recovery"]["recovery_totals"]["actual_requests"], 8)
        self.assertGreater(staged["revision"], cleared["revision"])

    def test_blocked_same_handoff_does_not_count_budget_twice_and_auth_never_defers(self):
        job = self.claim(self.create())
        self.release(job, self.stage(job))
        self.now = 160
        resumed = self.claim(job.job_id)
        staged = self.stage(resumed)
        self.assertEqual(self.get(job.job_id).checkpoint["agent_model_recovery"]["recovery_totals"]["actual_requests"], 5)
        self.release(resumed, staged, manual="route_identity_unverifiable")
        other = self.claim(self.create(child="auth"))
        invalid = self.business()
        invalid["handoff"]["failure"].update(kind="http_status", status_code=401)
        self.assertFalse(self.store.stage_agent_recovery(other.job_id, claim_token=other.claim_token,
            expected_attempts=other.attempts, checkpoint=invalid)["ok"])

    def test_future_head_blocks_exact_and_next_tail_but_not_another_child(self):
        head = self.create(due=200)
        tail = self.create()
        other = self.create(child="other")
        self.assertFalse(self.store.claim(tail, worker_id="tail-worker")["ok"])
        next_job = self.store.claim_next(worker_id="next")["job"]
        self.assertEqual(next_job.job_id, other)
        self.assertEqual(self.store.claim_next(worker_id="idle")["status"], "idle")
        self.now = 200
        self.assertEqual(self.store.claim_next(worker_id="head")["job"].job_id, head)
        self.assertFalse(self.store.claim(tail, worker_id="tail-worker")["ok"])

    def test_paused_head_blocks_tail_and_scope_is_exact(self):
        head = self.create()
        self.store.control(head, owner=self.owner, action="pause")
        tail = self.create()
        other_pack = self.create(pack="other")
        other_channel = self.create(channel="qq")
        self.assertFalse(self.store.claim(tail, worker_id="tail")["ok"])
        self.claim(other_pack)
        self.claim(other_channel)

    def test_claim_next_race_has_one_winner_and_does_not_claim_tail(self):
        head = self.create()
        self.create()
        barrier = Barrier(2)
        def work(index):
            other = HostJobStore(self.path, clock=lambda: self.now)
            barrier.wait()
            return other.claim_next(worker_id=f"worker-{index}")
        with ThreadPoolExecutor(max_workers=2) as executor:
            receipts = list(executor.map(work, [1, 2]))
        self.assertEqual(sum(bool(r["ok"]) for r in receipts), 1)
        self.assertEqual(next(r["job"].job_id for r in receipts if r["ok"]), head)
        self.assertEqual(self.get(head).attempts, 1)

    def test_stale_token_attempts_revision_and_repeated_release_are_rejected(self):
        job = self.claim(self.create())
        for token, attempts in (("stale", 1), (job.claim_token, 0), (job.claim_token, True)):
            self.assertFalse(self.store.stage_agent_recovery(job.job_id, claim_token=token,
                expected_attempts=attempts, checkpoint=self.business())["ok"])
        stage = self.stage(job)
        for token, attempts, revision in (("stale", 1, stage["revision"]), (job.claim_token, 2, stage["revision"]),
                (job.claim_token, 1, stage["revision"] + 1), (job.claim_token, 1, True)):
            self.assertFalse(self.store.release_agent_recovery(job.job_id, claim_token=token,
                expected_attempts=attempts, expected_revision=revision, available_at=200)["ok"])
        self.release(job, stage)
        self.assertFalse(self.store.release_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=1, expected_revision=stage["revision"], available_at=200)["ok"])

    def test_expired_stage_and_release_never_publish_waiting(self):
        job = self.claim(self.create())
        self.now = 151
        self.assertFalse(self.store.stage_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=1, checkpoint=self.business())["ok"])
        self.now = 100
        stage = self.stage(job)
        self.now = 151
        self.assertFalse(self.store.release_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=1, expected_revision=stage["revision"], available_at=200)["ok"])
        self.assertFalse(self.store.renew_claim(job.job_id, claim_token=job.claim_token))
        persisted = self.get(job.job_id)
        self.assertEqual(persisted.recovery_state, "unknown")
        self.assertEqual(persisted.recovery_epoch, 1)
        self.assertEqual(persisted.checkpoint["agent_model_recovery"]["stage"], "manual_required")
        self.assertEqual(persisted.checkpoint["agent_model_recovery"]["manual_reason"], "execution_unknown")
        self.assertGreater(persisted.checkpoint["agent_model_recovery"]["revision"], stage["revision"])

    def test_restart_between_stage_and_release_is_unknown_not_replayed(self):
        job = self.claim(self.create())
        stage = self.stage(job)
        reopened = HostJobStore(self.path, clock=lambda: self.now)
        self.assertEqual(reopened.recover_abandoned_claims(), 1)
        recovered = reopened.get(job.job_id, owner=self.owner)
        self.assertEqual(recovered.recovery_state, "unknown")
        self.assertEqual(recovered.recovery_epoch, 1)
        self.assertEqual(recovered.attempts, 1)
        self.assertEqual(reopened.pending_job_ids(), [])
        self.assertFalse(reopened.release_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=1, expected_revision=stage["revision"], available_at=200)["ok"])
        self.assertFalse(reopened.control(job.job_id, owner=self.owner, action="resume")["ok"])

    def test_restart_after_release_is_durable_but_can_be_marked_manual(self):
        job = self.claim(self.create())
        release = self.release(job, self.stage(job))
        reopened = HostJobStore(self.path, clock=lambda: self.now)
        self.assertEqual(reopened.recover_abandoned_claims(), 0)
        self.assertEqual(reopened.pending_job_ids(capability_source="subagent"), [])
        self.assertEqual(reopened.pending_job_ids(capability_source="subagent", include_future=True), [job.job_id])
        manual = reopened.mark_agent_recovery_manual(job.job_id, owner=self.owner, expected_attempts=1,
            expected_revision=release["revision"], reason="route_identity_unverifiable")
        self.assertTrue(manual["ok"])
        self.now = 300
        self.assertFalse(reopened.claim(job.job_id, worker_id="no-auto")["ok"])
        self.assertEqual(reopened.get(job.job_id, owner=self.owner).status, "paused")

    def test_stop_between_stage_release_invalidates_and_preserves_stop(self):
        job = self.claim(self.create())
        stage = self.stage(job)
        self.assertTrue(self.store.request_cancel(job.job_id, owner=self.owner)["ok"])
        self.assertFalse(self.store.release_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=1, expected_revision=stage["revision"], available_at=200)["ok"])
        self.assertEqual(self.get(job.job_id).control_state, "stopping")
        self.assertTrue(self.store.confirm_cancelled(job.job_id, claim_token=job.claim_token)["ok"])

    def test_pause_between_stage_release_invalidates_revision_and_prevents_resume_bypass(self):
        job = self.claim(self.create())
        stage = self.stage(job)
        self.assertTrue(self.store.control(job.job_id, owner=self.owner, action="pause", running_pause=True)["ok"])
        paused = self.get(job.job_id)
        self.assertGreater(paused.checkpoint["agent_model_recovery"]["revision"], stage["revision"])
        self.assertFalse(self.store.release_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=1, expected_revision=stage["revision"], available_at=200)["ok"])
        self.assertFalse(self.store.control(job.job_id, owner=self.owner, action="resume", running_pause=True)["ok"])
        self.assertEqual(self.get(job.job_id).control_state, "paused")

    def test_continue_same_job_exact_receipt_dedup_and_no_early_retry_after(self):
        job = self.claim(self.create())
        released = self.release(job, self.stage(job), manual="episode_exhausted")
        args = dict(owner=self.owner, expected_attempts=1, expected_revision=released["revision"], request_id="continue-1")
        receipt = self.store.continue_agent_recovery(job.job_id, **args)
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(self.store.continue_agent_recovery(job.job_id, **args), receipt)
        self.assertEqual(self.get(job.job_id).available_at, 160)
        self.assertFalse(self.store.claim(job.job_id, worker_id="too-early")["ok"])
        self.now = 160
        new_claim = self.claim(job.job_id)
        self.assertEqual(new_claim.attempts, 2)
        self.assertEqual(self.store.continue_agent_recovery(job.job_id, **args), receipt)
        self.assertEqual(self.get(job.job_id).claim_token, new_claim.claim_token)
        self.assertFalse(self.store.continue_agent_recovery(job.job_id, **{**args, "expected_attempts": 2})["ok"])
        self.assertFalse(self.store.continue_agent_recovery(job.job_id, **{**args, "request_id": "stale-button"})["ok"])

    def test_server_retry_after_is_lower_bound_even_if_business_due_is_earlier(self):
        job = self.claim(self.create())
        business = self.business()
        business["handoff"]["failure"].update(kind="http_status", status_code=429, received_at=90, retry_after_s=200)
        released = self.release(job, self.stage(job, business), manual="retry_after_exceeds_episode")
        self.store.continue_agent_recovery(job.job_id, owner=self.owner, expected_attempts=1,
            expected_revision=released["revision"], request_id="continue-1")
        self.assertEqual(self.get(job.job_id).available_at, 290)
        self.now = 289
        self.assertFalse(self.store.claim(job.job_id, worker_id="early")["ok"])

    def test_continue_checks_owner_attempts_revision_head_cancel_and_does_not_create_run(self):
        job = self.claim(self.create())
        released = self.release(job, self.stage(job), manual="manual_required")
        args = dict(owner=self.owner, expected_attempts=1, expected_revision=released["revision"], request_id="continue-1")
        for change in ({"owner": HostJobOwner("another", "parent")}, {"expected_attempts": 0}, {"expected_revision": 0}):
            self.assertFalse(self.store.continue_agent_recovery(job.job_id, **{**args, **change})["ok"])
        self.store.request_cancel(job.job_id, owner=self.owner)
        self.assertFalse(self.store.continue_agent_recovery(job.job_id, **args)["ok"])
        with self.store._connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM host_jobs").fetchone()[0], 1)

    def test_manual_mark_stale_cannot_pause_a_new_claim(self):
        job = self.claim(self.create())
        release = self.release(job, self.stage(job))
        self.now = 160
        new_claim = self.claim(job.job_id)
        self.assertFalse(self.store.mark_agent_recovery_manual(job.job_id, owner=self.owner,
            expected_attempts=1, expected_revision=release["revision"], reason="host_restart")["ok"])
        self.assertEqual(self.get(job.job_id).claim_token, new_claim.claim_token)

    def test_sibling_writes_do_not_invalidate_recovery_revision_or_get_overwritten(self):
        job = self.claim(self.create())
        with self.store._connect() as connection:
            connection.execute("UPDATE host_jobs SET checkpoint_json = ?, checkpoint_version = 40 WHERE job_id = ?",
                (json.dumps({"initial_input_recorded": True, "inputs": [{"input_id": "one"}]}), job.job_id))
        stage = self.stage(job)
        self.assertEqual(stage["revision"], 1)
        with self.store._connect() as connection:
            connection.execute("UPDATE host_jobs SET checkpoint_json = json_set(checkpoint_json, '$.progress', json(?)), "
                "checkpoint_version = checkpoint_version + 1 WHERE job_id = ?", ('[{"kind":"running"}]', job.job_id))
        release = self.release(job, stage)
        persisted = self.get(job.job_id)
        self.assertEqual(persisted.checkpoint["inputs"], [{"input_id": "one"}])
        self.assertEqual(persisted.checkpoint["progress"], [{"kind": "running"}])
        self.assertTrue(persisted.checkpoint["initial_input_recorded"])
        self.assertEqual(release["revision"], 2)
        self.assertEqual(persisted.checkpoint_version, 43)

    def test_clear_success_keeps_monotonic_revision_and_siblings(self):
        job = self.claim(self.create())
        release = self.release(job, self.stage(job))
        self.now = 160
        new_claim = self.claim(job.job_id)
        cleared = self.store.clear_agent_recovery(job.job_id, claim_token=new_claim.claim_token,
            expected_attempts=2, expected_revision=release["revision"])
        self.assertTrue(cleared["ok"], cleared)
        self.assertGreater(cleared["revision"], release["revision"])
        self.assertEqual(self.get(job.job_id).checkpoint["agent_model_recovery"]["stage"], "cleared")
        self.assertTrue(self.store.succeed(job.job_id, claim_token=new_claim.claim_token)["ok"])
        reopened = HostJobStore(self.path, clock=lambda: self.now)
        self.assertEqual(reopened.read_agent_recovery(job.job_id, owner=self.owner)["revision"], cleared["revision"] + 1)
        self.assertEqual(self.get(job.job_id).status, "succeeded")

    def test_unsupported_checkpoint_can_be_queried_and_stopped_but_not_auto_claimed(self):
        job_id = self.create()
        self.assertEqual(self.store.read_agent_recovery(job_id, owner=self.owner)["recovery"], {})
        with self.store._connect() as connection:
            connection.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                (json.dumps({"agent_model_recovery": {"version": 999, "stage": "waiting_service"}}), job_id))
        self.assertEqual(self.store.read_agent_recovery(job_id, owner=self.owner)["status"], "unsupported")
        self.assertFalse(self.store.claim(job_id, worker_id="auto")["ok"])
        self.assertEqual(self.store.claim_next(worker_id="auto")["status"], "idle")
        self.assertFalse(self.store.control(job_id, owner=self.owner, action="resume")["ok"])
        self.assertEqual(self.store.request_cancel(job_id, owner=self.owner)["status"], "cancelled")

    def test_checkpoint_rejects_private_payload_objects_unknown_keys_nonfinite_and_path_refs(self):
        job = self.claim(self.create())
        variants = []
        for name, value in (("prompt", "private payload"), ("credentials", {"token": "secret"}),
                            ("runtime", object()), ("revision", 900), ("kind", "overridden")):
            variants.append({**self.business(), name: value})
        variants.extend([{**self.business(), "route_ref": "https://provider.example/key"},
            {**self.business(), "project_ref": "F:\\private\\project"},
            {**self.business(), "retry_after_at": float("inf")}, {**self.business(), "next_attempt_at": True}])
        invalid = self.business()
        invalid["handoff"]["failure"]["raw_body"] = "private"
        variants.append(invalid)
        invalid = self.business()
        invalid["handoff"]["failure"]["kind"] = {}
        variants.append(invalid)
        invalid = self.business()
        invalid["handoff"]["budget"]["clock"] = object()
        variants.append(invalid)
        for value in variants:
            with self.subTest(value=list(value)):
                receipt = self.store.stage_agent_recovery(job.job_id, claim_token=job.claim_token,
                    expected_attempts=1, checkpoint=value)
                self.assertFalse(receipt["ok"], receipt)
        self.assertIsNone(self.get(job.job_id).checkpoint)

    def test_unknown_and_public_partial_are_never_deferred(self):
        job = self.claim(self.create())
        for field, change in (("partial", {"presented": True, "resumable": False}),
                ("partial", {"presented": False, "resumable": True}), ("failure", {"kind": "unknown"})):
            value = self.business()
            value["handoff"][field] = change
            self.assertFalse(self.store.stage_agent_recovery(job.job_id, claim_token=job.claim_token,
                expected_attempts=1, checkpoint=value)["ok"])

    def test_release_transaction_rolls_back_checkpoint_if_lifecycle_write_fails(self):
        job = self.claim(self.create())
        stage = self.stage(job)
        # A durable SQLite trigger faults the second half, not a fake store.
        with self.store._connect() as connection:
            connection.execute("CREATE TRIGGER reject_release BEFORE UPDATE OF status ON host_jobs "
                               "WHEN NEW.status = 'queued' BEGIN SELECT RAISE(ABORT, 'release-fault'); END")
        with self.assertRaisesRegex(Exception, "release-fault"):
            self.store.release_agent_recovery(job.job_id, claim_token=job.claim_token,
                expected_attempts=1, expected_revision=stage["revision"], available_at=200)
        persisted = self.get(job.job_id)
        self.assertEqual(persisted.status, "running")
        self.assertEqual(persisted.claim_token, job.claim_token)
        self.assertEqual(persisted.checkpoint["agent_model_recovery"]["revision"], stage["revision"])
        self.assertEqual(persisted.checkpoint["agent_model_recovery"]["stage"], "staged")

    def test_two_stage_writers_only_one_wins(self):
        job = self.claim(self.create())
        barrier = Barrier(2)
        def work(_):
            store = HostJobStore(self.path, clock=lambda: self.now)
            barrier.wait()
            return store.stage_agent_recovery(job.job_id, claim_token=job.claim_token,
                expected_attempts=1, checkpoint=self.business())
        with ThreadPoolExecutor(max_workers=2) as executor:
            receipts = list(executor.map(work, [1, 2]))
        self.assertEqual(sum(r["ok"] for r in receipts), 1)
        self.assertEqual(self.get(job.job_id).checkpoint["agent_model_recovery"]["revision"], 1)

    def test_plugin_checkpoint_path_is_not_agent_recovery(self):
        job_id = self.create(source="plugin_task")
        job = self.claim(job_id)
        self.assertFalse(self.store.stage_agent_recovery(job_id, claim_token=job.claim_token,
            expected_attempts=1, checkpoint=self.business())["ok"])

    def test_stage_and_release_survive_actual_worker_exit_at_each_boundary(self):
        program = '''
import json, os, sys
from companion_v01.jobs.store.service import HostJobStore
path, job_id, token, business, mode = sys.argv[1:]
store = HostJobStore(path, clock=lambda: 100.0)
stage = store.stage_agent_recovery(job_id, claim_token=token, expected_attempts=1, checkpoint=json.loads(business))
assert stage['ok'], stage
if mode == 'release':
    result = store.release_agent_recovery(job_id, claim_token=token, expected_attempts=1,
        expected_revision=stage['revision'], available_at=160.0)
    assert result['ok'], result
os._exit(17)
'''
        for mode in ("stage", "release"):
            job = self.claim(self.create(child=f"process-{mode}"))
            result = subprocess.run([sys.executable, "-c", program, str(self.path), job.job_id,
                job.claim_token, json.dumps(self.business()), mode], capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 17, result.stderr)
            reopened = HostJobStore(self.path, clock=lambda: self.now)
            self.assertEqual(reopened.recover_abandoned_claims(), 1 if mode == "stage" else 0)
            persisted = reopened.get(job.job_id, owner=self.owner)
            self.assertEqual(persisted.status, "failed" if mode == "stage" else "queued")
            self.assertEqual(persisted.checkpoint["agent_model_recovery"]["stage"],
                             "manual_required" if mode == "stage" else "waiting_service")
            self.assertEqual(persisted.attempts, 1)

    def test_release_competes_with_stop_or_pause_in_original_transaction(self):
        for action in ("stop", "pause"):
            job = self.claim(self.create(child=f"race-{action}"))
            stage = self.stage(job)
            barrier = Barrier(2)
            def release():
                other = HostJobStore(self.path, clock=lambda: self.now)
                barrier.wait()
                return other.release_agent_recovery(job.job_id, claim_token=job.claim_token,
                    expected_attempts=1, expected_revision=stage["revision"], available_at=160)
            def control():
                other = HostJobStore(self.path, clock=lambda: self.now)
                barrier.wait()
                return other.control(job.job_id, owner=self.owner, action=action, running_pause=True)
            with ThreadPoolExecutor(max_workers=2) as executor:
                pending_release = executor.submit(release)
                pending_control = executor.submit(control)
                released, controlled = pending_release.result(), pending_control.result()
            self.assertTrue(controlled["ok"], controlled)
            persisted = self.get(job.job_id)
            self.assertNotEqual(persisted.status, "queued")
            self.assertIn(persisted.control_state, {"paused", "stopping", "stopped"})
            if released["ok"]:
                self.assertEqual(persisted.status, "cancelled" if action == "stop" else "paused")
            else:
                self.assertEqual(persisted.status, "running")
                self.assertEqual(persisted.claim_token, job.claim_token)

    def test_real_model_snapshot_field_contract(self):
        from companion_v01.model_runtime.failures import ModelFailure
        from companion_v01.model_runtime.retry import RequestBudget
        for phase in (None, "connect", "first_response", "first_output", "protocol_idle", "stream_idle", "total"):
            value = self.business()
            value["handoff"]["failure"] = ModelFailure("timeout", timeout_phase=phase).snapshot()
            value["handoff"]["budget"] = RequestBudget.generation().snapshot()
            self.stage(self.claim(self.create(child=f"child-{phase}")), value)

    def test_goal_reference_accepts_only_fixed_safe_owner_snapshot(self):
        goal = {"goal_id": "goal_123", "revision": 2, "generation": "generation_123", "actor": "desktop:master",
                "coordinates": {"profile_user_id": "profile", "session_id": "parent", "character_pack_id": "pack"}}
        for index, reference in enumerate(({}, goal, {**goal, "generation": "", "actor": ""})):
            value = self.business()
            value["goal_ref"] = reference
            staged = self.stage(self.claim(self.create(child=f"goal-{index}")), value)
            self.assertEqual(staged["job"].checkpoint["agent_model_recovery"]["goal_ref"], reference)
        job = self.claim(self.create(child="goal-invalid"))
        for reference in ({**goal, "nonce": "private"}, {**goal, "revision": True}, {**goal, "revision": 0},
                {**goal, "runtime": object()}, {**goal, "coordinates": {**goal["coordinates"], "credential": "private"}},
                {**goal, "coordinates": {}}, {**goal, "generation": "https://provider.example/key"}):
            value = self.business()
            value["goal_ref"] = reference
            self.assertFalse(self.store.stage_agent_recovery(job.job_id, claim_token=job.claim_token,
                expected_attempts=1, checkpoint=value)["ok"])

    def test_goal_authority_change_can_mark_queued_recovery_manual_without_claim(self):
        job = self.claim(self.create())
        released = self.release(job, self.stage(job))
        manual = self.store.mark_agent_recovery_manual(job.job_id, owner=self.owner, expected_attempts=1,
            expected_revision=released["revision"], reason="goal_authority_changed")
        self.assertTrue(manual["ok"], manual)
        self.assertEqual(self.get(job.job_id).status, "paused")
        self.assertEqual(self.get(job.job_id).attempts, 1)
        self.assertEqual(self.get(job.job_id).checkpoint["agent_model_recovery"]["manual_reason"], "goal_authority_changed")

    def test_control_cas_rejects_old_attempt_after_release_and_new_claim_without_mutation(self):
        job = self.claim(self.create())
        release = self.release(job, self.stage(job))
        self.now = 160
        current = self.claim(job.job_id)
        before = self.get(job.job_id)
        for action in ("pause", "resume", "stop"):
            result = self.store.control(job.job_id, owner=self.owner, action=action, running_pause=True,
                expected_attempts=job.attempts, expected_recovery_revision=release["revision"])
            self.assertEqual(result["status"], "stale", result)
        result = self.store.request_cancel(job.job_id, owner=self.owner, expected_attempts=job.attempts,
            expected_recovery_revision=release["revision"])
        self.assertEqual(result["status"], "stale")
        self.assertEqual(self.get(job.job_id), before)
        self.assertEqual(self.get(job.job_id).claim_token, current.claim_token)

    def test_control_cas_rejects_old_recovery_revision_without_invalidating_current_stage(self):
        job = self.claim(self.create())
        staged = self.stage(job)
        before = self.get(job.job_id)
        for attempts, revision in ((1, 0), (1, True), (True, staged["revision"])):
            for action in ("pause", "stop"):
                result = self.store.control(job.job_id, owner=self.owner, action=action, running_pause=True,
                    expected_attempts=attempts, expected_recovery_revision=revision)
                self.assertEqual(result["status"], "stale", result)
        self.assertEqual(self.get(job.job_id), before)
        accepted = self.store.request_cancel(job.job_id, owner=self.owner, expected_attempts=1,
            expected_recovery_revision=staged["revision"])
        self.assertTrue(accepted["ok"], accepted)
        self.assertEqual(self.get(job.job_id).control_state, "stopping")
        self.assertEqual(self.get(job.job_id).checkpoint["agent_model_recovery"]["revision"], staged["revision"] + 1)

    def test_control_cas_legacy_zero_revision_and_unsupported_checkpoint_remain_stoppable(self):
        legacy = self.create(child="legacy")
        self.assertTrue(self.store.control(legacy, owner=self.owner, action="pause", expected_attempts=0,
            expected_recovery_revision=0)["ok"])
        self.assertTrue(self.store.control(legacy, owner=self.owner, action="resume", expected_attempts=0,
            expected_recovery_revision=0)["ok"])
        unsupported = self.create(child="unsupported")
        with self.store._connect() as connection:
            connection.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                (json.dumps({"agent_model_recovery": {"version": 999, "revision": 8}}), unsupported))
        result = self.store.control(unsupported, owner=self.owner, action="stop", expected_attempts=0,
            expected_recovery_revision=8)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.get(unsupported).status, "cancelled")

    def test_live_cooperative_resume_requires_exact_cas_and_preserves_same_claim(self):
        for cleared in (False, True):
            self.now = 100
            job = self.claim(self.create(child=f"cooperative-{cleared}"))
            released = self.release(job, self.stage(job))
            self.now = 160
            current = self.claim(job.job_id)
            if cleared:
                self.assertTrue(self.store.clear_agent_recovery(job.job_id, claim_token=current.claim_token,
                    expected_attempts=2, expected_revision=released["revision"])["ok"])
            self.store.control(job.job_id, owner=self.owner, action="pause", running_pause=True)
            paused = self.get(job.job_id)
            revision = paused.checkpoint["agent_model_recovery"]["revision"]
            self.assertFalse(self.store.control(job.job_id, owner=self.owner, action="resume", running_pause=True)["ok"])
            receipt = self.store.control(job.job_id, owner=self.owner, action="resume", running_pause=True,
                expected_attempts=2, expected_recovery_revision=revision)
            self.assertTrue(receipt["ok"], receipt)
            resumed = self.get(job.job_id)
            self.assertEqual(resumed.status, "running")
            self.assertEqual(resumed.control_state, "running")
            self.assertEqual(resumed.claim_token, current.claim_token)
            self.assertEqual(resumed.attempts, 2)
            self.assertEqual(resumed.checkpoint["agent_model_recovery"]["revision"], revision + 1)

    def test_expired_cooperative_claim_cannot_resume_even_with_exact_cas(self):
        job = self.claim(self.create())
        released = self.release(job, self.stage(job))
        self.now = 160
        current = self.claim(job.job_id)
        self.store.control(job.job_id, owner=self.owner, action="pause", running_pause=True)
        paused = self.get(job.job_id)
        self.now = current.lease_until
        receipt = self.store.control(job.job_id, owner=self.owner, action="resume", running_pause=True,
            expected_attempts=2, expected_recovery_revision=paused.checkpoint["agent_model_recovery"]["revision"])
        self.assertFalse(receipt["ok"], receipt)
        self.assertEqual(self.get(job.job_id), paused)

    def test_drained_paused_stage_releases_only_with_latest_revision_and_user_paused(self):
        job = self.claim(self.create())
        staged = self.stage(job)
        self.store.control(job.job_id, owner=self.owner, action="pause", running_pause=True)
        current = self.get(job.job_id)
        revision = current.checkpoint["agent_model_recovery"]["revision"]
        args = dict(claim_token=job.claim_token, expected_attempts=1, available_at=200)
        self.assertFalse(self.store.release_agent_recovery(job.job_id, expected_revision=staged["revision"],
            manual_reason="user_paused", **args)["ok"])
        self.assertFalse(self.store.release_agent_recovery(job.job_id, expected_revision=revision, **args)["ok"])
        receipt = self.store.release_agent_recovery(job.job_id, expected_revision=revision,
            manual_reason="user_paused", **args)
        self.assertTrue(receipt["ok"], receipt)
        persisted = self.get(job.job_id)
        self.assertEqual(persisted.status, "paused")
        self.assertEqual(persisted.control_state, "paused")
        self.assertEqual(persisted.claim_token, "")
        self.assertEqual(persisted.checkpoint["agent_model_recovery"]["stage"], "manual_required")
        self.assertEqual(persisted.checkpoint["agent_model_recovery"]["manual_reason"], "user_paused")

    def test_drained_paused_release_still_rejects_expired_lease(self):
        job = self.claim(self.create())
        self.stage(job)
        self.store.control(job.job_id, owner=self.owner, action="pause", running_pause=True)
        paused = self.get(job.job_id)
        self.now = job.lease_until
        receipt = self.store.release_agent_recovery(job.job_id, claim_token=job.claim_token,
            expected_attempts=1, expected_revision=paused.checkpoint["agent_model_recovery"]["revision"],
            available_at=200, manual_reason="user_paused")
        self.assertFalse(receipt["ok"], receipt)
        self.assertEqual(self.get(job.job_id), paused)

    def test_real_terminal_settlements_clear_recovery_and_advance_revision(self):
        for status in ("succeeded", "failed", "cancelled"):
            job = self.claim(self.create(child=f"terminal-{status}"))
            staged = self.stage(job)
            if status == "succeeded":
                receipt = self.store.succeed(job.job_id, claim_token=job.claim_token)
            elif status == "failed":
                receipt = self.store.fail(job.job_id, claim_token=job.claim_token, error="observed", retryable=False)
            else:
                receipt = self.store.confirm_cancelled(job.job_id, claim_token=job.claim_token)
            self.assertTrue(receipt["ok"], receipt)
            persisted = self.get(job.job_id)
            self.assertEqual(persisted.status, status)
            self.assertEqual(persisted.checkpoint["agent_model_recovery"]["stage"], "cleared")
            self.assertEqual(persisted.checkpoint["agent_model_recovery"]["revision"], staged["revision"] + 1)
            self.assertEqual(persisted.checkpoint["agent_model_recovery"]["anchors"], self.business()["anchors"])

    def test_queued_stop_clears_recovery_and_restart_keeps_manual_not_cleared(self):
        job = self.claim(self.create())
        released = self.release(job, self.stage(job))
        self.assertTrue(self.store.request_cancel(job.job_id, owner=self.owner)["ok"])
        stopped = self.get(job.job_id).checkpoint["agent_model_recovery"]
        self.assertEqual(stopped["stage"], "cleared")
        self.assertEqual(stopped["revision"], released["revision"] + 1)
        other = self.claim(self.create(child="restart"))
        staged = self.stage(other)
        self.store.recover_abandoned_claims()
        unknown = self.get(other.job_id)
        self.assertEqual(unknown.recovery_state, "unknown")
        self.assertEqual(unknown.checkpoint["agent_model_recovery"]["stage"], "manual_required")
        self.assertEqual(unknown.checkpoint["agent_model_recovery"]["manual_reason"], "host_restart")
        self.assertEqual(unknown.checkpoint["agent_model_recovery"]["revision"], staged["revision"] + 1)

    def test_release_preserves_completed_artifact_references_in_original_job_not_checkpoint(self):
        job = self.claim(self.create())
        staged = self.stage(job)
        args = dict(claim_token=job.claim_token, expected_attempts=1, expected_revision=staged["revision"], available_at=160)
        self.assertFalse(self.store.release_agent_recovery(job.job_id, artifacts=({"handle": object()},), **args)["ok"])
        self.assertEqual(self.get(job.job_id).status, "running")
        first_ref = {"handle": "gen_001", "source": "generated_resources", "sha256": "abc"}
        released = self.store.release_agent_recovery(job.job_id, artifacts=(first_ref,), **args)
        self.assertTrue(released["ok"], released)
        reopened = HostJobStore(self.path, clock=lambda: self.now)
        self.assertEqual(reopened.get(job.job_id, owner=self.owner).artifacts, (first_ref,))
        self.assertNotIn("artifacts", self.get(job.job_id).checkpoint["agent_model_recovery"])
        self.now = 160
        current = self.claim(job.job_id)
        next_stage = self.stage(current)
        second_ref = {"handle": "gen_002", "source": "generated_resources"}
        self.assertTrue(self.store.release_agent_recovery(job.job_id, claim_token=current.claim_token, expected_attempts=2,
            expected_revision=next_stage["revision"], available_at=200, artifacts=(dict(first_ref), second_ref))["ok"])
        self.assertEqual(self.get(job.job_id).artifacts, (first_ref, second_ref))


if __name__ == "__main__":
    unittest.main()
