"""Stage/order contracts for normalize_reply_output.

The per-field results are covered elsewhere; these check that the client-scoped
stages run against the reply in the order the clients depend on: the resource
manifest normalizes first, the output adapter projects last.
"""

from __future__ import annotations

import unittest
from typing import Any

from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.agent.generation.decision import GenerationDecisionMixin
from companion_v01.replies.normalization import normalize_reply_output
from companion_v01.tools.protocol.invocation import (
    NATIVE_TOOL_CALL_FIELD, NATIVE_TOOL_CALLS_FIELD, TOOL_CAPABILITY_SELECTION_FIELD,
)

_VISUAL_DEFAULTS = {
    "emotion": "normal",
    "outfit": "default",
    "major": "default",
    "minor": "default",
    "background": "default",
    "bgm": "",
}


class _RecordingAdapterRegistry:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        self.received: dict[str, Any] = {}

    def normalize(self, normalized: dict, ctx: ClientProtocolContext) -> dict:
        self.calls.append("adapter")
        self.received = dict(normalized)
        projected = dict(normalized)
        projected["client_mode"] = ctx.effective_mode.value
        return projected


class _RecordingManifestService:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        self.received: dict[str, Any] = {}

    def _record(self, normalized: dict) -> dict:
        self.received = dict(normalized)
        updated = dict(normalized)
        updated["emotion"] = "smile"
        return updated

    def normalize_emotion_output(self, normalized: dict) -> dict:
        self.calls.append("normalize_emotion_output")
        return self._record(normalized)

    def normalize_visual_output(self, normalized: dict) -> dict:
        self.calls.append("normalize_visual_output")
        return self._record(normalized)


class _FakeEngine:
    def __init__(self, mode: ClientMode, capabilities: tuple[str, ...]) -> None:
        self.calls: list[str] = []
        self.mode = mode
        self.capabilities = capabilities
        self.adapter_registry = _RecordingAdapterRegistry(self.calls)
        self.resource_manifest = None

    def _resolve_client_protocol_context(self, payload: dict[str, Any] | None) -> ClientProtocolContext:
        return ClientProtocolContext(
            requested_mode=self.mode,
            effective_mode=self.mode,
            capabilities=self.capabilities,
        )

    def _get_output_adapter_registry(self) -> _RecordingAdapterRegistry:
        return self.adapter_registry

    def _get_persona_card_service(self) -> None:
        return None

    def _normalize_choices(self, value: Any) -> list[dict[str, str]]:
        return list(value or [])

    def _normalize_memory_tags(self, *args: Any, **kwargs: Any) -> str:
        return ""


