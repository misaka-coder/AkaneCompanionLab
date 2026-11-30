"""Durable idle queue -> preparation -> real SDK request -> channel receipt.

Temporary stores and controlled HTTP responses only; no production services.
The queue handler uses the same model/delivery handoffs as QQ and desktop.
"""
import asyncio
from dataclasses import asdict
import unittest

from companion_v01.agent.completions.continuation import prepare_completion_turn
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.conversation.job_completions import completion_metadata, host_job_completion_request
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.jobs.completions.delivery import record_completion_delivery
from tests import test_request_observer_composition as observer_helpers


class IdleCompletionConsumptionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.harness = observer_helpers.RequestObserverCompositionTests()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)

    async def run_idle(self, *, omit=False, legacy=False, invalid_response=False, unmanaged=False,
                       delivery_failed=False):
        f, engine, managed_job, wires = self.harness.scenario(idle=True, fail_attempts=int(omit and not legacy),
            response_text="{}" if invalid_response else '{"speech":"fixture valid reply","tool_call":null}')
        job = managed_job
        if unmanaged:
            created = f.store.create(owner=f.owner, capability_source="tool", capability_id="fixture.external",
                payload={"followup": {"default": "required", "consumer": "model"}},
                idempotency_key="external", argument_fingerprint="external", character_pack_id="fixture",
                channel="qq_text", delivery_target="ref", turn_id="origin", completion_mode="agent", memory_mode="timeline")
            claim = f.store.claim(created["job_id"], worker_id="fixture")
            self.assertTrue(f.store.succeed(created["job_id"], claim_token=claim["claim_token"],
                result_summary="terminal-fixture-1-END")["ok"])
            job = f.store.get(created["job_id"], owner=f.owner)
        if legacy:
            engine.llm.supports_request_observer = False
        if omit:
            original = engine.llm._build_completion_kwargs
            def build(**kwargs):
                payload = original(**kwargs)
                if not legacy and not wires:
                    return payload
                kept = [i for i, message in enumerate(payload["messages"])
                        if "terminal-fixture-1-END" not in str(message)]
                old_indexes = payload.persistent_message_indexes
                payload["messages"] = [payload["messages"][i] for i in kept]
                payload.persistent_message_indexes = tuple(new for new, old in enumerate(kept) if old in old_indexes)
                return payload
            engine.llm._build_completion_kwargs = build

        inbox = SessionInboxStore(f.root / "idle-inbox.db")
        queue = DurableSessionWorkQueue(inbox)
        coordinator = TurnCoordinator()
        observed = []
        async def handler(key, items):
            async with coordinator.hold(f.owner.profile_user_id, f.owner.session_id, actor_id="fixture") as token:
                await queue.begin_processing(items)
                completion = prepare_completion_turn(engine, items)
                self.assertIn(job.job_id, completion.payload["_host_completion_job_ids"])
                self.assertIsNone(completion.prepared_frame)
                with completion.processing(coordinator, token):
                    _, outcome = await asyncio.to_thread(f.run_restored, payload=completion.payload)
                failed = bool(outcome.state.final_output.get("_transient_final_failure"))
                if not invalid_response:
                    self.assertEqual(outcome.state.final_output["speech"], "fixture valid reply")
                observed.append(f.store.get(job.job_id, owner=f.owner).model_consumed_by)
                record_completion_delivery(engine, items, ok=not failed and not delivery_failed,
                    model_status="failed" if failed else "completed",
                    delivery_status="failed" if failed or delivery_failed else "skipped")
        queue.register_handler("fixture", handler)
        request = host_job_completion_request(job)
        inserted = await queue.enqueue(session_key=f.owner.profile_user_id + "\0" + f.owner.session_id,
            profile_user_id=f.owner.profile_user_id, session_id=f.owner.session_id,
            source="fixture", kind="turn", source_event_id=request.idempotency_key,
            payload={"turn_payload": {"message": request.message, "memory_message": request.message,
                "client_mode": "qq_text", "plugin_external_event": {
                    "event_type": request.event_type, "source": request.source, "data": dict(request.data)}},
                "host_completion": completion_metadata(request, {"channel": "qq", "profile": f.owner.profile_user_id,
                    "session": f.owner.session_id, "character": "fixture"})})
        async with asyncio.timeout(12):
            while queue._workers:
                await asyncio.sleep(0.01)
        self.assertEqual(len(observed), 1, inbox.get(inserted["item_id"]))
        self.assertTrue(wires)
        if omit:
            self.assertNotIn("terminal-fixture-1-END", str(wires[-1]["messages"]))
            if not legacy:
                self.assertEqual(len(wires), 2)
                self.assertIn("terminal-fixture-1-END", str(wires[0]["messages"]))
        else:
            self.assertIn("terminal-fixture-1-END", str(wires[-1]["messages"]))
        saved = f.store.get(job.job_id, owner=f.owner)
        expected = f.turn_id if not invalid_response and (legacy or not omit) else ""
        self.assertEqual(observed, [expected])
        self.assertEqual(saved.model_consumed_by, expected, "channel settlement must not invent consumption")
        self.assertEqual(saved.delivery_receipt["model_status"], "failed" if invalid_response else "completed")
        self.assertEqual(saved.delivery_receipt["status"], "failed" if invalid_response or delivery_failed else "completed")
        self.assertEqual(prepare_completion_turn(engine, [inbox.get(inserted["item_id"])]).prepared_frame is None,
                         not bool(expected))
        return f, engine, job

    async def test_successful_wire_omitting_idle_job_cannot_be_consumed_by_channel(self):
        for unmanaged in (False, True):
            with self.subTest(unmanaged=unmanaged):
                await self.run_idle(omit=True, unmanaged=unmanaged)

    async def test_idle_wire_consumes_managed_and_unmanaged_jobs_with_actual_turn_id(self):
        for unmanaged in (False, True):
            with self.subTest(unmanaged=unmanaged):
                await self.run_idle(unmanaged=unmanaged)

    async def test_failed_model_reply_keeps_idle_job_for_reentry(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                await self.run_idle(invalid_response=True, legacy=legacy)

    async def test_legacy_idle_seed_keeps_explicit_queried_not_wire_contract(self):
        await self.run_idle(legacy=True, omit=True)

    async def test_delivery_failure_does_not_erase_actual_model_consumption(self):
        await self.run_idle(delivery_failed=True)

    async def test_idle_seed_rejects_wrong_scope_cancelled_and_nonrequired_jobs(self):
        f, _engine, _job, wires = self.harness.scenario(idle=True)
        jobs = []
        for reason in ("owner", "channel", "pack", "agent", "task_scope", "cancelled", "revoked", "running", "none"):
            owner = type(f.owner)("other-profile", "other-session") if reason == "owner" else f.owner
            pack = "other-pack" if reason == "pack" else "fixture"
            payload = {"followup": {"default": "required", "consumer": "model"}}
            if reason == "agent":
                payload["agent_session"] = asdict(AgentSessionScope("other-agent", "other", owner.profile_user_id,
                    owner.session_id, pack, conversation_ref="ref"))
            if reason == "task_scope":
                payload["task_scope"] = {"task_id": "private-task", "working_directory": str(f.root)}
            created = f.store.create(owner=owner, capability_source="tool", capability_id="fixture.guard",
                payload=payload, idempotency_key=reason, argument_fingerprint=reason, character_pack_id=pack,
                channel="desktop_pet" if reason == "channel" else "qq_text", delivery_target="ref",
                turn_id="origin", completion_mode="agent", memory_mode="timeline")
            self.assertTrue(created["ok"], created)
            claim = f.store.claim(created["job_id"], worker_id="fixture")
            if reason != "running":
                self.assertTrue(f.store.succeed(created["job_id"], claim_token=claim["claim_token"],
                    result_summary="forbidden-idle-" + reason,
                    result={"followup": {"mode": "none"}} if reason == "none" else {})["ok"])
            if reason == "cancelled":
                f.store.request_cancel(created["job_id"], owner=owner)
            if reason == "revoked":
                f.store.revoke_job_capability(created["job_id"], owner=owner)
            jobs.append(f.store.get(created["job_id"], owner=owner))
        _, outcome = await asyncio.to_thread(f.run_restored,
            payload={"_host_completion_job_ids": [job.job_id for job in jobs]})
        self.assertEqual(outcome.state.final_output["speech"], "fixture valid reply")
        self.assertEqual(len(wires), 1)
        self.assertNotIn("forbidden-idle-", str(wires[0]["messages"]))
        for job in jobs:
            self.assertEqual(f.store.get(job.job_id, owner=job.owner).model_consumed_by, "", job.idempotency_key)


if __name__ == "__main__":
    unittest.main()
