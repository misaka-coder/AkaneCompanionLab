from __future__ import annotations

import unittest
import threading
from unittest.mock import patch

from memcore import LLMRequest, TaskType

from companion_v01.memcore_integration.adapters import build_akane_llm_client
from tests.test_model_failure_facts import status_error


class _JSONRuntime:
    def __init__(self, results: list[object]) -> None:
        self.results = list(results)
        self.calls = 0

    def call_aux_json(self, **_kwargs):
        self.calls += 1
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class _MemcoreJSONRuntime(_JSONRuntime):
    def __init__(self, results: list[object]) -> None:
        super().__init__(results)
        self.memcore_calls = 0
        self.aux_calls = 0
        self.last_kwargs = {}

    def call_memcore_json(self, **_kwargs):
        self.memcore_calls += 1
        self.last_kwargs = dict(_kwargs)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def call_aux_json(self, **_kwargs):
        self.aux_calls += 1
        raise AssertionError("MemCore must not use the stale AUX route when the dedicated route exists")


class MemcoreLLMAdapterTests(unittest.TestCase):
    def test_json_call_prefers_dedicated_memcore_route(self) -> None:
        runtime = _MemcoreJSONRuntime([{"summary": "usable"}])
        client = build_akane_llm_client(runtime)

        result = client.call(
            LLMRequest(
                task_type=TaskType.SUMMARY,
                system_prompt="system",
                user_prompt="user",
                fallback={"summary": ""},
            )
        )

        self.assertTrue(result.ok)
        self.assertEqual(runtime.memcore_calls, 1)
        self.assertEqual(runtime.aux_calls, 0)
        self.assertEqual(runtime.last_kwargs["request_timeout_s"], 30.0)

    def test_json_call_uses_memcore_request_timeout(self) -> None:
        runtime = _MemcoreJSONRuntime([{"summary": "usable"}])
        client = build_akane_llm_client(runtime)

        result = client.call(
            LLMRequest(
                task_type=TaskType.SUMMARY,
                system_prompt="system",
                user_prompt="user",
                timeout_s=7.5,
                fallback={"summary": ""},
            )
        )

        self.assertTrue(result.ok)
        self.assertEqual(runtime.last_kwargs["request_timeout_s"], 7.5)

    def test_shutdown_cancellation_prevents_provider_call(self) -> None:
        cancelled = threading.Event()
        cancelled.set()
        runtime = _MemcoreJSONRuntime([{"summary": "must not be used"}])
        client = build_akane_llm_client(runtime, cancellation_requested=cancelled.is_set)

        result = client.call(
            LLMRequest(
                task_type=TaskType.SUMMARY,
                system_prompt="system",
                user_prompt="user",
                max_retries=2,
                fallback={"summary": ""},
            )
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.error, "shutdown_requested")
        self.assertEqual(result.attempts, 0)
        self.assertEqual(runtime.memcore_calls, 0)

    @patch("companion_v01.memcore_integration.adapters.wait_for_retry")
    def test_json_call_retries_fallback_and_reports_actual_attempts(self, _sleep) -> None:
        fallback = {"summary": ""}
        runtime = _JSONRuntime([fallback, {"summary": "usable"}])
        client = build_akane_llm_client(runtime)

        result = client.call(
            LLMRequest(
                task_type=TaskType.SUMMARY,
                system_prompt="system",
                user_prompt="user",
                max_retries=2,
                fallback=fallback,
            )
        )

        self.assertTrue(result.ok)
        self.assertEqual(result.data, {"summary": "usable"})
        self.assertEqual(result.attempts, 2)
        self.assertEqual(runtime.calls, 2)
        _sleep.assert_not_called()

    @patch("companion_v01.memcore_integration.adapters.wait_for_retry")
    def test_json_call_exhausts_initial_attempt_plus_configured_retries(self, _sleep) -> None:
        fallback = {"summary": ""}
        runtime = _JSONRuntime([status_error(502, "temporary"), fallback, fallback])
        client = build_akane_llm_client(runtime)

        result = client.call(
            LLMRequest(
                task_type=TaskType.SUMMARY,
                system_prompt="system",
                user_prompt="user",
                max_retries=2,
                fallback=fallback,
            )
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.data, fallback)
        self.assertEqual(result.error, "fallback_returned")
        self.assertEqual(result.attempts, 3)
        self.assertEqual(runtime.calls, 3)
        self.assertEqual(_sleep.call_count, 1)


if __name__ == "__main__":
    unittest.main()
