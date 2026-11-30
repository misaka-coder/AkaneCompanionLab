"""Summary-only timeout defaults, bounds and real request propagation (no network)."""
from __future__ import annotations

import unittest
from dataclasses import replace
from unittest.mock import patch

import config
import memcore
from memcore import LLMRequest, TaskType

from companion_v01.memcore_integration.adapters import build_akane_llm_client
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.model_runtime.calls.memory_prefix import CapturedCompletionRequest
from tests import test_memcore_chat_prefix as fixtures


class MemcoreTimeoutBudgetTests(unittest.TestCase):
    def memory_config(self):
        manager = MemcoreManager.__new__(MemcoreManager)
        manager.visible_scope = "user"
        manager._retrieval_mode = "navigation"
        manager.enable_flavor = True
        return manager._build_memory_config(memcore)

    def test_default_is_180_seconds_without_environment_overrides(self):
        settings = config.Settings.model_construct()
        self.assertEqual(settings.MEMCORE_LLM_TIMEOUT_SECONDS, 180.0)
        with patch.dict(config.__dict__):
            config._apply_settings(settings)
            self.assertEqual(config.MEMCORE_LLM_TIMEOUT_SECONDS, 180.0)
            self.assertEqual(self.memory_config().llm_timeout_s, 180.0)

    def test_explicit_values_are_respected_and_bounded_in_both_host_layers(self):
        for supplied, expected in (
            (55.0, 55.0), (7.5, 7.5), (180.0, 180.0), (450.0, 450.0),
            (600.0, 600.0), (999.0, 600.0), (-2.0, 1.0), (0.0, 180.0),
        ):
            with self.subTest(supplied=supplied), patch.dict(config.__dict__):
                config._apply_settings(config.Settings.model_construct(MEMCORE_LLM_TIMEOUT_SECONDS=supplied))
                self.assertEqual(config.MEMCORE_LLM_TIMEOUT_SECONDS, expected)
                self.assertEqual(self.memory_config().llm_timeout_s, expected)
                # Direct consumers must apply the same boundary even without reload_settings.
                config.MEMCORE_LLM_TIMEOUT_SECONDS = supplied
                self.assertEqual(self.memory_config().llm_timeout_s, expected)

    def test_missing_host_value_falls_back_to_180(self):
        with patch.object(config, "MEMCORE_LLM_TIMEOUT_SECONDS", create=True):
            del config.MEMCORE_LLM_TIMEOUT_SECONDS
            self.assertEqual(self.memory_config().llm_timeout_s, 180.0)

    def test_explicit_environment_value_survives_settings_load(self):
        with patch.dict("os.environ", {"MEMCORE_LLM_TIMEOUT_SECONDS": "450"}):
            settings = config.Settings(_env_file=None)
        self.assertEqual(settings.MEMCORE_LLM_TIMEOUT_SECONDS, 450.0)

    def test_adapter_and_runtime_preserve_budget_on_independent_and_prefix_routes(self):
        for timeout in (55.0, 180.0, 450.0, 600.0):
            for route in ("independent", "chat_prefix"):
                with self.subTest(timeout=timeout, route=route):
                    llm = fixtures.runtime()
                    llm.settings = replace(llm.settings, llm_auto_compact_token_limit=300000)
                    llm.memcore_summary = None
                    captured = CapturedCompletionRequest.capture(
                        llm.chat,
                        {"messages": [{"role": "user", "content": "source"}], "timeout": 55.0},
                    )
                    result = build_akane_llm_client(llm).call(LLMRequest(
                        task_type=TaskType.SUMMARY,
                        system_prompt="Return a JSON summary",
                        user_prompt="source",
                        timeout_s=timeout,
                        max_retries=0,
                        fallback={},
                        chat_prefix=fixtures.prefix(captured, start=0, end=1) if route == "chat_prefix" else None,
                    ))
                    self.assertTrue(result.ok, result)
                    self.assertEqual(llm._create_completion.call_args.kwargs["payload"]["timeout"], timeout)
                    self.assertEqual(captured.payload["timeout"], 55.0)


class HistorySummaryTimeoutBudgetTests(unittest.TestCase):
    scope = fixtures.PrefixManagerTests.scope
    setUp = fixtures.PrefixManagerTests.setUp
    context = fixtures.PrefixManagerTests.context

    def test_kernel_history_summary_uses_host_budget_on_actual_prefix_wire(self):
        self.assertEqual(self.manager._memory_config.llm_timeout_s, config.MEMCORE_LLM_TIMEOUT_SECONDS)
        self.system.config.llm_timeout_s = 450.0
        source = fixtures.seed_closed_history(self)
        context, payloads = self.context(source)
        fixtures.measure_main(self, context, payloads, tokens=180_000)
        result = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertTrue(result["ok"], result)
        self.llm._create_completion.assert_called_once()
        self.assertEqual(result["stats"]["compaction_stage"], "history", result)
        self.assertEqual(self.llm._create_completion.call_args.kwargs["payload"]["timeout"], 450.0)


if __name__ == "__main__":
    unittest.main()
