from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from companion_v01.agent.generation.request import GenerationRequestMixin
from companion_v01.model_runtime.requests.messages import MessagePayloadsMixin
from companion_v01.prompts.context.injection import INJECTIONS_BY_KEY
from companion_v01.prompts.context.memory_projection import MemoryProjectionView, _build_memcore_provider_history
from companion_v01.prompts.contracts import ContextRequest


class _FakeMessageRuntime(MessagePayloadsMixin):
    def _normalize_user_image_items(self, user_images):
        return [{"type": "image_url", "image_url": {"url": item["url"]}} for item in list(user_images or [])]

    def _normalize_system_extra_blocks(self, blocks):
        return [str(b).strip() for b in list(blocks or []) if str(b or "").strip()]

    def _is_anthropic_protocol(self, bundle):
        return False

    def _tool_card_handoff_turn(self, ephemeral_turns):
        return None

    def _normalize_post_user_turn_for_payload(self, turn, *, bundle):
        return dict(turn)

    def _layout_ephemeral_turns_for_payload(self, ephemeral_turns, *, bundle, post_user_count):
        return [], {}, []

    def _normalize_native_tools(self, native_tools):
        return list(native_tools or [])

    def _apply_native_tool_choice(self, kwargs, *, native_tools, native_tool_choice, bundle):
        return None

    def _apply_cache_controls(self, kwargs, *, bundle, prompt_cache_key, provider_session_id):
        return None

    def _validate_request_budget(self, kwargs, *, bundle, prompt_audit_sections):
        return None

    def _record_metric(self, *_args, **_kwargs):
        return None

    def _is_responses_protocol(self, bundle):
        return False

    def _configured_reasoning_effort(self, bundle):
        return ""

    def _apply_reasoning_controls(self, kwargs, *, bundle):
        return None

    def _normalize_temperature(self, temperature, *, bundle):
        return temperature

    def _deepseek_thinking_mode(self, bundle):
        return ""

    def _gemini_thinking_level(self, bundle):
        return ""

    def _anthropic_thinking_budget(self, bundle):
        return 0

    def _native_tool_profile(self, bundle):
        return SimpleNamespace(supports_native_tools=True)

    def _should_use_response_json_mode(self, bundle):
        return False

    def _build_reasoning_control_kwargs(self, *, bundle):
        return {}

    def _build_prompt_cache_kwargs(self, *, bundle, prompt_cache_key):
        return {}

    def _replay_closed_provider_history(self, *args, **kwargs):
        return None


class _FakeRequestHost(GenerationRequestMixin):
    def _request_projection_user_prompt(self, state, prompt, *, generation_context):
        return prompt
    def _chat_model_override_for_context(self, generation_context):
        return ""

    def _execution_target_for_context(self, generation_context):
        return None

    def _prompt_cache_key_for_context(self, generation_context):
        return "cache-k"

    def _provider_session_id_for_context(self, generation_context):
        return ""


