"""Progress text stays assistant speech even when frozen before its tool action."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from companion_v01.memcore_integration.runtime import MemcoreManager
from tests.support.memcore import _FakeEmbeddingProvider, _FakeLLM


class AssistantProgressProjectionTests(unittest.TestCase):
    def test_preface_frozen_alone_uses_original_text_across_provider_profiles(self):
        for profile in ("openai", "openai_responses", "anthropic"):
            with self.subTest(profile=profile), TemporaryDirectory() as directory, patch("config.DATA_DIR", Path(directory)):
                manager = MemcoreManager(backend="memcore", storage_path=Path(directory) / "memory.db",
                    visible_scope="conversation", enable_flavor=True, shadow_compare=False,
                    llm=_FakeLLM(), embedding_provider=_FakeEmbeddingProvider())
                scope = dict(profile_user_id="progress-owner", session_id="progress", character_pack_id="test")
                try:
                    opened = manager.begin_input_turn({"source_id": "user", "content": "Check the file", "timestamp": 100}, **scope)
                    text = "I will check the file."
                    recorded = manager.append_turn_intermediate({"source_id": "progress", "content": text, "timestamp": 101},
                        turn_id=opened["turn_id"], **scope)
                    self.assertTrue(recorded["ok"], recorded)
                    first = manager.build_context_projection(provider_profile=profile, **scope)
                    self.assertTrue(first["ok"], first)
                    item = first["payloads"][-1]
                    self.assertEqual(item["role"], "assistant")
                    content = item["content"]
                    actual = content if isinstance(content, str) else "".join(block["text"] for block in content if block["type"] == "text")
                    self.assertEqual(actual, text)
                    second = manager.build_context_projection(provider_profile=profile, **scope)
                    self.assertEqual(second["payloads"], first["payloads"])
                    surface = manager.build_context_surface(provider_profile=profile, current_source_id="user", **scope)
                    self.assertTrue(surface["ok"], surface)
                    self.assertNotIn("message.assistant.intermediate", str(surface))
                    secret = "fixture-credential-1234567890"
                    recorded = manager.append_turn_intermediate({"source_id": "progress-secret", "content": "Bearer " + secret, "timestamp": 102},
                        turn_id=opened["turn_id"], **scope)
                    self.assertTrue(recorded["ok"], recorded)
                    redacted = manager.build_context_projection(provider_profile=profile, **scope)
                    self.assertTrue(redacted["ok"], redacted)
                    self.assertNotIn(secret, str(redacted["payloads"]))
                    self.assertEqual(redacted["payloads"][:len(first["payloads"])], first["payloads"])
                finally:
                    manager.close()
