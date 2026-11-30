"""Direct desktop file receipts keep independent completion revocation scopes."""
import asyncio
from contextlib import closing
import contextvars
import sqlite3
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from akane_plugin import Result
from companion_v01.agent.controls.cancellation import cancellation_requested
from companion_v01.conversation.job_completions import host_job_completion_request as _host_job_completion_request
from companion_v01.channels.desktop.satellite.service import DesktopSatelliteService
from companion_v01.channels.desktop.satellite.models import _SatelliteConnection
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.routes.think import build_think_router
from companion_v01.conversation.inbox.service import SessionInboxStore
from tests.test_plugin_events import _RouteEngine


class DesktopCompletionFileScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_revoked_direct_file_does_not_suppress_other_file(self):
        await self.check_delivery()

    async def test_revoked_direct_file_does_not_suppress_completed_model_reply(self):
        await self.check_delivery(with_model=True)

    async def test_second_file_revocation_preserves_first_file_receipt(self):
        await self.check_delivery(revoke_number=2)

    async def check_delivery(self, *, with_model=False, revoke_number=1):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            engine = _RouteEngine()
            jobs = engine.job_store = HostJobStore(root / "jobs.db")
            owner = HostJobOwner("master", "desk")
            gate = asyncio.Event()
            async def deferred(coroutine):
                await gate.wait()
                await coroutine
            queue = DurableSessionWorkQueue(SessionInboxStore(root / "inbox.db"),
                schedule_task=lambda coroutine: asyncio.create_task(deferred(coroutine)))
            service = DesktopSatelliteService(instance_id="instance", token="test")
            connection = _SatelliteConnection("connection", "lease", "offer", asyncio.get_running_loop(),
                asyncio.Queue(), time.time() + 60, time.time(), "instance", frozenset())
            self.assertTrue(service._install_connection(connection))
            handlers, sent, job_ids = {}, [], {}
            async def send(payload):
                sent.append(payload["payload"])
                await service._handle_client_message(connection, {**payload,
                    "type": "agent_event_result", "status": "queued"})
            async def deliver(frame):
                delivery = asyncio.create_task(service.deliver_agent_frame(frame, bot_id="instance"))
                sender = None
                try:
                    queued = await asyncio.wait_for(connection.outbound.get(), 3)
                    connection.outbound.put_nowait(queued)
                    ids = [event.get("generated_file", {}).get("generated_id")
                           for event in frame.get("tool_events", [])]
                    if f"generated::{revoke_number}" in ids:
                        HostJobStore(root / "jobs.db").revoke_job_capability(job_ids[revoke_number], owner=owner)
                    sender = asyncio.create_task(service._send_loop(SimpleNamespace(send_json=send), connection),
                                                 context=contextvars.Context())
                    return await asyncio.wait_for(delivery, 3)
                finally:
                    if sender:
                        sender.cancel()
                        await asyncio.gather(sender, return_exceptions=True)
                    if not delivery.done():
                        delivery.cancel()
                    await asyncio.gather(delivery, return_exceptions=True)
            build_think_router(engine=engine, public_guard=SimpleNamespace(), runtime_metrics=SimpleNamespace(),
                log_event=lambda *args, **kwargs: None, session_work_queue=queue,
                plugin_agent_event_handler_registrar=handlers.__setitem__, desktop_agent_frame_delivery=deliver,
                desktop_agent_event_available=lambda: True)
            try:
                for number in range(1, 4 if with_model else 3):
                    followup = "required" if number == 3 else "none"
                    created = jobs.create(owner=owner, capability_source="tool", capability_id="fixture.register",
                        payload={"followup": {"default": "required", "consumer": "model"}},
                        idempotency_key=str(number), argument_fingerprint=str(number), channel="desktop_pet",
                        character_pack_id="reimu", delivery_target="desktop-ref", turn_id="origin", completion_mode="agent")
                    job_ids[number] = created["job_id"]
                    claim = jobs.claim(created["job_id"], worker_id="fixture")
                    artifact = {"generated_id": f"generated::{number}", "generated_handle": f"gen_{number:03d}",
                        "created_by_tool": "fixture.register", "send_to_user": True, "output_title": "check", "output_format": "txt"}
                    jobs.succeed(created["job_id"], claim_token=claim["claim_token"], result_summary="created",
                        result={"followup": {"mode": followup}, "capability_result": Result(
                            value=number, content={"managed_artifacts": [artifact]} if number < 3 else {},
                            followup=followup).as_dict()})
                    job = jobs.get(created["job_id"], owner=owner)
                    accepted = await handlers["desktop_pet"](_host_job_completion_request(job), {
                        "channel": "desktop_pet", "kind": "direct", "recipient": "desktop:desk",
                        "session": "desk", "profile": "master", "character": "reimu"})
                    self.assertTrue(accepted.ok)
                gate.set()
                async with asyncio.timeout(8):
                    while not all(jobs.get(job_id, owner=owner).delivery_receipt.get("status") in {"completed", "failed"}
                                  for job_id in job_ids.values()):
                        await asyncio.sleep(0.01)
                files = [event["generated_file"]["generated_id"] for frame in sent
                         for event in frame.get("tool_events", [])]
                self.assertEqual(files, [f"generated::{3 - revoke_number}"])
                self.assertEqual(len(engine.turns), int(with_model))
                if with_model:
                    self.assertEqual([frame["speech"] for frame in sent if frame.get("speech")], ["收到事件"])
                    receipt = jobs.get(job_ids[3], owner=owner).delivery_receipt
                    self.assertEqual(receipt["model_status"], "completed")
                    self.assertEqual(receipt["status"], "completed")
                    self.assertEqual(receipt["delivery_status"], "queued")
                    self.assertNotIn("files", receipt)
                cancelled = jobs.get(job_ids[revoke_number], owner=owner).delivery_receipt
                self.assertEqual(cancelled["status"], "failed")
                self.assertEqual(cancelled["model_status"], "not_requested")
                kept = jobs.get(job_ids[3 - revoke_number], owner=owner).delivery_receipt
                self.assertEqual(kept["status"], "completed")
                self.assertEqual(kept["delivery_status"], "queued")
                self.assertFalse(service._pending_agent_frames)
            finally:
                gate.set()
                await queue.close()


class DesktopDirectCompletionTimingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.jobs = HostJobStore(self.root / "jobs.db")
        self.owner = HostJobOwner("master", "desk")
        self.engine = _RouteEngine()
        self.engine.job_store = self.jobs
        self.queues, self.pending, self.frames = [], [], []
        self.send_result = lambda _frame: {"ok": True, "status": "queued"}

    async def asyncTearDown(self):
        for coroutine in self.pending:
            coroutine.close()
        for queue in self.queues:
            await queue.close()

    def build_queue(self):
        def defer(coroutine):
            self.pending.append(coroutine)
            return SimpleNamespace(done=lambda: False)

        queue = DurableSessionWorkQueue(SessionInboxStore(self.root / f"inbox{len(self.queues)}.db"),
                                        schedule_task=defer)
        self.queues.append(queue)
        handlers = {}

        async def deliver(frame):
            self.frames.append(frame)
            result = self.send_result(frame)
            return await result if hasattr(result, "__await__") else result

        build_think_router(engine=self.engine, public_guard=SimpleNamespace(), runtime_metrics=SimpleNamespace(),
            log_event=lambda *args, **kwargs: None, session_work_queue=queue,
            plugin_agent_event_handler_registrar=handlers.__setitem__, desktop_agent_frame_delivery=deliver,
            desktop_agent_event_available=lambda: True)
        return handlers["desktop_pet"]

    def create_job(self, number, *, followup="none", artifact_numbers=None, send_to_user=True):
        created = self.jobs.create(owner=self.owner, capability_source="tool", capability_id="fixture.register",
            payload={"followup": {"default": "required", "consumer": "model"}}, idempotency_key=str(number),
            argument_fingerprint=str(number), channel="desktop_pet", character_pack_id="reimu",
            delivery_target="desktop-ref", turn_id="origin", completion_mode="agent")
        claim = self.jobs.claim(created["job_id"], worker_id="fixture")
        artifacts = [{"generated_id": f"generated::{n}", "generated_handle": f"gen_{n:03d}",
                      "created_by_tool": "fixture.register", "send_to_user": send_to_user,
                      "output_title": "image", "output_format": "png"} for n in (artifact_numbers or [])]
        self.jobs.succeed(created["job_id"], claim_token=claim["claim_token"], result_summary="created",
            result={"followup": {"mode": followup}, "capability_result": Result(value=number,
                content={"managed_artifacts": artifacts}, followup=followup).as_dict()})
        return created["job_id"]

    async def admit(self, handler, *job_ids):
        for job_id in job_ids:
            result = await handler(_host_job_completion_request(self.jobs.get(job_id, owner=self.owner)), {
                "channel": "desktop_pet", "kind": "direct", "recipient": "desktop:desk",
                "session": "desk", "profile": "master", "character": "reimu"})
            self.assertTrue(result.ok)

    async def run_pending(self):
        while self.pending:
            await asyncio.wait_for(self.pending.pop(0), 8)

    def receipt(self, job_id):
        return self.jobs.get(job_id, owner=self.owner).delivery_receipt

    def file_ids(self):
        return [event["generated_file"]["generated_id"] for frame in self.frames
                for event in frame.get("tool_events", [])]

    async def check_slow_model(self, *, fail=False, stop=False):
        handler = self.build_queue()
        direct = self.create_job(1, artifact_numbers=[1])
        model = self.create_job(2, followup="required")
        entered, release = threading.Event(), threading.Event()

        def process(payload):
            self.engine.turns.append(payload)
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test model was not released")
            if fail:
                raise RuntimeError("fixture_provider_failed")
            if stop:
                self.jobs.revoke_job_capability(model, owner=self.owner)
            return {"status": "ok", "speech": "model completed", "tool_events": []}

        self.engine.process_turn = process
        await self.admit(handler, direct, model)
        worker = asyncio.create_task(self.run_pending())
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 5))
            self.assertFalse(worker.done())
            self.assertEqual(self.file_ids(), ["generated::1"])
            self.assertEqual(self.receipt(direct)["delivery_status"], "queued")
            self.assertEqual(self.receipt(direct)["model_status"], "not_requested")
            self.assertFalse(self.jobs.get(direct, owner=self.owner).model_consumed_by)
            self.assertEqual(self.receipt(model)["status"], "processing")
            self.assertNotIn(direct, str(self.engine.turns[0]))
            release.set()
            await worker
            self.assertEqual(self.receipt(direct)["status"], "completed")
            self.assertEqual(self.receipt(direct)["delivery_status"], "queued")
            self.assertEqual(self.receipt(model)["status"], "failed" if fail or stop else "completed")
            self.assertEqual(self.file_ids(), ["generated::1"])
            self.assertEqual(len(self.engine.turns), 1)
        finally:
            release.set()
            await asyncio.gather(worker, return_exceptions=True)

    async def test_direct_file_is_acknowledged_before_slow_required_model_returns(self):
        await self.check_slow_model()

    async def test_model_failure_cannot_overwrite_already_queued_direct_file(self):
        await self.check_slow_model(fail=True)

    async def test_model_revocation_cannot_overwrite_already_queued_direct_file(self):
        await self.check_slow_model(stop=True)

    async def test_partial_reentry_only_retries_explicit_failed_item(self):
        handler = self.build_queue()
        direct = self.create_job(1, artifact_numbers=[1, 2])
        self.send_result = lambda frame: {"ok": False, "status": "failed", "reason": "client_rejected"} if (
            frame["tool_events"][0]["generated_file"]["generated_id"] == "generated::2") else {"ok": True, "status": "queued"}
        await self.admit(handler, direct)
        await self.run_pending()
        first = self.receipt(direct)
        self.assertEqual(first["delivery_status"], "partial")
        self.assertEqual([row["status"] for row in first["files"]["results"]], ["queued", "failed"])
        self.assertFalse(self.jobs.get(direct, owner=self.owner).model_consumed_by)
        # A replayed completion envelope still reads the original Job receipt.
        self.send_result = lambda _frame: {"ok": True, "status": "queued"}
        await self.admit(self.build_queue(), direct)
        await self.run_pending()
        self.assertEqual(self.file_ids(), ["generated::1", "generated::2", "generated::2"])
        self.assertEqual(self.receipt(direct)["delivery_status"], "queued")
        self.assertEqual(self.engine.turns, [])

    async def test_unknown_item_and_successful_item_are_not_replayed(self):
        handler = self.build_queue()
        direct = self.create_job(1, artifact_numbers=[1, 2])
        self.send_result = lambda frame: {"ok": False, "status": "execution_unknown", "reason": "lost_ack"} if (
            frame["tool_events"][0]["generated_file"]["generated_id"] == "generated::2") else {"ok": True, "status": "queued"}
        await self.admit(handler, direct)
        await self.run_pending()
        await self.admit(self.build_queue(), direct)
        await self.run_pending()
        self.assertEqual(self.file_ids(), ["generated::1", "generated::2"])
        self.assertEqual(self.receipt(direct)["status"], "failed")
        self.assertEqual(self.receipt(direct)["files"]["results"][1]["status"], "execution_unknown")

    async def test_direct_revocation_does_not_cancel_unrelated_required_model(self):
        handler = self.build_queue()
        direct = self.create_job(1, artifact_numbers=[1])
        model = self.create_job(2, followup="required")

        def reject_revoked(frame):
            if frame.get("tool_events"):
                self.jobs.revoke_job_capability(direct, owner=self.owner)
                self.assertTrue(cancellation_requested())
                return {"ok": False, "status": "cancelled", "reason": "scope_revoked"}
            self.assertFalse(cancellation_requested())
            return {"ok": True, "status": "queued"}

        self.send_result = reject_revoked
        await self.admit(handler, direct, model)
        await self.run_pending()
        self.assertEqual(self.receipt(direct)["status"], "failed")
        self.assertEqual(self.receipt(model)["status"], "completed")
        self.assertEqual(len(self.engine.turns), 1)

    async def test_no_send_and_pre_revoked_jobs_record_no_requested_files(self):
        handler = self.build_queue()
        no_send = self.create_job(1, artifact_numbers=[1], send_to_user=False)
        revoked = self.create_job(2, artifact_numbers=[2])
        await self.admit(handler, no_send, revoked)
        self.jobs.revoke_job_capability(revoked, owner=self.owner)
        await self.run_pending()
        self.assertEqual(self.file_ids(), [])
        self.assertEqual(self.engine.turns, [])
        for job_id in (no_send, revoked):
            self.assertEqual(self.receipt(job_id)["delivery_status"], "not_requested")
            self.assertEqual(self.receipt(job_id)["files"]["results"], [])
            self.assertEqual(self.receipt(job_id)["files"]["count"], 0)

    async def test_transport_exception_keeps_unknown_and_is_not_replayed(self):
        handler = self.build_queue()
        direct = self.create_job(1, artifact_numbers=[1])

        def fail(_frame):
            raise RuntimeError("transport_lost")

        self.send_result = fail
        await self.admit(handler, direct)
        await self.run_pending()
        self.assertEqual(self.receipt(direct)["files"]["results"][0]["status"], "unknown")
        await self.admit(self.build_queue(), direct)
        await self.run_pending()
        self.assertEqual(self.file_ids(), ["generated::1"])

    async def test_shared_generated_id_still_checks_the_exact_source_job(self):
        handler = self.build_queue()
        revoked = self.create_job(1, artifact_numbers=[1])
        kept = self.create_job(2, artifact_numbers=[1])
        checks = []

        def deliver(frame):
            if not checks:
                self.jobs.revoke_job_capability(revoked, owner=self.owner)
            checks.append(cancellation_requested())
            return {"ok": not checks[-1], "status": "cancelled" if checks[-1] else "queued"}

        self.send_result = deliver
        await self.admit(handler, revoked, kept)
        await self.run_pending()
        self.assertEqual(checks, [True, False])
        self.assertEqual(self.receipt(revoked)["status"], "failed")
        self.assertEqual(self.receipt(kept)["delivery_status"], "queued")

    async def test_completed_direct_job_replayed_envelope_sends_nothing(self):
        handler = self.build_queue()
        direct = self.create_job(1, artifact_numbers=[1])
        await self.admit(handler, direct)
        await self.run_pending()
        await self.admit(self.build_queue(), direct)
        await self.run_pending()
        self.assertEqual(self.file_ids(), ["generated::1"])
        self.assertEqual(self.receipt(direct)["delivery_status"], "queued")

    async def test_interrupted_direct_delivery_retains_ack_and_unknown_before_reentry(self):
        handler = self.build_queue()
        direct = self.create_job(1, artifact_numbers=[1, 2, 3])

        def interrupt(frame):
            if frame["tool_events"][0]["generated_file"]["generated_id"] == "generated::2":
                raise asyncio.CancelledError()
            return {"ok": True, "status": "queued"}

        self.send_result = interrupt
        await self.admit(handler, direct)
        with self.assertRaises(asyncio.CancelledError):
            await self.run_pending()
        self.assertEqual([row["status"] for row in self.receipt(direct)["files"]["results"]],
                         ["queued", "unknown", "not_started"])
        self.send_result = lambda _frame: {"ok": True, "status": "queued"}
        await self.admit(self.build_queue(), direct)
        await self.run_pending()
        self.assertEqual(self.file_ids(), ["generated::1", "generated::2", "generated::3"])
        self.assertEqual(self.receipt(direct)["delivery_status"], "partial")

    async def test_workbench_stored_for_display_is_not_reported_as_sent_or_queued(self):
        handler = self.build_queue()
        direct = self.create_job(1, artifact_numbers=[1, 2])
        self.send_result = lambda _frame: {"ok": True, "status": "stored_for_display"}
        await self.admit(handler, direct)
        await self.run_pending()
        receipt = self.receipt(direct)
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["delivery_status"], "stored_for_display")
        self.assertEqual(receipt["files"]["status"], "stored_for_display")
        self.assertEqual({row["status"] for row in receipt["files"]["results"]}, {"stored_for_display"})

    async def test_revoked_reentry_preserves_interrupted_queued_and_unknown_file_evidence(self):
        handler = self.build_queue()
        direct = self.create_job(1, artifact_numbers=[1, 2])

        def interrupt(frame):
            if frame["tool_events"][0]["generated_file"]["generated_id"] == "generated::2":
                raise asyncio.CancelledError()
            return {"ok": True, "status": "queued"}

        self.send_result = interrupt
        await self.admit(handler, direct)
        with self.assertRaises(asyncio.CancelledError):
            await self.run_pending()
        before = self.receipt(direct)["files"]["results"]
        self.assertEqual([row["status"] for row in before], ["queued", "unknown"])
        self.jobs.revoke_job_capability(direct, owner=self.owner)
        await self.admit(self.build_queue(), direct)
        await self.run_pending()
        self.assertEqual(self.file_ids(), ["generated::1", "generated::2"])
        self.assertEqual(self.receipt(direct)["files"]["results"], before)
        self.assertEqual(self.receipt(direct)["delivery_status"], "partial")

    async def test_live_cancel_flag_before_second_ack_preserves_first_ack(self):
        handler = self.build_queue()
        direct = self.create_job(1, artifact_numbers=[1, 2])
        entered, release = asyncio.Event(), asyncio.Event()

        async def delivery(frame):
            if frame["tool_events"][0]["generated_file"]["generated_id"] == "generated::2":
                entered.set()
                await release.wait()
                self.assertTrue(cancellation_requested())
                return {"ok": False, "status": "cancelled", "reason": "job_cancel_requested"}
            return {"ok": True, "status": "queued"}

        self.send_result = delivery
        await self.admit(handler, direct)
        worker = asyncio.create_task(self.run_pending())
        try:
            await asyncio.wait_for(entered.wait(), 5)
            # request_cancel is idempotent on terminal jobs. Inject a persisted
            # historical cancellation flag to test the full live-read boundary.
            with closing(sqlite3.connect(self.root / "jobs.db")) as connection:
                connection.execute("UPDATE host_jobs SET cancel_requested = 1 WHERE job_id = ?", (direct,))
                connection.commit()
            self.assertFalse(self.jobs.get(direct, owner=self.owner).scope_revoked_reason)
            release.set()
            await worker
            self.assertEqual([row["status"] for row in self.receipt(direct)["files"]["results"]],
                             ["queued", "cancelled"])
            self.assertEqual(self.receipt(direct)["delivery_status"], "partial")
        finally:
            release.set()
            await asyncio.gather(worker, return_exceptions=True)
