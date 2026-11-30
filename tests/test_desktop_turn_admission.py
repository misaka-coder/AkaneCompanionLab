"""Both desktop endpoints release admission when durable reservation fails."""

import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.host.security.admission import PublicThinkGuard
from companion_v01.routes.think import build_think_router
from tests.test_backend_route_modules import FakeRuntimeMetrics


class DesktopTurnAdmissionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = SessionInboxStore(root / "inbox.db")
        self.queue = DurableSessionWorkQueue(self.store)
        self.guard = PublicThinkGuard(
            enabled=True,
            max_concurrent_thinks=1,
            daily_think_limit=0,
            busy_message="busy",
            daily_limit_message="daily limit",
        )
        self.processed = []
        self.metrics = FakeRuntimeMetrics()

        def process(payload):
            self.processed.append(dict(payload))
            return {"speech": "received"}

        def stream(payload):
            yield {"type": "final", "payload": process(payload)}

        router = build_think_router(
            engine=SimpleNamespace(process_turn=process, process_turn_stream=stream),
            public_guard=self.guard,
            runtime_metrics=self.metrics,
            log_event=lambda *_args, **_kwargs: None,
            session_work_queue=self.queue,
        )
        self.endpoints = {route.path: route.endpoint for route in router.routes}

    @staticmethod
    def payload(source):
        return {
            "user_id": "desktop",
            "real_user_id": "owner",
            "source_message_id": source,
            "message": "hello",
        }

    async def request(self, route, source="message", *, body=None):
        if body is None:
            body = json.dumps(self.payload(source)).encode()

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        request = Request({"type": "http", "method": "POST", "path": route, "headers": []}, receive)
        return await self.endpoints[route](request)

    async def assert_next_request_runs(self, route):
        before = len(self.processed)
        response = await self.request(route, source=route)
        self.assertEqual(response.status_code, 200)
        if isinstance(response, StreamingResponse):
            events = [json.loads(chunk) async for chunk in response.body_iterator]
            self.assertEqual(events[-1]["type"], "stream_end")
            self.assertEqual(events[-1]["status"], "ok")
        else:
            self.assertEqual(json.loads(response.body)["speech"], "received")
        self.assertEqual(len(self.processed), before + 1)
        self.assertEqual(self.guard.snapshot()["active_thinks"], 0)

    async def test_reservation_exception_releases_guard_and_allows_next_message(self):
        for route in ("/think", "/think_once"):
            with self.subTest(route=route):
                with patch.object(self.store, "enqueue", side_effect=RuntimeError("fixture_db_error")):
                    with self.assertRaisesRegex(RuntimeError, "fixture_db_error"):
                        await self.request(route)
                self.assertEqual(self.guard.snapshot()["active_thinks"], 0)
                await self.assert_next_request_runs(route)

    async def test_cancelled_reservation_releases_guard_and_allows_next_message(self):
        for route in ("/think", "/think_once"):
            with self.subTest(route=route):
                entered = asyncio.Event()

                async def wait_for_storage(**_kwargs):
                    entered.set()
                    await asyncio.Future()

                with patch.object(self.queue, "enqueue", new=wait_for_storage):
                    request = asyncio.create_task(self.request(route))
                    try:
                        await asyncio.wait_for(entered.wait(), 1)
                        request.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await request
                    finally:
                        request.cancel()
                        await asyncio.gather(request, return_exceptions=True)
                self.assertEqual(self.guard.snapshot()["active_thinks"], 0)
                await self.assert_next_request_runs(route)

    async def test_bad_json_and_non_object_payload_do_not_acquire_or_start_work(self):
        for route in ("/think", "/think_once"):
            for body, error in ((b"{", "invalid_json"), (b"[]", "invalid_payload")):
                with self.subTest(route=route, error=error):
                    response = await self.request(route, body=body)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(json.loads(response.body)["error"], error)
        self.assertEqual(self.guard.snapshot()["used_today"], 0)
        self.assertFalse(self.processed)

    async def test_busy_guard_does_not_reserve_a_message(self):
        self.assertTrue(self.guard.try_acquire().acquired)
        try:
            with patch.object(self.queue, "enqueue", new=AsyncMock()) as enqueue:
                for route in ("/think", "/think_once"):
                    with self.subTest(route=route):
                        with self.assertRaises(HTTPException) as error:
                            await self.request(route)
                        self.assertEqual(error.exception.status_code, 429)
                enqueue.assert_not_awaited()
            self.assertEqual(self.guard.snapshot()["active_thinks"], 1)
        finally:
            self.guard.release()

    async def seed_claim(self, source):
        item = await self.queue.enqueue(
            session_key="owner\0desktop",
            profile_user_id="owner",
            session_id="desktop",
            kind="turn",
            payload={"turn_payload": self.payload(source)},
            source="desktop_pet",
            source_event_id=source,
            schedule=False,
        )
        return await self.queue.claim_for_active_turn("owner\0desktop", item["item_id"])

    async def test_queued_and_duplicate_requests_release_guard_without_running_model(self):
        await self.seed_claim("in-flight")
        deferred = await self.seed_claim("deferred")
        self.store.fail(
            deferred["item"].item_id,
            claim_token=deferred["claim_token"],
            error="fixture_deferred",
            retryable=True,
            retry_delay_seconds=3600,
        )
        with patch.object(self.queue, "schedule_session", new=AsyncMock()):
            for route in ("/think", "/think_once"):
                for source, status in (("in-flight", "duplicate"), ("deferred", "queued")):
                    with self.subTest(route=route, status=status):
                        response = await self.request(route, source=source)
                        self.assertEqual(response.status_code, 202)
                        self.assertEqual(json.loads(response.body)["status"], status)
                        self.assertEqual(self.guard.snapshot()["active_thinks"], 0)
        self.assertFalse(self.processed)

    async def test_failed_duplicate_releases_guard_without_replaying_work(self):
        claim = await self.seed_claim("failed")
        self.store.fail(
            claim["item"].item_id, claim_token=claim["claim_token"], error="fixture_failed", retryable=False
        )
        for route in ("/think", "/think_once"):
            with self.subTest(route=route):
                response = await self.request(route, source="failed")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(json.loads(response.body)["reason"], "source_event_previously_failed")
                self.assertEqual(self.guard.snapshot()["active_thinks"], 0)
        self.assertFalse(self.processed)


if __name__ == "__main__":
    unittest.main()
