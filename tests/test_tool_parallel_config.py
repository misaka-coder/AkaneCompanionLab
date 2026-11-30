import os
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pydantic import ValidationError

import config
from companion_v01.characters.profiles import load_persona_config
from companion_v01.prompts.builder import PromptBuilder
from companion_v01.configuration.catalog import build_settings_catalog
from companion_v01.tools.scheduling.batch import execute_tool_batch
from companion_v01.tools.scheduling.policy import tool_parallel_prompt
from companion_v01.tools.contracts import ToolExecutionResult, ToolMetadata
from tests.test_prompt_builder import _build_minimal_final


class ToolParallelConfigTests(unittest.TestCase):
    def test_environment_and_bounds_are_validated(self):
        self.assertEqual(config.Settings.model_fields["TOOL_MAX_PARALLEL"].default, 10)
        with patch.dict(os.environ, {"TOOL_MAX_PARALLEL": "7"}):
            self.assertEqual(config.Settings(_env_file=None).TOOL_MAX_PARALLEL, 7)
        for value in (0, -1, 65, "invalid"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                config.Settings(_env_file=None, TOOL_MAX_PARALLEL=value)

    def test_actual_concurrency_changes_without_rewriting_model_guidance(self):
        builder = PromptBuilder(load_persona_config())
        stable_prompt = _build_minimal_final(builder)["system_prompt"]
        for width in (1, 2, 10):
            barrier = threading.Barrier(width)
            lock = threading.Lock()
            active = peak = 0

            def execute(call):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                barrier.wait(timeout=5)
                with lock:
                    active -= 1
                return ToolExecutionResult(tool_type="read", followup_context=str(call["id"]))

            with self.subTest(width=width), patch.object(config, "TOOL_MAX_PARALLEL", width):
                calls = [{"type": "read", "id": index} for index in range(width * 2)]
                results = execute_tool_batch(
                    calls,
                    execute=execute,
                    handler_for=lambda call: SimpleNamespace(tool_spec=lambda: SimpleNamespace(idempotency="read_only")),
                )
                self.assertEqual(peak, width)
                self.assertEqual([r.followup_context for r in results], [str(index) for index in range(width * 2)])
                prompt = _build_minimal_final(builder)["system_prompt"]
                self.assertEqual(prompt.count(tool_parallel_prompt()), 1)
                self.assertEqual(prompt, stable_prompt)

    def test_catalog_surfaces_configuration_without_claiming_live_editability(self):
        entry = next(
            item
            for category in build_settings_catalog()["categories"]
            for item in category["settings"]
            if item["key"] == "TOOL_MAX_PARALLEL"
        )
        self.assertEqual(entry["default"], 10)
        self.assertEqual(entry["scope"], "restart")
        self.assertFalse(entry["editable"])
