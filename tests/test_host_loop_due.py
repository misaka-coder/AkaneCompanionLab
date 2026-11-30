"""Wall-clock due handles reuse one running loop and never consume a lane."""
import asyncio
import unittest

from companion_v01.jobs.due import HostLoopDuePort


class HostLoopDueTests(unittest.IsolatedAsyncioTestCase):
    async def test_replace_cancel_and_backward_clock_revalidate(self):
        now, events = [100.0], []
        port = HostLoopDuePort(clock=lambda: now[0])
        port.bind_loop(asyncio.get_running_loop())
        try:
            old = port.schedule_due(key="same", due_at=100, callback=lambda: events.append("old"))
            new = port.schedule_due(key="same", due_at=101, callback=lambda: events.append("new"))
            await asyncio.sleep(.01)
            self.assertTrue(old.cancelled)
            self.assertEqual(events, [])
            now[0] = 99
            port._fire(new)
            self.assertEqual(events, [])
            now[0] = 101
            port._fire(new)
            self.assertEqual(events, ["new"])
            port._fire(old)
            port._fire(new)
            self.assertEqual(events, ["new"])
        finally:
            port.close()

    async def test_prebind_registration_thread_cancel_and_shutdown(self):
        events = []
        port = HostLoopDuePort(clock=lambda: 100)
        handle = port.schedule_due(key="one", due_at=100, callback=lambda: events.append("one"))
        await asyncio.to_thread(port.cancel_due, handle)
        port.bind_loop(asyncio.get_running_loop())
        await asyncio.sleep(.01)
        self.assertFalse(events)
        port.schedule_due(key="two", due_at=100, callback=lambda: events.append("two"))
        port.close()
        await asyncio.sleep(.01)
        self.assertFalse(events)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            port.schedule_due(key="late", due_at=100, callback=lambda: None)
