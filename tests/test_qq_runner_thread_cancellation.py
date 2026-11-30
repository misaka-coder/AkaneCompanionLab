"""QQ cancellation retains the real processor's conversation ownership."""
from __future__ import annotations

import asyncio
import threading
import unittest
from contextlib import nullcontext
from types import SimpleNamespace

from companion_v01.agent.controls.cancellation import cancellation_requested, cancellation_scope
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.channels.qq.turns.runner import QQTurnRunner


class QQRunnerThreadCancellationTests(unittest.IsolatedAsyncioTestCase):
    def _runner(self, processor):
        self.coordinator = TurnCoordinator()
        self.engaged = []
        return QQTurnRunner(
            engine=SimpleNamespace(prefetch_remote_media_links_for_message=lambda **_kwargs: {}),
            config_module=object(), qq_gateway=object(), log_event=lambda *_args, **_kwargs: None,
            turn_coordinator=self.coordinator, tts_client=None, settings=object(),
            plugin_conversation_ref_issuer=None,
            plugin_inputs=SimpleNamespace(
                scope=lambda *_args: nullcontext(""), settle=lambda *_args: None,
            ),
            plugin_turn_router=None,
            attention=SimpleNamespace(mark_engaged=lambda _context, result: self.engaged.append(result)),
            session_queue=SimpleNamespace(queue=object()), stream_processor=processor,
        )

    def _context(self, user_id=1):
        return SimpleNamespace(
            profile_user_id="profile", session_id="session", user_id=user_id,
            group_id=0, is_group=False, character_pack_id="test",
            clean_message="hello", raw_message="hello",
        )

    async def _run(self, runner, user_id=1):
        return await runner.run(
            context=self._context(user_id), event={"message_id": str(user_id)},
            turn_payload={"message": "hello"},
        )

    async def _wait(self, event):
        async def poll():
            while not event.is_set():
                await asyncio.sleep(0.005)
        await asyncio.wait_for(poll(), timeout=3)

    async def test_ordinary_result_and_exception_keep_their_contracts(self):
        result = {"frame": {"speech": "hello"}, "reply_messages": ["hello"]}
        runner = self._runner(lambda **_kwargs: dict(result))
        completed = await self._run(runner)
        self.assertEqual(completed["frame"], result["frame"])
        self.assertEqual(self.engaged, [completed])
        self.assertFalse(self.coordinator.is_busy("profile", "session"))

        def fail(**_kwargs):
            raise ValueError("processor failed")
        runner = self._runner(fail)
        with self.assertRaisesRegex(ValueError, "processor failed"):
            await self._run(runner)
        self.assertFalse(self.coordinator.is_busy("profile", "session"))

    async def _cancel_while_blocked(self, *, processor_fails):
        started, release, stopped, successor_started = (threading.Event() for _ in range(4))
        active, peak = 0, 0
        lock = threading.Lock()

        def processor(**kwargs):
            nonlocal active, peak
            first = kwargs["context"].user_id == 1
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                if first:
                    self.assertFalse(cancellation_requested())
                    started.set()
                    # A deliberately uncooperative/slow provider does not exit
                    # just because the coroutine or logical scope was cancelled.
                    for _ in range(1000):
                        if cancellation_requested():
                            stopped.set()
                        if release.wait(0.005):
                            break
                    else:
                        raise AssertionError("test did not release processor")
                    if processor_fails:
                        raise ValueError("failure after cancellation")
                else:
                    self.assertFalse(cancellation_requested(), "old scope leaked to successor")
                    successor_started.set()
                return {"frame": {}, "reply_messages": []}
            finally:
                with lock:
                    active -= 1

        runner = self._runner(processor)
        old = asyncio.create_task(self._run(runner))
        successor = None
        try:
            await self._wait(started)
            old.cancel("original cancellation")
            await asyncio.sleep(0.01)
            self.assertTrue(self.coordinator.is_busy("profile", "session"))
            self.assertFalse(old.done())
            await self._wait(stopped)
            self.assertTrue(self.coordinator.is_busy("profile", "session"))
            self.assertFalse(old.done())
            # Different actor avoids steering; the actual runner must wait on
            # the same coordinator hold rather than entering another processor.
            successor = asyncio.create_task(self._run(runner, user_id=2))
            await asyncio.sleep(0.02)
            for _ in range(3):
                old.cancel("repeated cancellation")
                await asyncio.sleep(0.01)
                self.assertFalse(old.done())
                self.assertTrue(self.coordinator.is_busy("profile", "session"))
                self.assertFalse(successor_started.is_set())
            with lock:
                self.assertEqual(active, 1)
            release.set()
            with self.assertRaises(asyncio.CancelledError) as caught:
                await old
            self.assertEqual(str(caught.exception), "original cancellation")
            await successor
            self.assertTrue(successor_started.is_set())
            self.assertEqual(peak, 1)
            self.assertFalse(self.coordinator.is_busy("profile", "session"))
            self.assertEqual(len(self.engaged), 1, "cancelled turn must not settle as engaged")
        finally:
            release.set()
            await asyncio.gather(*(task for task in (old, successor) if task is not None), return_exceptions=True)

    async def test_repeated_cancellation_waits_for_processor_before_releasing_hold(self):
        await self._cancel_while_blocked(processor_fails=False)

    async def test_processor_failure_during_drain_preserves_original_cancellation(self):
        await self._cancel_while_blocked(processor_fails=True)

    async def test_inherited_cancellation_scope_still_reaches_processor(self):
        inherited = threading.Event()
        inherited.set()
        runner = self._runner(lambda **_kwargs: {"stopped": cancellation_requested()})
        with cancellation_scope(inherited.is_set):
            result = await self._run(runner)
        self.assertTrue(result["stopped"])
        self.assertFalse(cancellation_requested())

    async def test_slow_processor_is_not_given_an_artificial_timeout(self):
        started, release = threading.Event(), threading.Event()

        def processor(**_kwargs):
            started.set()
            if not release.wait(3):
                raise AssertionError("test did not release processor")
            return {"frame": {"status": "completed"}}

        runner = self._runner(processor)
        running = asyncio.create_task(self._run(runner))
        try:
            await self._wait(started)
            await asyncio.sleep(0.05)
            self.assertTrue(self.coordinator.is_busy("profile", "session"))
            self.assertFalse(running.done())
            release.set()
            self.assertEqual((await running)["frame"]["status"], "completed")
        finally:
            release.set()
            await asyncio.gather(running, return_exceptions=True)

    async def test_user_stop_remains_logical_without_cancelling_the_waiter(self):
        started, observed_stop = threading.Event(), threading.Event()

        def processor(**kwargs):
            token = kwargs["turn_payload"]["_turn_control_id"]
            started.set()
            for _ in range(1000):
                if self.coordinator.stop_requested(token):
                    observed_stop.set()
                    return {"frame": {"status": "stopped"}}
                observed_stop.wait(0.005)
            raise AssertionError("user stop was not observed")

        runner = self._runner(processor)
        running = asyncio.create_task(self._run(runner))
        try:
            await self._wait(started)
            stopped = self.coordinator.request_stop(
                profile_user_id="profile", session_id="session", actor_id="qq:1",
            )
            self.assertTrue(stopped["ok"])
            result = await asyncio.wait_for(running, timeout=3)
            self.assertEqual(result["frame"]["status"], "stopped")
            self.assertFalse(running.cancelled())
        finally:
            observed_stop.set()
            await asyncio.gather(running, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
