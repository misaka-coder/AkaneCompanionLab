"""Retired terminal controls and durable compact readback at the host boundary."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from companion_v01.prompts.context.composition import (
    COMPACT_ARGUMENT_READBACK_STABLE_HINT,
    COMPACT_READBACK_STABLE_HINT,
    build_compact_readback_hint,
    with_compact_readback_hint,
)
from tests.memcore_historical_projection_fixture import seed_historical_settlement
from tests.test_memcore_retention_anchor_slice import _manager

ROOT = Path(__file__).resolve().parents[1]


class RetiredOperationProjectionConfigTests(unittest.TestCase):
    def test_legacy_env_values_do_not_activate_a_terminal_policy_or_break_startup(self) -> None:
        retired = {
            "MEMCORE_OPERATION_PROJECTION_POLICY": "compress_everything",
            "MEMCORE_OPERATION_SETTLEMENT_MIN_SAVED_RATIO": "invalid",
            "MEMCORE_OPERATION_ARGUMENT_MIN_UTF8_BYTES": "invalid",
            "MEMCORE_OPERATION_ARGUMENT_PREVIEW_CHARS": "invalid",
        }
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / "legacy.env"
            env_file.write_text("".join(f"{name}={value}\n" for name, value in retired.items()), encoding="utf-8")
            env = {name: value for name, value in os.environ.items() if name.upper() not in retired}
            env.update(AKANE_ENV_FILE=str(env_file), AKANE_DATA_ROOT=str(root / "data"),
                       AKANE_INSTANCE_ID="local-default")
            result = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-c",
                 "import config, json; "
                 f"print(json.dumps([name for name in {tuple(retired)!r} "
                 "if hasattr(config, name) or name in config.Settings.model_fields]))"],
                cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [])


class HistoricalProjectionReadbackTests(unittest.TestCase):
    scope = {"profile_user_id": "u1", "session_id": "s1", "character_pack_id": "char"}

    def test_historical_result_and_argument_cards_drive_readback_after_reopen(self) -> None:
        arguments = {"path": "fixture.txt", "content": ("Exact command argument words. " * 100).rstrip()}
        result_body = ("Exact result evidence. " * 100).rstrip()
        for argument_card in (False, True):
            with self.subTest(argument_card=argument_card), TemporaryDirectory() as tmp:
                manager = _manager(tmp)
                try:
                    opened = manager.begin_input_turn(
                        {"source_id": "old-user", "content": "Record facts.", "timestamp": 100}, **self.scope)
                    self.assertTrue(opened["ok"], opened)
                    turn_id = opened["turn_id"]
                    batch = manager.record_tool_batch(exchanges=[{
                        "tool_name": "write_file", "tool_call_id": "old-call", "tool_input": arguments,
                        "result": result_body, "result_status": "success", "timestamp": 101,
                    }], turn_id=turn_id, **self.scope)
                    self.assertTrue(batch["ok"], batch)
                    exchange, = batch["exchanges"]
                    result_sid = exchange["tool_result_source_id"]
                    action_sid = exchange["tool_use_source_id"]
                    active = manager.build_context_projection(provider_profile="openai_chat", **self.scope)
                    self.assertTrue(active["ok"], active)
                    completed = manager.complete_input_turn(
                        turn_id=turn_id, assistant_record={"source_id": "old-final", "content": "Recorded.", "timestamp": 102},
                        memory_metadata={}, provider_output_raw="Recorded.", provider_profile="openai_chat",
                        provider_projection={"role": "assistant", "content": "Recorded."}, **self.scope,
                    )
                    self.assertTrue(completed["ok"], completed)
                    before = manager.build_context_projection(provider_profile="openai_chat", **self.scope)
                    self.assertTrue(before["ok"], before)
                    self.assertIs(before["has_compact_history"], False)
                    self.assertIs(before["has_compact_arguments_history"], False)
                    original, = (row for row in before["payloads"] if row.get("tool_call_id") == "old-call")
                    self.assertEqual(original["content"], result_body)
                    self.assertEqual(before["messages"][:len(active["messages"])], active["messages"])
                    seed_historical_settlement(manager._get_system(**self.scope), turn_id=turn_id,
                        policy="compact_arguments_after_terminal" if argument_card else "compact_after_terminal")
                finally:
                    manager.close()

                reopened = _manager(tmp)
                try:
                    after = reopened.build_context_projection(provider_profile="openai_chat", **self.scope)
                    self.assertTrue(after["ok"], after)
                    self.assertIs(after["has_compact_history"], True)
                    self.assertIs(after["has_compact_arguments_history"], argument_card)
                    card, = (row["content"] for row in after["payloads"] if row.get("tool_call_id") == "old-call")
                    self.assertIn("[compact_reloadable]", card)
                    self.assertIn(f"source_id: {result_sid}", card)
                    self.assertNotIn(result_body, card)
                    action, = (row for row in after["payloads"] if row.get("tool_calls"))
                    wire_arguments = action["tool_calls"][0]["function"]["arguments"]
                    if argument_card:
                        self.assertIn(action_sid, wire_arguments)
                        self.assertNotIn(arguments["content"], wire_arguments)
                    else:
                        self.assertEqual(json.loads(wire_arguments), arguments)
                    for source_id, original_text in ((result_sid, result_body), (action_sid, arguments["content"])):
                        readback = reopened.open_memory(arguments={"memory_id": source_id, "view": "content"}, **self.scope)
                        self.assertTrue(readback["ok"], readback)
                        self.assertIn(original_text, readback["text"])
                    hint = build_compact_readback_hint(
                        has_compact_history=after["has_compact_history"],
                        has_compact_arguments_history=after["has_compact_arguments_history"],
                    )
                    self.assertEqual(hint, COMPACT_ARGUMENT_READBACK_STABLE_HINT if argument_card else COMPACT_READBACK_STABLE_HINT)
                    self.assertEqual(after["messages"], reopened.build_context_projection(provider_profile="openai_chat", **self.scope)["messages"])
                finally:
                    reopened.close()


class CompactReadbackHintTests(unittest.TestCase):
    def test_no_visible_cards_preserves_the_original_context(self) -> None:
        context = "stable base\n\n"
        self.assertEqual(build_compact_readback_hint(has_compact_history=False), "")
        self.assertEqual(with_compact_readback_hint(context, has_compact_history=False), context)

    def test_prompt_context_rebuild_does_not_append_either_hint_twice(self) -> None:
        for argument_card, hint in ((False, COMPACT_READBACK_STABLE_HINT), (True, COMPACT_ARGUMENT_READBACK_STABLE_HINT)):
            with self.subTest(argument_card=argument_card):
                options = dict(has_compact_history=True, has_compact_arguments_history=argument_card)
                self.assertIn("open_memory", hint)
                first = with_compact_readback_hint("stable base", **options)
                second = with_compact_readback_hint(first, **options)
                self.assertEqual(second, first)
                self.assertEqual(second.count(hint), 1)


if __name__ == "__main__":
    unittest.main()