class ReplyNormalizationStageTests(unittest.TestCase):
    def test_only_native_carriers_are_generation_decisions(self) -> None:
        decisions = GenerationDecisionMixin()
        retired = {"tool_call": {"type": "fabricated_action"}, "speech": ""}
        self.assertFalse(decisions._output_has_tool_call(retired))
        self.assertTrue(decisions._is_retryable_generation_output(retired))
        for native in ({NATIVE_TOOL_CALL_FIELD: {"type": "real_action"}},
                       {NATIVE_TOOL_CALLS_FIELD: [{"type": "real_action"}]}):
            with self.subTest(native=native):
                self.assertTrue(decisions._output_has_tool_call(native))
                self.assertFalse(decisions._is_retryable_generation_output(native))

    def _normalize(self, engine: _FakeEngine, manifest: _RecordingManifestService, result: dict[str, Any], **overrides: Any) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "result": result,
            "visual_defaults": dict(_VISUAL_DEFAULTS),
            "allow_tool_call": True,
            "debug_enabled": False,
            "resource_manifest": manifest,
        }
        kwargs.update(overrides)
        return normalize_reply_output(engine, **kwargs)

    def test_the_manifest_normalizes_before_the_output_adapter(self) -> None:
        engine = _FakeEngine(ClientMode.QQ_TEXT, ("speech_segments", "tool_actions"))
        manifest = _RecordingManifestService(engine.calls)

        normalized = self._normalize(engine, manifest, {"speech": "你好", "emotion": "happy"})

        self.assertEqual(engine.calls, ["normalize_emotion_output", "adapter"])
        self.assertEqual(manifest.received["emotion"], "happy")
        self.assertEqual(engine.adapter_registry.received["emotion"], "smile")
        self.assertEqual(normalized["client_mode"], ClientMode.QQ_TEXT.value)

    def test_qq_text_drops_scene_only_fields_and_keeps_local_visual_defaults(self) -> None:
        engine = _FakeEngine(ClientMode.QQ_TEXT, ("speech_segments", "tool_actions"))
        manifest = _RecordingManifestService(engine.calls)

        normalized = self._normalize(
            engine,
            manifest,
            {"speech": "你好", "code_snippet": "print(1)", "choices": [{"id": "a", "text": "A"}]},
        )

        self.assertNotIn("code_snippet", normalized)
        self.assertNotIn("choices", normalized)
        self.assertEqual(normalized["character"]["outfit"], _VISUAL_DEFAULTS["outfit"])
        self.assertEqual(normalized["scene"]["major"], _VISUAL_DEFAULTS["major"])

    def test_scene_client_keeps_code_snippet_and_choices(self) -> None:
        engine = _FakeEngine(ClientMode.SCENE_STATIC, ("speech_segments", "choices"))
        manifest = _RecordingManifestService(engine.calls)

        normalized = self._normalize(
            engine,
            manifest,
            {"speech": "你好", "code_snippet": "print(1)", "choices": [{"id": "a", "text": "A"}]},
        )

        self.assertEqual(normalized["code_snippet"], "print(1)")
        self.assertEqual(normalized["choices"], [{"id": "a", "text": "A"}])
        self.assertEqual(engine.calls, ["normalize_visual_output", "adapter"])

    def test_explicit_silence_keeps_its_marker_and_skips_display_text(self) -> None:
        engine = _FakeEngine(ClientMode.QQ_TEXT, ("speech_segments",))
        manifest = _RecordingManifestService(engine.calls)

        normalized = self._normalize(engine, manifest, {"speech": "", "utterances": []})

        self.assertTrue(normalized["_deliberate_silence"])
        self.assertEqual(normalized["speech"], "")

    def test_retired_json_tool_field_is_removed_before_manifest_and_adapter(self) -> None:
        for allowed in (False, True):
            with self.subTest(allowed=allowed):
                engine = _FakeEngine(ClientMode.QQ_TEXT, ("speech_segments", "tool_actions"))
                manifest = _RecordingManifestService(engine.calls)
                raw = {"speech": "这是正文。", "tool_call": {"type": "web_search", "query": "example"}}
                normalized = self._normalize(engine, manifest, raw,
                    allow_tool_call=allowed, capability_selection=object())

                for surface in (normalized, manifest.received, engine.adapter_registry.received):
                    self.assertNotIn("tool_call", surface)
                    self.assertNotIn(TOOL_CAPABILITY_SELECTION_FIELD, surface)
                    self.assertEqual(surface["speech"], "这是正文。")
                self.assertIn("tool_call", raw)

    def test_native_carriers_preserve_identity_and_bind_only_explicit_frozen_selection(self) -> None:
        call = {"type": "web_search", "query": "example", "_tool_source": "native_openai", "_tool_invocation_id": "native_1"}
        for field, value in ((NATIVE_TOOL_CALL_FIELD, call), (NATIVE_TOOL_CALLS_FIELD, [call])):
            for allowed in (False, True):
                with self.subTest(field=field, allowed=allowed):
                    engine = _FakeEngine(ClientMode.QQ_TEXT, ("speech_segments", "tool_actions"))
                    manifest = _RecordingManifestService(engine.calls)
                    selection = object()
                    raw = {field: value, "speech": "", TOOL_CAPABILITY_SELECTION_FIELD: object()}
                    normalized = self._normalize(engine, manifest, raw,
                        allow_tool_call=allowed, capability_selection=selection)

                    self.assertNotIn("tool_call", normalized)
                    if allowed:
                        self.assertEqual(normalized[field], value)
                        self.assertIs(normalized[TOOL_CAPABILITY_SELECTION_FIELD], selection)
                        self.assertEqual(normalized["speech"], "")
                    else:
                        self.assertNotIn(field, normalized)
                        self.assertNotIn(TOOL_CAPABILITY_SELECTION_FIELD, normalized)


if __name__ == "__main__":
    unittest.main()