class ForkAndReplaceHostIntegrationTests(unittest.TestCase):
    def test_memory_projection_accepts_summarized_open_turn_without_clearing_history(self) -> None:
        surface = {
            "ok": True,
            "status": "ok",
            "provider_profile": "openai_chat",
            "current_turn_id": "turn-open-long",
            "current_source_summarized": True,
            "history_messages": [
                {"role": "user", "content": "阶段摘要 #1：前序 700 条工具步骤已归档。"},
            ],
            "current_message": None,
            "active_turn_messages": [
                {"role": "assistant", "content": "", "tool_calls": [{"id": "c3", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c3", "content": "post-cut result"},
            ],
            "message_source_ids": [
                ["summary:s1"],
                ["t3:tool_use"],
                ["t3:tool_result"],
            ],
            "message_projection_metadata": [
                {"turn_id": "summary:s1", "source_ids": ["summary:s1"], "projection_index": 0, "projection_status": "complete", "projection_version": 1},
                {"turn_id": "turn-open-long", "source_ids": ["t3:tool_use"], "projection_index": 700, "projection_status": "complete", "projection_version": 1},
                {"turn_id": "turn-open-long", "source_ids": ["t3:tool_result"], "projection_index": 701, "projection_status": "complete", "projection_version": 1},
            ],
            "projection_hash": "hash-1",
            "projection_version": 1,
            "compaction_generation": 1,
            "projection_generation": 2,
            "diagnostics": [],
        }
        memcore = SimpleNamespace(build_context_surface=MagicMock(return_value=surface))
        engine = SimpleNamespace(
            memcore_manager=memcore,
            llm=SimpleNamespace(chat_provider_protocol=lambda **_: "openai_chat"),
        )
        result = _build_memcore_provider_history(
            engine,
            profile_user_id="u1",
            session_id="s1",
            character_pack_id="cecilia",
            current_source_id="open-u",
            chat_model_override="",
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "active")
        self.assertTrue(result["current_source_summarized"])
        self.assertFalse(result["current_source_visible"])
        self.assertEqual(result["current_turn_id"], "turn-open-long")
        self.assertEqual(len(result["history_turns"]), 1)
        self.assertIn("阶段摘要 #1", result["history_turns"][0]["content"])
        # current_turn_messages contains ONLY the 2 surviving post-cut active steps!
        self.assertEqual(len(result["current_turn_messages"]), 2)
        self.assertEqual(result["current_turn_messages"][0]["source_ids"], ["t3:tool_use"])
        self.assertEqual(result["current_turn_messages"][1]["source_ids"], ["t3:tool_result"])

    def test_memory_projection_still_rejects_missing_source_when_not_summarized(self) -> None:
        surface = {
            "ok": True,
            "status": "ok",
            "provider_profile": "openai_chat",
            "current_turn_id": "",
            "current_source_summarized": False,
            "history_messages": [{"role": "user", "content": "hello"}],
            "current_message": None,
            "active_turn_messages": [],
            "message_source_ids": [["other-u"]],
            "message_projection_metadata": [
                {"turn_id": "t0", "source_ids": ["other-u"], "projection_index": 0, "projection_status": "complete", "projection_version": 1},
            ],
        }
        memcore = SimpleNamespace(build_context_surface=MagicMock(return_value=surface))
        engine = SimpleNamespace(
            memcore_manager=memcore,
            llm=SimpleNamespace(chat_provider_protocol=lambda **_: "openai_chat"),
        )
        result = _build_memcore_provider_history(
            engine,
            profile_user_id="u1",
            session_id="s1",
            character_pack_id="cecilia",
            current_source_id="missing-u",
            chat_model_override="",
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "current_source_not_projected")

    def test_legacy_l1_replay_and_goal_injections_removed(self) -> None:
        self.assertNotIn("turn_requirements_replay", INJECTIONS_BY_KEY)
        self.assertNotIn("goal_snapshot", INJECTIONS_BY_KEY)

    def test_messages_builder_excludes_summarized_current_user_from_persistent_indexes_and_bounds_huge_text(self) -> None:
        rt = _FakeMessageRuntime()
        bundle = SimpleNamespace(model="test-model", protocol="openai_chat", client=SimpleNamespace(protocol="openai_chat"))
        huge_prompt = "超长粘贴日志内容" * 1000  # 8000 chars > 4000 cap
        payload = rt._build_completion_kwargs(
            bundle=bundle,
            system_prompt="sys",
            user_prompt=huge_prompt,
            temperature=0.5,
            user_images=[{"url": "data:image/png;base64,AAA"}],
            history_turns=[{"role": "user", "content": "阶段摘要 #1"}],
            post_user_turns=[
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"id": "c3", "type": "function", "function": {"name": "read", "arguments": "{}"}}],
                },
                {"role": "tool", "tool_call_id": "c3", "content": "ok"},
            ],
            validate_budget=False,
            observe_request=False,
            current_user_persistent=False,
        )
        # messages = [0:sys, 1:summary, 2:current_user_anchor, 3:post0, 4:post1]
        self.assertEqual(len(payload["messages"]), 5)
        # current_message_index (2) is NOT in persistent_message_indexes; only post_user_turns (3, 4) are!
        self.assertEqual(payload.persistent_message_indexes, (3, 4))
        anchor_content = payload["messages"][2]["content"]
        self.assertIsInstance(anchor_content, str)  # archived images dropped!
        self.assertLess(len(anchor_content), 4200)
        self.assertIn("已归档至上方阶段摘要", anchor_content)

        # Request builder sets current_user_persistent=False automatically from projection_read.
        host = _FakeRequestHost()
        gen_kwargs = host._build_generation_base_request_kwargs(
            generation_context={
                "system_prompt": "sys",
                "user_prompt": "u",
                "memcore_projection_read": {"current_source_summarized": True},
            },
            request_projection_state={},
            user_images=None,
            chat_model_override="",
            execution_target=None,
            prompt_cache_key="cache-k",
            retry_note="",
            request_observer=None,
        )
        self.assertIs(gen_kwargs.get("current_user_persistent"), False)


if __name__ == "__main__":
    unittest.main()
