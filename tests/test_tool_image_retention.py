"""Real MemCore regression: ordinary tool results must not erase live pixels."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from companion_v01.engine import AkaneMemoryEngine
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.tools.protocol.invocation import NATIVE_OPENAI, TOOL_SOURCE_FIELD
from tests.support.memcore import _FakeLLM, _FakeEmbeddingProvider


class ToolImageRetentionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.manager = MemcoreManager(
            backend="memcore", storage_path=Path(self.directory.name) / "memory.db",
            visible_scope="conversation", enable_flavor=True, shadow_compare=False,
            llm=_FakeLLM(), embedding_provider=_FakeEmbeddingProvider())
        self.addCleanup(self.manager.close)
        self.identity = dict(profile_user_id="owner", session_id="session", character_pack_id="char")
        self.opened = self.manager.begin_input_turn(
            {"source_id": "user-start", "content": "inspect images", "timestamp": 100}, **self.identity)
        self.engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        self.engine.memcore_manager = self.manager
        self.engine.llm = SimpleNamespace(supports_request_observer=True)
        self.history = []
        self.step = 0

    def append(self, name, marker=None):
        index = self.step
        self.step += 1
        images = ([dict(data_url=f"data:image/png;base64,{marker}",
                        attachment_handle=f"img_{index}", attachment_id=f"attachment-{index}")]
                  if marker else [])
        result = ToolExecutionResult(tool_type=name, followup_context="ok", model_image_inputs=images)
        batch = self.manager.record_tool_batch(exchanges=[dict(
            tool_name=name, tool_call_id=f"call-{index}", tool_input={}, result="ok", source=name,
            timestamp=101 + index, source_id_prefix=f"step-{index}", result_status="success")],
            turn_id=self.opened["turn_id"], **self.identity)
        sources = [source for entry in batch["exchanges"]
                   for source in (entry["tool_use_source_id"], entry["tool_result_source_id"])]
        media = self.engine._record_memcore_tool_media_input(
            model_image_inputs=images, related_source_ids=sources, now_ts=101 + index,
            memcore_turn_id=self.opened["turn_id"], **self.identity)
        projected = self.engine._append_tool_history_batch(
            tool_history_turns=self.history,
            items=[({"type": name, TOOL_SOURCE_FIELD: NATIVE_OPENAI}, result, "ok")],
            trace_source_ids=sources, media_source_ids=media, model_image_inputs=images,
            provider_profile="openai_chat", memcore_turn_id=self.opened["turn_id"],
            current_user_source_id=self.opened["source_id"], **self.identity)
        self.assertTrue(projected["ok"], projected)

    def test_pixels_survive_two_unrelated_tool_batches(self):
        self.append("load_images", "FIRST_PIXELS")
        self.append("project_inspect")
        self.append("run_command")
        self.assertEqual(json.dumps(self.history).count("FIRST_PIXELS"), 1)
        durable = self.manager.build_context_projection(provider_profile="openai_chat", **self.identity)
        self.assertNotIn("FIRST_PIXELS", json.dumps(durable))

    def test_new_image_batch_replaces_old_pixels_and_then_survives(self):
        self.append("load_images", "FIRST_PIXELS")
        self.append("load_images", "SECOND_PIXELS")
        self.append("project_inspect")
        serialized = json.dumps(self.history)
        self.assertNotIn("FIRST_PIXELS", serialized)
        self.assertEqual(serialized.count("SECOND_PIXELS"), 1)

    def test_no_matching_media_message_does_not_append_orphan_pixels(self):
        self.append("load_images", "FIRST_PIXELS")
        # A stale request-only message absent from the authoritative projection
        # must not be appended again when rebuilding the open turn.
        self.history[-1]["content"][0]["text"] = "unrelated stale body"
        self.append("project_inspect")
        self.assertNotIn("FIRST_PIXELS", json.dumps(self.history))

    def test_ambiguous_old_media_body_is_not_guessed(self):
        self.append("load_images", "FIRST_PIXELS")
        self.history.append(dict(self.history[-1]))
        self.append("project_inspect")
        self.assertNotIn("FIRST_PIXELS", json.dumps(self.history))

    def test_new_turn_does_not_recover_previous_turn_pixels(self):
        self.append("load_images", "FIRST_PIXELS")
        completed = self.manager.complete_input_turn(
            turn_id=self.opened["turn_id"], assistant_record={}, memory_metadata=None,
            append_final=False, **self.identity)
        self.assertTrue(completed["ok"], completed)
        self.opened = self.manager.begin_input_turn(
            {"source_id": "user-next", "content": "next task", "timestamp": 200}, **self.identity)
        self.history = []
        self.append("project_inspect")
        self.assertNotIn("FIRST_PIXELS", json.dumps(self.history))


if __name__ == "__main__":
    unittest.main()
