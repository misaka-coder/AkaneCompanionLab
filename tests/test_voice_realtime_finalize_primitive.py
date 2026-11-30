"""Both realtime entries share one finalize timeout-and-cancel primitive.

The single-turn and continuous-call websocket sessions each keep their own
timeout value and their own failure events; only the "wait, then cancel the
provider" primitive lives in protocol.py. These tests exercise it through each
entry point so a future edit cannot leave one entry with a stale copy.
"""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch


class _HangingCoordinator:
    def __init__(self) -> None:
        self.cancel_reasons: list[str] = []

    async def settle_finalize(self) -> SimpleNamespace:
        await asyncio.sleep(5)
        return SimpleNamespace(status="completed")

    async def cancel(self, *, reason: str) -> None:
        self.cancel_reasons.append(reason)


class _SettlingCoordinator:
    def __init__(self) -> None:
        self.cancel_reasons: list[str] = []

    async def settle_finalize(self) -> SimpleNamespace:
        return SimpleNamespace(status="completed")

    async def cancel(self, *, reason: str) -> None:
        self.cancel_reasons.append(reason)


def _entry(module_name: str, class_name: str, coordinator) -> object:
    module = __import__(module_name, fromlist=[class_name])
    entry = getattr(module, class_name).__new__(getattr(module, class_name))
    entry.coordinator = coordinator
    return entry


class RealtimeFinalizePrimitiveTests(unittest.IsolatedAsyncioTestCase):
    ENTRIES = (
        ("companion_v01.voice.realtime.turn_input", "RealtimeTurnInputMixin"),
        ("companion_v01.voice.realtime.call_input", "RealtimeCallInputMixin"),
    )

    async def test_both_entries_cancel_the_provider_on_timeout(self) -> None:
        for module_name, class_name in self.ENTRIES:
            with self.subTest(entry=class_name):
                coordinator = _HangingCoordinator()
                entry = _entry(module_name, class_name, coordinator)
                with patch(f"{module_name}.VOICE_REALTIME_FINALIZE_TIMEOUT_SECONDS", 0.02):
                    with self.assertRaises(TimeoutError):
                        await entry._settle_finalize_with_timeout()
                self.assertEqual(coordinator.cancel_reasons, ["voice_realtime_finalize_timeout"])

    async def test_both_entries_return_the_result_without_cancelling(self) -> None:
        for module_name, class_name in self.ENTRIES:
            with self.subTest(entry=class_name):
                coordinator = _SettlingCoordinator()
                entry = _entry(module_name, class_name, coordinator)
                result = await entry._settle_finalize_with_timeout()
                self.assertEqual(result.status, "completed")
                self.assertEqual(coordinator.cancel_reasons, [])

    async def test_cancel_failure_still_surfaces_the_timeout(self) -> None:
        class _BrokenCancel(_HangingCoordinator):
            async def cancel(self, *, reason: str) -> None:
                raise RuntimeError("provider already gone")

        for module_name, class_name in self.ENTRIES:
            with self.subTest(entry=class_name):
                entry = _entry(module_name, class_name, _BrokenCancel())
                with patch(f"{module_name}.VOICE_REALTIME_FINALIZE_TIMEOUT_SECONDS", 0.02):
                    with self.assertRaises(TimeoutError):
                        await entry._settle_finalize_with_timeout()


if __name__ == "__main__":
    unittest.main()
