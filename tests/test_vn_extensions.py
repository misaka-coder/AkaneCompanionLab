from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, patch

import config

from companion_v01.embeddings.base import BaseEmbeddingProvider
from companion_v01.embeddings.cache import CachedEmbeddingProvider
from companion_v01.embeddings.providers.hashed import HashedEmbeddingProvider
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.tools.exposure.registry import CapabilityRegistry
from companion_v01.tools.exposure.models import CapabilitySnapshot
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.channels.modes import ModeProfileRegistry
from companion_v01.characters.profiles import PERSONA
from companion_v01.prompts.builder import PromptBuilder, TOOL_CONTEXT_STABLE_RULES
from companion_v01.engine_services.tool_prompt_context import MEDIA_PRESET_ROUTING
from companion_v01.store import MemoryStore
from companion_v01.text_utils import render_chat_line, render_chat_timeline, resolve_speaker_name
from companion_v01.tools.contracts import ToolExecutionContext, ToolExecutionResult
from companion_v01.materials.workspace.service import WorkspaceFileService


class TextUtilsSpeakerTests(unittest.TestCase):
    def test_resolve_speaker_name_supports_npc_roles(self) -> None:
        self.assertEqual(resolve_speaker_name("assistant"), "Akane")
        self.assertEqual(resolve_speaker_name("npc:摊主"), "摊主")
        self.assertEqual(resolve_speaker_name("npc"), "NPC")
        self.assertEqual(resolve_speaker_name("user"), "User")

    def test_render_chat_timeline_keeps_npc_name_visible(self) -> None:
        timeline = render_chat_timeline(
            [
                {"role": "user", "content": "这个多少钱", "timestamp": 1712400000},
                {"role": "npc:摊主", "content": "三十文。", "timestamp": 1712400001},
                {"role": "assistant", "content": "要不要我帮你还价？", "timestamp": 1712400002},
            ]
        )

        self.assertIn("User: 这个多少钱", timeline)
        self.assertIn("摊主: 三十文。", timeline)
        self.assertIn("Akane: 要不要我帮你还价？", timeline)
        self.assertIn("日期", timeline)

    def test_render_chat_line_keeps_npc_name_visible(self) -> None:
        line = render_chat_line(role="npc:老板", content="刚出炉的包子。")
        self.assertEqual(line, "老板: 刚出炉的包子。")


class EngineExtensionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        self.engine.resource_manifest = None
        hybrid = patch.object(config, "MEMCORE_RETRIEVAL_MODE", "hybrid")
        hybrid.start()
        self.addCleanup(hybrid.stop)

    def _prompt(self, **kwargs) -> str:
        """Round prompt text plus the tool exposure that produced it."""

        resolve = self.engine._resolve_tool_handlers
        self.exposed_tool_names = set()

        def capture(**coordinates):
            handlers = resolve(**coordinates)
            self.exposed_tool_names = set(handlers)
            return handlers

        with patch.object(self.engine, "_resolve_tool_handlers", side_effect=capture):
            return self.engine._build_tool_prompt_context(**kwargs)

    def test_build_retrieval_debug_payload_includes_selected_memory_snippets(self) -> None:
        payload = self.engine._build_retrieval_debug_payload(
            router_output={"need_retrieval": True},
            router_timing={"mode": "ndjson"},
            retrieval_result={
                "filtered_candidate_count": 2,
                "time_filter": {"matched": False},
                "fused_hits": [{"source_id": "a"}, {"source_id": "b"}],
                "memory_snippets": ["snippet A", "snippet B"],
            },
            verifier_output={
                "match_result": "match",
                "need_retry": False,
                "selected_indexes": [2, 1, 2],
            },
            verifier_timing={"mode": "ndjson"},
            confirmed_snippets=["snippet B", "snippet A"],
        )

        self.assertEqual(
            payload["retrieval_result"]["selected_memory_snippets"],
            [
                {"index": 2, "snippet": "snippet B"},
                {"index": 1, "snippet": "snippet A"},
            ],
        )

    def test_build_embedding_provider_falls_back_to_hashed_when_huggingface_unavailable(self) -> None:
        with (
            patch.object(config, "EMBEDDING_PROVIDER", "huggingface"),
            patch.object(config, "EMBEDDING_CACHE_SIZE", 0),
            patch("companion_v01.embeddings.assembly.HuggingFaceEmbeddingProvider", side_effect=RuntimeError("missing deps")),
        ):
            provider = self.engine._build_embedding_provider()

        self.assertIsInstance(provider, HashedEmbeddingProvider)

    def test_build_embedding_provider_wraps_huggingface_provider_with_cache(self) -> None:
        class StubHFProvider(BaseEmbeddingProvider):
            provider_name = "stub_hf"
            version = "v-test"

            def __init__(self) -> None:
                super().__init__(dimension=4)

            def embed_text(self, text: str) -> list[float]:
                return [1.0, 0.0, 0.0, 0.0]

        stub_provider = StubHFProvider()
        with (
            patch.object(config, "EMBEDDING_PROVIDER", "auto"),
            patch.object(config, "EMBEDDING_CACHE_SIZE", 32),
            patch.object(config, "EMBEDDING_MODEL_NAME", "BAAI/bge-m3"),
            patch.object(config, "EMBEDDING_DEVICE", ""),
            patch.object(config, "EMBEDDING_LOCAL_FILES_ONLY", True),
            patch.object(config, "EMBEDDING_CACHE_FOLDER", "models/cache"),
            patch("companion_v01.embeddings.assembly.HuggingFaceEmbeddingProvider", return_value=stub_provider) as provider_cls,
        ):
            provider = self.engine._build_embedding_provider()

        self.assertIsInstance(provider, CachedEmbeddingProvider)
        self.assertIs(provider.inner, stub_provider)
        provider_cls.assert_called_once_with(
            model_name="BAAI/bge-m3",
            device=None,
            local_files_only=True,
            cache_folder="models/cache",
            precision=config.EMBEDDING_PRECISION,
            batch_size=config.EMBEDDING_BATCH_SIZE,
            idle_seconds=config.EMBEDDING_IDLE_CACHE_SECONDS,
        )

    def test_build_embedding_provider_uses_jina_without_hashed_fallback(self) -> None:
        class StubJinaProvider(BaseEmbeddingProvider):
            provider_name = "jina"
            version = "v-test"

            def __init__(self, **kwargs) -> None:
                super().__init__(dimension=int(kwargs["dimension"]))
                self.kwargs = dict(kwargs)

            def embed_text(self, text: str) -> list[float]:
                return [1.0] * self.dimension

            def verify_retrieval_space(self):
                return {
                    "ok": True,
                    "status": "ready",
                    "provider": "jina",
                    "model": self.kwargs["model_name"],
                    "dimension": self.dimension,
                    "reason": "",
                }

        with (
            patch.object(config, "EMBEDDING_PROVIDER", "jina"),
            patch.object(config, "EMBEDDING_CACHE_SIZE", 0),
            patch.object(config, "EMBEDDING_MODEL_NAME", "jina-embeddings-v3"),
            patch.object(config, "EMBEDDING_API_KEY", "private-key"),
            patch.object(config, "EMBEDDING_BASE_URL", "https://api.jina.ai/v1"),
            patch.object(config, "EMBEDDING_DIMENSION", 1024),
            patch.object(config, "EMBEDDING_TIMEOUT_SECONDS", 20.0),
            patch("companion_v01.embeddings.assembly.JinaEmbeddingProvider", StubJinaProvider),
        ):
            provider = self.engine._build_embedding_provider()

        self.assertIsInstance(provider, StubJinaProvider)
        self.assertEqual(provider.kwargs["api_key"], "private-key")
        self.assertEqual(self.engine._embedding_startup_status["status"], "ready")

    def test_build_embedding_provider_missing_jina_key_raises(self) -> None:
        with (
            patch.object(config, "EMBEDDING_PROVIDER", "jina"),
            patch.object(config, "EMBEDDING_CACHE_SIZE", 0),
            patch.object(config, "EMBEDDING_API_KEY", ""),
        ):
            with self.assertRaisesRegex(ValueError, "^jina_api_key_required$"):
                self.engine._build_embedding_provider()


    def test_normalize_choices_keeps_short_distinct_items(self) -> None:
        choices = self.engine._normalize_choices(
            [
                {"id": "ask_price", "text": "问问价格"},
                {"text": "问问价格"},
                "先继续往前逛",
                {"label": "故意逗她一下"},
                {"text": "这个会被截断" * 20},
            ]
        )

        self.assertEqual(len(choices), 4)
        self.assertEqual(choices[0], {"id": "ask_price", "text": "问问价格"})
        self.assertEqual(choices[1]["id"], "choice_3")
        self.assertEqual(choices[1]["text"], "先继续往前逛")
        self.assertEqual(choices[2]["text"], "故意逗她一下")
        self.assertLessEqual(len(choices[3]["text"]), 40)

    def test_normalize_final_output_keeps_code_snippet_without_markdown_fence(self) -> None:
        normalized = self.engine._normalize_model_output(
            result={
                "emotion": "normal",
                "speech": "我把示例写给你看。",
                "code_snippet": '```java\nSystem.out.println("hi");\n```',
                "memory_tags": "",
                "status": "final",
                "score": 0.0,
                "tool_call": None,
                "choices": [],
                "character": {"outfit": "default"},
                "scene": {"major": "home", "minor": "room", "background": "night", "bgm": ""},
            },
            visual_defaults={
                "major": "home",
                "minor": "room",
                "background": "night",
                "bgm": "",
                "outfit": "default",
                "emotion": "normal",
            },
            allow_tool_call=True,
            debug_enabled=False,
        )

        self.assertEqual(normalized["code_snippet"], 'System.out.println("hi");')

    def test_normalize_final_output_groups_memory_metadata(self) -> None:
        normalized = self.engine._normalize_model_output(
            result={
                "emotion": "normal",
                "speech": "可乐这件事我记住啦。",
                "speech_segments": [],
                "tool_call": None,
                "code_snippet": "",
                "memory_tags": "旧词,可乐",
                "memory_metadata": {
                    "turn_intent": "memory_query",
                    "memory_facets": ["preference", "decision", "unknown", "preference"],
                    "about_roles": ["user", "assistant", "unknown"],
                    "entity_anchors": ["可乐", "无糖可乐", "可乐"],
                    "topic_terms": ["饮料", "口味", "饮料"],
                    "retrieval_priority": "high",
                    "mood_tags": ["happy", "warm", "unknown", "playful"],
                },
                "status": "final",
                "score": 0.0,
                "choices": [],
                "character": {"outfit": "default"},
                "scene": {"major": "home", "minor": "room", "background": "night", "bgm": ""},
            },
            visual_defaults={
                "major": "home",
                "minor": "room",
                "background": "night",
                "bgm": "",
                "outfit": "default",
                "emotion": "normal",
            },
            allow_tool_call=True,
            debug_enabled=False,
        )

        self.assertEqual(normalized["memory_metadata"]["turn_intent"], "memory_query")
        self.assertEqual(normalized["memory_metadata"]["memory_facets"], ["preference", "decision"])
        self.assertEqual(normalized["memory_metadata"]["about_roles"], ["user", "assistant"])
        self.assertEqual(normalized["memory_metadata"]["entity_anchors"], ["可乐", "无糖可乐"])
        self.assertEqual(normalized["memory_metadata"]["topic_terms"], ["饮料", "口味"])
        self.assertEqual(normalized["memory_metadata"]["retrieval_priority"], "high")
        self.assertEqual(normalized["memory_metadata"]["mood_tags"], ["happy", "warm", "playful"])
        self.assertNotIn("memory_tags", normalized)

    def test_normalize_final_output_does_not_keep_legacy_memory_tags(self) -> None:
        normalized = self.engine._normalize_model_output(
            result={
                "emotion": "normal",
                "speech": "嗯嗯。",
                "speech_segments": [],
                "tool_call": None,
                "code_snippet": "",
                "memory_tags": "可乐,饮料,喜欢",
                "status": "final",
                "score": 0.0,
                "choices": [],
                "character": {"outfit": "default"},
                "scene": {"major": "home", "minor": "room", "background": "night", "bgm": ""},
            },
            visual_defaults={
                "major": "home",
                "minor": "room",
                "background": "night",
                "bgm": "",
                "outfit": "default",
                "emotion": "normal",
            },
            allow_tool_call=True,
            debug_enabled=False,
        )

        self.assertEqual(
            normalized["memory_metadata"],
            {
                "turn_intent": "",
                "memory_facets": [],
                "about_roles": [],
                "entity_anchors": [],
                "topic_terms": [],
                "retrieval_priority": "normal",
                "mood_tags": [],
            },
        )
        self.assertNotIn("memory_tags", normalized)

    def test_normalize_final_output_wraps_plain_speech_as_single_segment(self) -> None:
        normalized = self.engine._normalize_model_output(
            result={
                "emotion": "normal",
                "speech": "好的主人。",
                "speech_segments": [],
                "code_snippet": "",
                "memory_tags": "",
                "status": "final",
                "score": 0.0,
                "tool_call": None,
                "choices": [],
                "character": {"outfit": "default"},
                "scene": {"major": "home", "minor": "room", "background": "night", "bgm": ""},
            },
            visual_defaults={
                "major": "home",
                "minor": "room",
                "background": "night",
                "bgm": "",
                "outfit": "default",
                "emotion": "normal",
            },
            allow_tool_call=True,
            debug_enabled=False,
        )

        self.assertEqual(normalized["speech"], "好的主人。")
        self.assertEqual(normalized["speech_segments"], ["好的主人。"])

    def test_normalize_final_output_ignores_model_speech_segments_as_second_authority(self) -> None:
        normalized = self.engine._normalize_model_output(
            result={
                "emotion": "normal",
                "speech": "真正的完整正文。然后继续！",
                "speech_segments": ["这不是正文。", "不能覆盖 speech。"],
                "code_snippet": "",
                "memory_tags": "",
                "status": "final",
                "score": 0.0,
                "tool_call": None,
                "choices": [],
                "character": {"outfit": "default"},
                "scene": {"major": "home", "minor": "room", "background": "night", "bgm": ""},
            },
            visual_defaults={
                "major": "home",
                "minor": "room",
                "background": "night",
                "bgm": "",
                "outfit": "default",
                "emotion": "normal",
            },
            allow_tool_call=True,
            debug_enabled=False,
        )

        self.assertEqual(normalized["speech"], "真正的完整正文。然后继续！")
        self.assertEqual(normalized["speech_segments"], ["真正的完整正文。", "然后继续！"])

    def test_normalize_final_output_infers_segments_from_multiline_speech(self) -> None:
        normalized = self.engine._normalize_model_output(
            result={
                "emotion": "normal",
                "speech": "哼，知道了知道了。\n不就是这样分开说话嘛。\n看好了！",
                "code_snippet": "",
                "memory_tags": "",
                "status": "final",
                "score": 0.0,
                "tool_call": None,
                "choices": [],
                "character": {"outfit": "default"},
                "scene": {"major": "home", "minor": "room", "background": "night", "bgm": ""},
            },
            visual_defaults={
                "major": "home",
                "minor": "room",
                "background": "night",
                "bgm": "",
                "outfit": "default",
                "emotion": "normal",
            },
            allow_tool_call=True,
            debug_enabled=False,
        )

        self.assertEqual(normalized["speech"], "哼，知道了知道了。\n不就是这样分开说话嘛。\n看好了！")
        self.assertEqual(normalized["speech_segments"], ["哼，知道了知道了。", "不就是这样分开说话嘛。", "看好了！"])

    def test_build_assistant_dialogue_turn_keeps_preface(self) -> None:
        turn = self.engine._build_assistant_dialogue_turn("我帮你问问摊主。")
        self.assertEqual(
            turn,
            {
                "speaker": PERSONA.assistant_name,
                "speech": "我帮你问问摊主。",
            },
        )

    def test_build_dialogue_turns_preserves_preface_npc_and_followup_order(self) -> None:
        turns = self.engine._build_dialogue_turns(
            preface_turn={"speaker": PERSONA.assistant_name, "speech": "我来替你问一下。"},
            npc_turns=[{"speaker": "摊主", "speech": "二十文一串。"}],
            final_speech="听起来还挺公道的。",
        )

        self.assertEqual(
            turns,
            [
                {"speaker": PERSONA.assistant_name, "speech": "我来替你问一下。"},
                {"speaker": "摊主", "speech": "二十文一串。"},
                {"speaker": PERSONA.assistant_name, "speech": "听起来还挺公道的。"},
            ],
        )

    def test_build_dialogue_turns_expands_final_speech_segments(self) -> None:
        turns = self.engine._build_dialogue_turns(
            preface_turn=None,
            npc_turns=[],
            final_speech="在的，主人。\n晚上好呀。",
            final_speech_segments=["在的，主人。", "晚上好呀。"],
        )

        self.assertEqual(
            turns,
            [
                {"speaker": PERSONA.assistant_name, "speech": "在的，主人。"},
                {"speaker": PERSONA.assistant_name, "speech": "晚上好呀。"},
            ],
        )

    def test_build_dialogue_turns_accepts_multiple_prefaces(self) -> None:
        turns = self.engine._build_dialogue_turns(
            preface_turn=[
                {"speaker": PERSONA.assistant_name, "speech": "我先查一下。"},
                {"speaker": PERSONA.assistant_name, "speech": "我再处理下一步。"},
            ],
            npc_turns=[],
            final_speech="整理好了。",
        )

        self.assertEqual(
            turns,
            [
                {"speaker": PERSONA.assistant_name, "speech": "我先查一下。"},
                {"speaker": PERSONA.assistant_name, "speech": "我再处理下一步。"},
                {"speaker": PERSONA.assistant_name, "speech": "整理好了。"},
            ],
        )

    def test_tool_call_signature_is_stable_for_duplicate_guard(self) -> None:
        left = self.engine._tool_call_signature({"type": "fake_tool", "query": "hello", "count": 1})
        right = self.engine._tool_call_signature({"count": 1, "query": "hello", "type": "fake_tool"})

        self.assertEqual(left, right)

    def test_multi_tool_followup_context_allows_or_blocks_more_tools(self) -> None:
        allow_context = self.engine._build_multi_tool_followup_context(["第 1 次工具结果：ok"], allow_more=True)
        block_context = self.engine._build_multi_tool_followup_context(
            ["第 1 次工具结果：ok"],
            allow_more=False,
            stop_reason="tool_budget_exhausted",
        )

        for context in (allow_context, block_context):
            self.assertEqual(context.count("第 1 次工具结果：ok"), 1)
        self.assertNotEqual(allow_context, block_context)

    def test_tool_round_hard_limit_is_single_config_without_family_expansion(self) -> None:
        with patch.object(config, "TOOL_ROUND_HARD_LIMIT", 0, create=True):
            self.assertEqual(self.engine._max_tool_rounds(), 0)
        with patch.object(config, "TOOL_ROUND_HARD_LIMIT", 64, create=True):
            self.assertEqual(self.engine._max_tool_rounds(), 64)
        with patch.object(config, "TOOL_ROUND_HARD_LIMIT", 12, create=True):
            self.assertEqual(self.engine._max_tool_rounds(), 12)

    def test_unlimited_tool_rounds_disable_budget_warning(self) -> None:
        with patch.object(config, "TOOL_ROUND_WARNING_REMAINING", 8, create=True):
            self.assertEqual(self.engine._tool_round_warning_remaining(hard_limit=0), 0)

    def test_tool_round_warning_explains_memcore_and_checkpoint_causality(self) -> None:
        self.engine.memcore_manager = SimpleNamespace(enabled=True)
        warning = self.engine._build_tool_round_warning(used_rounds=40, hard_limit=48)

        self.assertIn("已使用 40/48", warning)
        self.assertIn("工具仍然可用", warning)
        self.assertIn("长任务也可能在本轮内压缩", warning)
        self.assertIn("原文、可回读卡片或阶段摘要", warning)
        self.assertIn("open_memory", warning)
        self.assertIn("不会自动把分散在多轮调用中", warning)
        self.assertIn("真实项目中写入或更新", warning)
        self.assertIn("无需额外创建文件", warning)

    def test_build_tool_prompt_context_carries_no_per_tool_instructions(self) -> None:
        class StubTool:
            def build_prompt_instruction(self) -> str:
                return "- fake_tool：测试用工具。"

        self.engine.tool_handlers = {"fake_tool": StubTool()}
        prompt = self._prompt(allow_tool_call=True)

        # Native schemas are the single per-tool channel; the round prompt no
        # longer repeats tool descriptions or their JSON arguments.
        self.assertNotIn("当前可调用工具", prompt)
        self.assertNotIn("fake_tool", prompt)
        self.assertNotIn("工具决策原则", prompt)
        self.assertNotIn("真正调用工具只能写在 tool_call 字段", prompt)

    def test_normalize_tool_call_dispatches_to_registered_handler(self) -> None:
        class StubTool:
            def normalize_call(self, value):
                if value.get("type") != "fake_tool":
                    return None
                return {"type": "fake_tool", "query": "ok"}

        self.engine.tool_handlers = {"fake_tool": StubTool()}
        normalized = self.engine._normalize_tool_call({"type": "fake_tool", "query": "hello"})
        self.assertEqual(normalized, {"type": "fake_tool", "query": "ok", "_tool_invocation_id": ANY})
        self.assertRegex(normalized["_tool_invocation_id"], r"^call_[0-9a-f]+$")

    def test_tool_round_does_not_synthesize_actions_from_narration(self) -> None:
        cases = [
            ("再测试一下下载视频？ https://b23.tv/fwo4WAr", "工具调用：fetch_media_from_url，目标链接：https://b23.tv/fwo4WAr。"),
            ("你这个工具需要传什么参数？", "这个工具叫 fetch_media_from_url，参数是 url: https://b23.tv/fwo4WAr。"),
            ("重试下载", "我调用 fetch_media_from_url 下载刚才的链接。"),
            ("人声分离", "好，歌曲人声分离，现在开始。"),
        ]
        context = ClientProtocolContext(requested_mode=ClientMode.QQ_TEXT, effective_mode=ClientMode.QQ_TEXT)
        for user_message, speech in cases:
            with self.subTest(user_message=user_message):
                output, calls, rejections = self.engine._prepare_tool_round_decisions(
                    final_output={"speech": speech}, user_message=user_message,
                    client_context=context, profile_user_id="qq_group", session_id="qq_group",
                )
                self.assertEqual(output, {"speech": speech})
                self.assertEqual(calls, [])
                self.assertEqual(rejections, [])





    def test_capability_registry_declares_client_tool_layers(self) -> None:
        registry = CapabilityRegistry()

        scene_tools = registry.tool_names_for_mode(ClientMode.SCENE_STATIC)
        qq_tools = registry.tool_names_for_mode(ClientMode.QQ_TEXT)
        desktop_tools = registry.tool_names_for_mode(ClientMode.DESKTOP_PET)

        self.assertNotIn("manage_gift", scene_tools)
        self.assertNotIn("call_npc", scene_tools)
        self.assertIn("web_search", scene_tools)
        self.assertNotIn("open_browser", scene_tools)
        self.assertNotIn("browser_page", scene_tools)
        self.assertNotIn("open_music_search", scene_tools)
        self.assertNotIn("transcribe_media", scene_tools)
        self.assertNotIn("send_sticker", scene_tools)

        self.assertNotIn("transcribe_media", qq_tools)
        self.assertIn("send_file", qq_tools)
        self.assertIn("send_sticker", qq_tools)
        self.assertIn("web_search", qq_tools)
        self.assertNotIn("open_browser", qq_tools)
        self.assertIn("browser_page", qq_tools)
        self.assertNotIn("open_music_search", qq_tools)
        self.assertNotIn("manage_gift", qq_tools)

        self.assertNotIn("transcribe_media", desktop_tools)
        self.assertIn("send_file", desktop_tools)
        self.assertIn("web_search", desktop_tools)
        self.assertNotIn("open_browser", desktop_tools)
        self.assertIn("browser_page", desktop_tools)
        self.assertIn("open_music_search", desktop_tools)
        self.assertNotIn("send_sticker", desktop_tools)
        self.assertNotIn("manage_gift", desktop_tools)

        desktop_selection = registry.select(
            CapabilitySnapshot(
                client_mode=ClientMode.DESKTOP_PET,
                has_any_attachment=True,
                has_media_attachment=True,
            )
        )
        self.assertIn("desktop_file_handoff", desktop_selection.module_names)
        self.assertIn("media_workbench", desktop_selection.module_names)
        self.assertIn("internet_access", desktop_selection.module_names)
        self.assertIn("desktop_managed_browser", desktop_selection.module_names)
        self.assertIn("desktop_music_request", desktop_selection.module_names)
        self.assertIn("desktop_workspace", desktop_selection.layer_names)
        self.assertIn("shared_media", desktop_selection.layer_names)
        self.assertIn("web", desktop_selection.layer_names)
        self.assertIn("desktop_browser", desktop_selection.layer_names)
        self.assertIn("music_request", desktop_selection.layer_names)
        self.assertNotIn("qq_delivery", desktop_selection.layer_names)
        self.assertIn("inspect_media_info", desktop_selection.tool_names)
        self.assertIn("send_file", desktop_selection.tool_names)
        self.assertIn("web_search", desktop_selection.tool_names)
        self.assertNotIn("open_browser", desktop_selection.tool_names)
        self.assertIn("browser_page", desktop_selection.tool_names)
        self.assertIn("open_music_search", desktop_selection.tool_names)
        self.assertNotIn("send_sticker", desktop_selection.tool_names)

        qq_selection = registry.select(CapabilitySnapshot(client_mode=ClientMode.QQ_TEXT))
        self.assertIn("qq_delivery", qq_selection.layer_names)
        self.assertIn("desktop_managed_browser", qq_selection.module_names)
        self.assertIn("browser_page", qq_selection.tool_names)
        self.assertIn("send_sticker", qq_selection.tool_names)
        self.assertNotIn("media_workbench", qq_selection.module_names)

        qq_selection_with_generated_file = registry.select(
            CapabilitySnapshot(
                client_mode=ClientMode.QQ_TEXT,
                has_generated_file=True,
            )
        )
        self.assertIn("generated_file_management", qq_selection_with_generated_file.module_names)
        self.assertIn("inspect_generated_file", qq_selection_with_generated_file.tool_names)
        self.assertIn("send_file", qq_selection_with_generated_file.tool_names)

        scene_selection_with_files = registry.select(
            CapabilitySnapshot(
                client_mode=ClientMode.SCENE_STATIC,
                has_any_attachment=True,
                has_media_attachment=True,
                has_generated_file=True,
                has_media_generated_file=True,
            )
        )
        self.assertNotIn("web_scene", scene_selection_with_files.layer_names)
        self.assertNotIn("media_workbench", scene_selection_with_files.module_names)
        self.assertNotIn("qq_delivery", scene_selection_with_files.layer_names)
        self.assertNotIn("desktop_workspace", scene_selection_with_files.layer_names)
        self.assertNotIn("send_file", scene_selection_with_files.tool_names)
        self.assertNotIn("inspect_media_info", scene_selection_with_files.tool_names)

    def test_desktop_tool_prompt_uses_desktop_layers_without_qq_or_web_tools(self) -> None:
        class StubTool:
            def __init__(self, name: str) -> None:
                self.name = name

            def build_prompt_instruction(self) -> str:
                return f"- {self.name}：测试用工具。"

            def normalize_call(self, value):
                if value.get("type") != self.name:
                    return None
                return {"type": self.name}

        with tempfile.TemporaryDirectory() as temp_dir:
            self.engine.store = MemoryStore(Path(temp_dir))
            self.engine.capability_registry = CapabilityRegistry()
            self.engine.tool_handlers = {
                name: StubTool(name)
                for name in [
                    "manage_persona",
                    "fetch_media_from_url",
                    "sync_attachment_workspace",
                    "inspect_attachment",
                    "retry_attachment",
                    "clear_attachment_focus",
                    "inspect_media_info",
                    "send_file",
                    "send_sticker",
                    "manage_gift",
                ]
            }
            desktop_context = ModeProfileRegistry().resolve_from_payload({"client_mode": "desktop_pet"})

            prompt = self._prompt(
                allow_tool_call=True,
                client_context=desktop_context,
                profile_user_id="master",
                session_id="desktop_pet_test",
            )
            self.assertIn("fetch_media_from_url", self.exposed_tool_names)
            self.assertNotIn("compose_file", self.exposed_tool_names)
            self.assertNotIn("sync_attachment_workspace", self.exposed_tool_names)
            self.assertNotIn("inspect_media_info", self.exposed_tool_names)
            self.assertNotIn("send_sticker", self.exposed_tool_names)
            self.assertNotIn("manage_gift", self.exposed_tool_names)

            media = self.engine.store.add_attachment_inbox_item(
                profile_user_id="master",
                session_id="desktop_pet_test",
                source="desktop_pet",
                kind="audio",
                status="ready",
                origin_name="voice.wav",
                file_ext=".wav",
                detail={"media_info": {"audio": {"codec": "pcm"}}},
                timestamp=100,
            )
            prompt_with_media = self._prompt(
                allow_tool_call=True,
                client_context=desktop_context,
                profile_user_id="master",
                session_id="desktop_pet_test",
            )

            self.assertNotIn("sync_attachment_workspace", self.exposed_tool_names)
            self.assertIn("inspect_media_info", self.exposed_tool_names)
            self.assertNotIn("convert_media_file", prompt_with_media)
            self.assertNotIn("transcribe_media", self.exposed_tool_names)
            self.assertIn("send_file", self.exposed_tool_names)
            self.assertIn("【桌宠文件交付】", prompt_with_media)
            self.assertIn("delivery_action", prompt_with_media)
            self.assertNotIn("send_sticker", self.exposed_tool_names)
            self.assertNotIn("manage_gift", self.exposed_tool_names)

            qq_context = ModeProfileRegistry().resolve_from_payload({"client_mode": "qq_text"})
            qq_prompt_with_media = self._prompt(
                allow_tool_call=True,
                client_context=qq_context,
                profile_user_id="master",
                session_id="desktop_pet_test",
            )
            self.assertIn("send_file", self.exposed_tool_names)
            self.assertNotIn("【桌宠文件交付】", qq_prompt_with_media)
            self.assertEqual(
                self.engine._normalize_tool_call(
                    {"type": "inspect_media_info", "source_id": media["attachment_handle"]},
                    client_context=desktop_context,
                    profile_user_id="master",
                    session_id="desktop_pet_test",
                ),
                {"type": "inspect_media_info", "_tool_invocation_id": ANY},
            )
            self.assertEqual(
                self.engine._normalize_tool_call(
                    {"type": "send_sticker"},
                    client_context=desktop_context,
                    profile_user_id="master",
                    session_id="desktop_pet_test",
                ),
                {"type": "send_sticker", "_tool_invocation_id": ANY},
            )

    def test_capability_registry_keeps_light_hints_and_hides_inactive_tools(self) -> None:
        class StubTool:
            def __init__(self, name: str) -> None:
                self.name = name

            def build_prompt_instruction(self) -> str:
                return f"- {self.name}：测试用工具。"

            def normalize_call(self, value):
                if value.get("type") != self.name:
                    return None
                return {"type": self.name}

        with tempfile.TemporaryDirectory() as temp_dir:
            self.engine.store = MemoryStore(Path(temp_dir))
            self.engine.capability_registry = CapabilityRegistry()
            self.engine.tool_handlers = {
                name: StubTool(name)
                for name in [
                    "manage_persona",
                    "fetch_media_from_url",
                    "read_attachment_section",
                    "inspect_media_info",
                    "inspect_generated_file",
                    "send_file",
                    "manage_generated_file",
                ]
            }
            qq_context = ModeProfileRegistry().resolve_from_payload({"client_mode": "qq_text"})

            prompt = self._prompt(
                allow_tool_call=True,
                client_context=qq_context,
                profile_user_id="master",
                session_id="qq_pri_1",
            )

            self.assertIn("可用能力概览", prompt)
            self.assertIn("可按需激活的能力", prompt)
            self.assertIn("当前会话和可见工作区里还没有可处理的文档材料", prompt)
            self.assertIn("用户上传音频/视频、提供可下载的公开媒体链接", prompt)
            self.assertNotIn("短任务直接调用工具完成", prompt)
            self.assertIn("文档", prompt)
            self.assertIn("音频/视频", prompt)
            self.assertIn("如果用户只要原视频/原音频，下载后直接交付原文件", prompt)
            self.assertIn("fetch_media_from_url", self.exposed_tool_names)
            self.assertNotIn("compose_file", self.exposed_tool_names)
            self.assertNotIn("inspect_media_info", self.exposed_tool_names)
            self.assertNotIn("separate_audio_stems", self.exposed_tool_names)
            self.assertNotIn("clean_voice_track", self.exposed_tool_names)
            self.assertNotIn("transcribe_media", self.exposed_tool_names)
            self.assertNotIn("prepare_voice_dataset", self.exposed_tool_names)
            self.assertNotIn("read_attachment_section", self.exposed_tool_names)
            self.assertEqual(
                self.engine._normalize_tool_call(
                    {"type": "inspect_media_info", "source_id": "audio_001"},
                    client_context=qq_context,
                    profile_user_id="master",
                    session_id="qq_pri_1",
                ),
                {"type": "inspect_media_info", "_tool_invocation_id": ANY},
            )

    def test_desktop_workspace_materials_expand_matching_tools_without_upload(self) -> None:
        class StubTool:
            def __init__(self, name: str) -> None:
                self.name = name

            def build_prompt_instruction(self) -> str:
                return f"- {self.name}：测试用工具。"

            def normalize_call(self, value):
                return dict(value) if value.get("type") == self.name else None

        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir)
            self.engine.store = MemoryStore(base_dir / "data")
            self.engine.workspace_file_service = WorkspaceFileService(
                root_dir=base_dir / "Akane Workspace",
                store=self.engine.store,
            )
            (self.engine.workspace_file_service.root_dir / "Inbox" / "brief.pdf").write_bytes(b"pdf")
            (self.engine.workspace_file_service.root_dir / "Inbox" / "song.wav").write_bytes(b"wav")
            self.engine.capability_registry = CapabilityRegistry()
            self.engine.tool_handlers = {
                name: StubTool(name)
                for name in [
                    "list_material_directory",
                    "register_material_files",
                    "read_attachment_section",
                    "inspect_media_info",
                ]
            }
            desktop_context = ModeProfileRegistry().resolve_from_payload({"client_mode": "desktop_pet"})

            prompt = self._prompt(
                allow_tool_call=True,
                client_context=desktop_context,
                profile_user_id="master",
                session_id="desktop_workspace_materials",
            )

            self.assertIn("read_attachment_section", self.exposed_tool_names)
            self.assertIn("inspect_media_info", self.exposed_tool_names)
            self.assertNotIn("transcribe_media", self.exposed_tool_names)
            self.assertNotIn("还没有可处理的文档材料", prompt)
            self.assertNotIn("还没有可处理的音频或视频", prompt)

            qq_context = ModeProfileRegistry().resolve_from_payload({"client_mode": "qq_text"})
            qq_prompt = self._prompt(
                allow_tool_call=True,
                client_context=qq_context,
                profile_user_id="master",
                session_id="desktop_workspace_materials",
            )
            self.assertNotIn("read_attachment_section", self.exposed_tool_names)
            self.assertNotIn("transcribe_media", self.exposed_tool_names)

    def test_ready_material_does_not_advertise_retired_builtin_rvc(self) -> None:
        class StubTool:
            def __init__(self, name: str, *, ready: bool = True) -> None:
                self.name = name
                self.ready = ready

            def capability_status(self):
                if self.ready:
                    return {"enabled": True, "status": "ready"}
                return {"enabled": False, "status": "unavailable", "reason": "rvc_webui_unreachable"}

            def build_prompt_instruction(self) -> str:
                return f"- {self.name}：测试用工具。"

            def normalize_call(self, value):
                return dict(value) if value.get("type") == self.name else None

        with tempfile.TemporaryDirectory() as temp_dir:
            self.engine.store = MemoryStore(Path(temp_dir))
            self.engine.capability_registry = CapabilityRegistry()
            self.engine.tool_handlers = {
                "inspect_media_info": StubTool("inspect_media_info"),
                "cover_song": StubTool("cover_song", ready=False),
            }
            self.engine.store.add_attachment_inbox_item(
                profile_user_id="master",
                session_id="rvc_unavailable",
                source="qq",
                kind="audio",
                status="ready",
                origin_name="song.wav",
                file_ext=".wav",
                detail={"media_info": {"audio": {"codec": "pcm"}}},
                timestamp=100,
            )
            qq_context = ModeProfileRegistry().resolve_from_payload({"client_mode": "qq_text"})

            prompt = self._prompt(
                allow_tool_call=True,
                client_context=qq_context,
                profile_user_id="master",
                session_id="rvc_unavailable",
            )

            self.assertIn("inspect_media_info", self.exposed_tool_names)
            self.assertNotIn("cover_song", self.exposed_tool_names)
            self.assertNotIn("暂不可用的能力", prompt)
            self.assertNotIn("RVC", prompt)
            self.assertNotIn("翻唱", prompt)

    def test_capability_registry_expands_media_document_and_generated_tools(self) -> None:
        class StubTool:
            def __init__(self, name: str) -> None:
                self.name = name

            def build_prompt_instruction(self) -> str:
                return f"- {self.name}：测试用工具。"

            def normalize_call(self, value):
                if value.get("type") != self.name:
                    return None
                return {"type": self.name}

        with tempfile.TemporaryDirectory() as temp_dir:
            self.engine.store = MemoryStore(Path(temp_dir))
            self.engine.capability_registry = CapabilityRegistry()
            self.engine.tool_handlers = {
                name: StubTool(name)
                for name in [
                    "manage_persona",
                    "fetch_media_from_url",
                    "sync_attachment_workspace",
                    "inspect_attachment",
                    "retry_attachment",
                    "clear_attachment_focus",
                    "read_attachment_section",
                    "inspect_media_info",
                    "inspect_generated_file",
                    "send_file",
                    "manage_generated_file",
                ]
            }
            qq_context = ModeProfileRegistry().resolve_from_payload({"client_mode": "qq_text"})
            media = self.engine.store.add_attachment_inbox_item(
                profile_user_id="master",
                session_id="qq_pri_1",
                source="qq",
                kind="audio",
                status="ready",
                origin_name="song.mp3",
                file_ext=".mp3",
                detail={"media_info": {"audio": {"codec": "mp3"}}},
                timestamp=100,
            )
            document = self.engine.store.add_attachment_inbox_item(
                profile_user_id="master",
                session_id="qq_pri_1",
                source="qq",
                kind="document",
                status="ready",
                origin_name="notes.txt",
                file_ext=".txt",
                detail={"file_kind": "txt", "text_preview": "hello"},
                timestamp=110,
            )
            self.engine.store.add_generated_file(
                profile_user_id="master",
                session_id="qq_pri_1",
                output_title="输出",
                output_format="mp3",
                storage_relpath="generated/out.mp3",
                timestamp=120,
            )

            prompt = self._prompt(
                allow_tool_call=True,
                client_context=qq_context,
                profile_user_id="master",
                session_id="qq_pri_1",
            )

            self.assertNotIn("sync_attachment_workspace", self.exposed_tool_names)
            self.assertIn("fetch_media_from_url", self.exposed_tool_names)
            self.assertIn("read_attachment_section", self.exposed_tool_names)
            self.assertNotIn("separate_audio_stems", self.exposed_tool_names)
            self.assertNotIn("clean_voice_track", self.exposed_tool_names)
            self.assertNotIn("transcribe_media", self.exposed_tool_names)
            self.assertNotIn("prepare_voice_dataset", self.exposed_tool_names)
            self.assertIn("inspect_media_info", self.exposed_tool_names)
            self.assertIn("inspect_generated_file", self.exposed_tool_names)
            self.assertIn("send_file", self.exposed_tool_names)
            self.assertNotIn("send_generated_file", self.exposed_tool_names)
            self.assertIn("manage_generated_file", self.exposed_tool_names)
            self.assertEqual(
                self.engine._normalize_tool_call(
                    {"type": "inspect_media_info", "source_id": media["attachment_handle"]},
                    client_context=qq_context,
                    profile_user_id="master",
                    session_id="qq_pri_1",
                ),
                {"type": "inspect_media_info", "_tool_invocation_id": ANY},
            )
            self.assertEqual(
                self.engine._normalize_tool_call(
                    {"type": "prepare_voice_dataset", "source_ids": [media["attachment_handle"]]},
                    client_context=qq_context,
                    profile_user_id="master",
                    session_id="qq_pri_1",
                ),
                {"type": "prepare_voice_dataset", "source_ids": [media["attachment_handle"]], "_tool_invocation_id": ANY},
            )
            self.assertEqual(
                self.engine._normalize_tool_call(
                    {"type": "separate_audio_stems", "source_id": media["attachment_handle"]},
                    client_context=qq_context,
                    profile_user_id="master",
                    session_id="qq_pri_1",
                ),
                {"type": "separate_audio_stems", "source_id": media["attachment_handle"], "_tool_invocation_id": ANY},
            )

            self.engine.store.clear_attachment_inbox_items(
                profile_user_id="master",
                session_id="qq_pri_1",
                target="all",
                timestamp=130,
            )
            self.engine.store.update_generated_file(
                profile_user_id="master",
                session_id="qq_pri_1",
                generated_id=self.engine.store.list_generated_files(
                    profile_user_id="master",
                    session_id="qq_pri_1",
                    statuses=["ready"],
                    limit=1,
                )[0]["generated_id"],
                status="removed",
                updated_at=140,
            )
            prompt_after_clear = self._prompt(
                allow_tool_call=True,
                client_context=qq_context,
                profile_user_id="master",
                session_id="qq_pri_1",
            )

            self.assertIn("音频/视频", prompt_after_clear)
            self.assertIn("fetch_media_from_url", self.exposed_tool_names)
            self.assertNotIn("sync_attachment_workspace", self.exposed_tool_names)
            self.assertNotIn("read_attachment_section", self.exposed_tool_names)
            self.assertNotIn("separate_audio_stems", self.exposed_tool_names)
            self.assertNotIn("clean_voice_track", self.exposed_tool_names)
            self.assertNotIn("transcribe_media", self.exposed_tool_names)
            self.assertNotIn("prepare_voice_dataset", self.exposed_tool_names)
            self.assertNotIn("inspect_media_info", self.exposed_tool_names)
            self.assertNotIn("inspect_generated_file", self.exposed_tool_names)
            self.assertNotIn("send_file", self.exposed_tool_names)
            self.assertNotIn("manage_generated_file", self.exposed_tool_names)

    def test_media_preset_routing_appears_in_prompt_for_chat_clients(self) -> None:
        class StubMediaTool:
            def __init__(self, name: str) -> None:
                self.tool_type = name

            def build_prompt_instruction(self) -> str:
                return f"- {self.tool_type}：测试用工具。"

            def normalize_call(self, value):
                return dict(value) if value.get("type") == self.tool_type else None

        with tempfile.TemporaryDirectory() as temp_dir:
            self.engine.store = MemoryStore(Path(temp_dir))
            self.engine.capability_registry = CapabilityRegistry()
            media_tools = (
                "inspect_media_info",
            )
            self.engine.tool_handlers = {name: StubMediaTool(name) for name in media_tools}
            self.engine.store.add_attachment_inbox_item(
                profile_user_id="master",
                session_id="session",
                source="qq",
                kind="audio",
                status="ready",
                origin_name="test.wav",
                file_ext=".wav",
                detail={"media_info": {"audio": {"codec": "pcm"}}},
                timestamp=100,
            )
            qq_context = ModeProfileRegistry().resolve_from_payload({"client_mode": "qq_text"})
            desktop_context = ModeProfileRegistry().resolve_from_payload({"client_mode": "desktop_pet"})

            no_media_prompt = self._prompt(
                allow_tool_call=True,
                client_context=qq_context,
                profile_user_id="master",
                session_id="empty_session",
            )
            self.assertNotIn("\n".join(MEDIA_PRESET_ROUTING), no_media_prompt)

            prompt = self._prompt(
                allow_tool_call=True,
                client_context=qq_context,
                profile_user_id="master",
                session_id="session",
            )

            self.assertIn("\n".join(MEDIA_PRESET_ROUTING), prompt)
            self.assertNotIn("transcribe_media output_format=srt", prompt)
            self.assertNotIn("convert_media_file", prompt)
            self.assertNotIn("clean_voice_track", prompt)
            self.assertNotIn("separate_audio_stems", prompt)
            self.assertNotIn("prepare_voice_dataset", prompt)
            self.assertIn("send_file", prompt)

            desktop_prompt = self._prompt(
                allow_tool_call=True,
                client_context=desktop_context,
                profile_user_id="master",
                session_id="session",
            )
            self.assertIn("\n".join(MEDIA_PRESET_ROUTING), desktop_prompt)

    def test_web_scene_excludes_all_media_workbench_tools(self) -> None:
        registry = CapabilityRegistry()
        scene_tools = registry.tool_names_for_mode(ClientMode.SCENE_STATIC)
        for tool in {
            "inspect_media_info",
            "separate_audio_stems",
        }:
            self.assertNotIn(tool, scene_tools, f"{tool} should not be available in web scene mode")

    def test_web_scene_prompt_excludes_media_preset_routing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self.engine.store = MemoryStore(Path(temp_dir))
            self.engine.capability_registry = CapabilityRegistry()
            self.engine.tool_handlers = {}
            self.engine.store.add_attachment_inbox_item(
                profile_user_id="master",
                session_id="session",
                source="web",
                kind="audio",
                status="ready",
                origin_name="test.wav",
                file_ext=".wav",
                detail={"media_info": {"audio": {"codec": "pcm"}}},
                timestamp=100,
            )
            scene_context = ModeProfileRegistry().resolve_from_payload({"client_mode": "scene_static"})
            prompt = self._prompt(
                allow_tool_call=True,
                client_context=scene_context,
                profile_user_id="master",
                session_id="session",
            )
            self.assertNotIn("\n".join(MEDIA_PRESET_ROUTING), prompt)

    def test_execute_tool_call_dispatches_to_registered_handler(self) -> None:
        class StubTool:
            def normalize_call(self, value):
                if value.get("type") != "fake_tool":
                    return None
                return {"type": "fake_tool", "query": "ok"}

            def execute(self, *, call, context):
                return ToolExecutionResult(
                    tool_type=call["type"],
                    followup_context=context.session_id,
                )

        self.engine.tool_handlers = {"fake_tool": StubTool()}
        result = self.engine._execute_tool_call(
            profile_user_id="user-1",
            session_id="session-1",
            tool_call={"type": "fake_tool", "query": "hello"},
            visual_payload={"emotion": "happy"},
            now_ts=123,
        )

        self.assertEqual(
            result,
            ToolExecutionResult(tool_type="fake_tool", followup_context="session-1"),
        )



if __name__ == '__main__':
    unittest.main()
