"""Real scheduler -> AgentMessageService -> original Jobs admission, no network/model.

Only executor scheduling is held so tests can deterministically control the real
Job transitions. Temporary SQLite stores remain the only queue/state authority.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope, AgentMessageService
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.store import MemoryStore
from tests import test_initiative_scheduler as fixtures
from tests.test_agent_messages import _Engine, _HoldingBackgroundTasks, _providers

NOW = fixtures.NOW


def bind_agent_runtime(fixture, parent, reference):
    """Use the production message/Jobs owners with existing controlled model ports."""
    store = HostJobStore(Path(fixture._tmp.name) / "agent-jobs.db")
    ports = _Engine(store)
    engine = fixture.engine
    engine.job_store, engine.llm = store, ports.llm
    for name in ("_get_project_workspace_service", "_resolve_client_protocol_context",
                 "_resolve_capability_selection", "_resolve_turn_speaker_identity"):
        setattr(engine, name, getattr(ports, name))
    runtime = HostSubagentJobRuntime(store=store, providers=_providers(lambda *a, **k: None),
        provider_name="in_process", background_tasks=_HoldingBackgroundTasks(),
        memory_deleter=ports.memcore_manager.forget_subagent)
    messages = AgentMessageService(engine=engine, subagent_jobs=runtime)
    engine.host_subagent_jobs, engine.agent_messages = runtime, messages
    result = runtime.register(owner=HostJobOwner(parent["profile_user_id"], parent["session_id"]),
        label="fixture", character_pack_id=parent["character_pack_id"], channel="desktop_pet",
        actor_id="desktop:master", idempotency_key="registered-agent", conversation_ref=reference)
    assert result["ok"], result
    return runtime, messages, result["agent_id"]


class InitiativeAgentHandoffTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.InitiativeSchedulerTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.parent = dict(profile_user_id="master", session_id="desktop-parent", character_pack_id="cecilia")
        refs = ConversationReferenceAuthority(Path(self.f._tmp.name) / "refs.key", instance_id="test")
        self.f.scheduler.conversation_refs = refs
        self.reference = refs.issue_desktop(**self.parent)
        self.runtime, self.messages, self.agent = bind_agent_runtime(self.f, self.parent, self.reference)
        self.owner = HostJobOwner("master", "desktop-parent")
        self.scope = dict(profile_user_id=self.agent, session_id=self.agent,
                          character_pack_id="cecilia", channel="desktop_pet")
        self.wake = dict(agent_id=self.agent, parent_coordinates=self.parent,
            conversation_ref=self.reference, actor_stable_id="desktop:master",
            actor_profile_user_id="master", authorization_profile_user_id="master")
        self.f.service.set_enabled(**self.scope, enabled=True, now_ts=NOW - 1)
        self.rule = self.f.service.add_rule(**self.scope, reason="test wake",
            trigger={"kind": "timer", "after_minutes": 1}, now_ts=NOW - 60, wake_context=self.wake)

    def tick(self, now=NOW):
        return asyncio.run(self.f.scheduler.tick(now_ts=now))

    def human(self, source="human-input"):
        return self.messages.send(AgentMessageRequest(message_id=source, sender="human", sender_id="desktop:master",
            recipient="subagent", recipient_agent_id=self.agent, body="Human work " + source,
            scope=AgentMessageScope(**self.parent, channel="desktop_pet", actor_stable_id="desktop:master")))

    def pending(self):
        return self.f.store.list_initiative_pending_fires(**self.scope)[0]

    def job(self, pending=None):
        return self.runtime.store.get((pending or self.pending())["item_id"].removeprefix("initiative-job:"), owner=self.owner)

    def finish(self, job_id):
        claimed = self.runtime.store.claim(job_id, worker_id="controlled-test")
        self.assertTrue(claimed["ok"], claimed)
        result = self.runtime.store.succeed(job_id, claim_token=claimed["claim_token"], result_summary="finished")
        self.assertTrue(result["ok"], result)

    def test_two_ticks_and_duplicate_submission_keep_original_message_job_and_actor(self):
        async def ticks():
            return await asyncio.gather(self.f.scheduler.tick(now_ts=NOW), self.f.scheduler.tick(now_ts=NOW))
        self.assertEqual(sum(row["fired"] for row in asyncio.run(ticks())), 1)
        pending, job = self.pending(), self.job()
        self.assertEqual(job.payload["message_id"], "initiative:" + pending["decision_id"])
        self.assertEqual(job.owner, self.owner)
        self.assertEqual(job.payload["child_session_id"], self.agent)
        context = job.payload["execution_context"]
        self.assertEqual(context["actor_stable_id"], "desktop:master")
        self.assertEqual(context["authorization_profile_user_id"], "master")
        self.assertEqual(job.payload["input_record"]["initiative_fire"]["decision_id"], pending["decision_id"])
        intent = SimpleNamespace(message=job.payload["task"], conversation_ref=self.reference,
            initiative_rule_id=self.rule["rule_id"], initiative_fire=job.payload["input_record"]["initiative_fire"])
        duplicate = self.messages.submit_initiative_wake(intent, wake_context=self.wake)
        self.assertTrue(duplicate.ok)
        self.assertEqual(duplicate.item_id, pending["item_id"])
        self.assertEqual(len(self.runtime.background_tasks.calls), 1)
        self.assertEqual(self.f.requests.intents, [])

    def test_human_wins_during_wake_preparation_then_busy_to_idle_retries_once(self):
        entered, release = threading.Event(), threading.Event()
        original = self.f.engine._resolve_capability_selection
        def selection(**kwargs):
            if kwargs["intent_text"].startswith("Human work"):
                return original(**kwargs)
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test wake preparation timed out")
            return original(**kwargs)
        with patch.object(self.f.engine, "_resolve_capability_selection", side_effect=selection):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.tick)
                try:
                    self.assertTrue(entered.wait(5))
                    human = self.human()
                    self.assertTrue(human["ok"], human)
                finally:
                    release.set()
                self.assertEqual(future.result(timeout=5)["fired"], 0)
        current = self.runtime.store.get(human["job_id"], owner=self.owner)
        self.assertEqual(current.payload["task"], "Human work human-input")
        self.assertEqual(len(self.runtime.background_tasks.calls), 1, "wake must neither steer nor enqueue")
        self.assertEqual(self.tick(NOW + 301)["fired"], 0)
        self.finish(human["job_id"])
        self.assertEqual(self.tick(NOW + 602)["fired"], 1)
        self.assertEqual(self.tick(NOW + 603)["fired"], 0)
        self.assertEqual(len(self.runtime.background_tasks.calls), 2)

    def test_wake_admission_holds_original_lock_until_persisted_without_deadlock(self):
        entered, release, human_started = threading.Event(), threading.Event(), threading.Event()
        original = self.runtime.providers.validate
        def validate(*args):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test admission timed out")
            return original(*args)
        def human():
            human_started.set()
            return self.human()
        with patch.object(self.runtime.providers, "validate", side_effect=validate):
            with ThreadPoolExecutor(max_workers=2) as pool:
                wake = pool.submit(self.tick)
                try:
                    self.assertTrue(entered.wait(5))
                    reply = pool.submit(human)
                    self.assertTrue(human_started.wait(5))
                    self.assertFalse(reply.done())
                finally:
                    release.set()
                self.assertEqual(wake.result(timeout=5)["fired"], 1)
                human_result = reply.result(timeout=5)
        self.assertTrue(human_result["ok"], human_result)
        self.assertEqual(human_result["job_id"], self.job().job_id)
        self.assertEqual(human_result["status"], "steered")
        self.assertEqual(len(self.runtime.background_tasks.calls), 1)

    def test_legacy_pending_reopen_exact_job_query_preserves_queue_for_busy_states(self):
        self.assertEqual(self.tick()["fired"], 1)
        pending, queued = self.pending(), self.job()
        # Reopen both authorities, preserving old receipt strings and IDs.
        self.f.store = MemoryStore(Path(self.f._tmp.name))
        self.f.scheduler.store = self.f.store
        self.runtime.store = HostJobStore(Path(self.f._tmp.name) / "agent-jobs.db")
        before = self.runtime.store.get(queued.job_id, owner=self.owner)
        for status in ("queued", "running", "paused", "unknown", "future-status"):
            with self.subTest(status=status), patch.object(self.runtime.store, "get", return_value=replace(before, status=status)):
                self.assertTrue(self.f.scheduler._is_waiting(self.scope, pending, NOW + 901))
        with patch.object(self.runtime.store, "get", side_effect=RuntimeError("read failed")):
            self.assertTrue(self.f.scheduler._is_waiting(self.scope, pending, NOW + 901))
        self.assertEqual(self.runtime.store.get(queued.job_id, owner=self.owner), before)
        self.assertEqual(self.tick(NOW + 902)["fired"], 0)
        self.assertEqual(len(self.runtime.background_tasks.calls), 1)
        self.finish(queued.job_id)
        successor = self.human("successor")
        self.assertTrue(successor["ok"])
        self.assertFalse(self.f.scheduler._is_waiting(self.scope, pending, NOW + 903),
                         "a new busy head must not keep the old exact job in flight")

    def test_paused_human_and_unknown_state_never_admit_wake(self):
        human = self.human()
        self.assertTrue(self.runtime.control(human["job_id"], owner=self.owner, action="pause")["ok"])
        self.assertEqual(self.tick()["fired"], 0)
        latest = self.runtime.store.get(human["job_id"], owner=self.owner)
        with patch.object(self.runtime.store, "subagent_run_head", return_value=replace(latest, status="unknown")):
            self.assertEqual(self.tick(NOW + 301)["fired"], 0)
        self.assertEqual(len(self.runtime.background_tasks.calls), 1)

    def test_real_running_pause_stop_and_terminal_queries_are_read_only(self):
        self.assertEqual(self.tick()["fired"], 1)
        pending, job = self.pending(), self.job()
        claimed = self.runtime.store.claim(job.job_id, worker_id="running-test")
        self.assertTrue(claimed["ok"], claimed)
        running = self.job()
        self.assertEqual(running.status, "running")
        self.assertTrue(self.f.scheduler._is_waiting(self.scope, pending, NOW + 901))
        self.assertEqual(self.job(), running)
        self.assertEqual(self.tick(NOW + 902)["fired"], 0)
        self.assertTrue(self.runtime.store.control(job.job_id, owner=self.owner,
            action="pause", running_pause=True)["ok"])
        paused = self.job()
        self.assertEqual(paused.control_state, "paused")
        self.assertTrue(self.f.scheduler._is_waiting(self.scope, pending, NOW + 903))
        self.assertEqual(self.job(), paused)
        self.assertTrue(self.runtime.store.request_cancel(job.job_id, owner=self.owner)["ok"])
        self.assertTrue(self.f.scheduler._is_waiting(self.scope, pending, NOW + 904))
        for status in ("succeeded", "failed", "cancelled"):
            with self.subTest(status=status), patch.object(self.runtime.store, "get", return_value=replace(job, status=status)):
                self.assertFalse(self.messages.initiative_wake_is_waiting(pending["item_id"], wake_context=self.wake))
        with patch.object(self.runtime.store, "get", return_value=None):
            self.assertFalse(self.messages.initiative_wake_is_waiting(pending["item_id"], wake_context=self.wake))
        self.assertEqual(len(self.runtime.background_tasks.calls), 1)

    def test_deleted_agent_cannot_be_recreated_by_due_rule(self):
        deleted = self.runtime.delete(self.agent, owner=self.owner, character_pack_id="cecilia",
            channel="desktop_pet", actor_id="desktop:master", operator=True)
        self.assertTrue(deleted["ok"], deleted)
        self.assertEqual(self.tick()["fired"], 0)
        self.assertEqual(self.runtime.background_tasks.calls, [])

    def test_rule_update_and_switch_off_revoke_original_pending_guard(self):
        self.assertEqual(self.tick()["fired"], 1)
        job = self.job()
        payload = job.payload["input_record"]
        coordinates = {key: self.scope[key] for key in ("profile_user_id", "session_id", "character_pack_id")}
        self.assertTrue(self.f.engine.initiative_wake_is_current(payload=payload, now_ts=NOW + 1, **coordinates)["ok"])
        self.f.service.update_rule(**self.scope, rule_id=self.rule["rule_id"], reason="new rule", now_ts=NOW + 2)
        self.assertFalse(self.f.engine.initiative_wake_is_current(payload=payload, now_ts=NOW + 3, **coordinates)["ok"])
        self.f.service.set_enabled(**self.scope, enabled=False, now_ts=NOW + 4)
        self.assertEqual(self.tick(NOW + 902)["fired"], 0)
        self.assertFalse(self.f.engine.initiative_wake_is_current(payload=payload, now_ts=NOW + 5, **coordinates)["ok"])
        self.assertEqual(len(self.runtime.background_tasks.calls), 1)

    def test_missing_actor_and_missing_receipt_service_fail_closed(self):
        self.wake.pop("actor_stable_id")
        intent = SimpleNamespace()
        self.assertFalse(self.messages.submit_initiative_wake(intent, wake_context=self.wake).ok)
        self.assertEqual(self.runtime.background_tasks.calls, [])
        self.wake["actor_stable_id"] = "desktop:master"
        self.assertEqual(self.tick()["fired"], 1)
        pending = self.pending()
        self.f.engine.agent_messages = None
        self.assertTrue(self.f.scheduler._is_waiting(self.scope, pending, NOW + 901))


if __name__ == "__main__":
    unittest.main()
