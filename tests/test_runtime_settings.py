from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.voice.tts.connections import resolve_tts_connection
from companion_v01.store import MemoryStore
from companion_v01.vision.service import VisionObservationService


class BotSettingsViewTests(unittest.TestCase):
    def test_voice_snapshot_isolated_in_private_tts_connection(self) -> None:
        settings_a = BotSettingsView(
            gpt_sovits_tts_timeout_seconds=11.0,
            gpt_sovits_text_lang="zh",
            gpt_sovits_media_type="wav",
            gpt_sovits_streaming_mode=False,
            gpt_sovits_speed_factor=0.8,
            gpt_sovits_text_split_method="cut5",
        )
        settings_b = BotSettingsView(
            gpt_sovits_tts_timeout_seconds=23.0,
            gpt_sovits_text_lang="en",
            gpt_sovits_media_type="mp3",
            gpt_sovits_streaming_mode=True,
            gpt_sovits_speed_factor=1.2,
            gpt_sovits_text_split_method="cut0",
        )

        from companion_v01.capabilities.configuration.providers import save_provider_config
        from companion_v01.capabilities.configuration.voice_profiles import save_voice_profile_config
        with tempfile.TemporaryDirectory() as directory:
            save_provider_config(base_dir=directory, profile_user_id="owner", provider_id="provider.tts.gpt_sovits.local",
                payload={"enabled": True, "endpoint": "http://127.0.0.1:18001"})
            save_voice_profile_config(base_dir=directory, profile_user_id="owner", voice_profile_id="voice",
                payload={"enabled": True, "refAudioPath": str(Path(directory) / "reference.wav"), "promptText": "test"})
            def options(settings):
                invocation = SimpleNamespace(arguments={"voice": {"provider": "provider.tts.gpt_sovits.local", "profile_id": "voice"}},
                    context=SimpleNamespace(profile_user_id="owner", client_mode="desktop_pet"), host_parameters={}, issued_resources={})
                result = resolve_tts_connection(SimpleNamespace(capability_config_base_dir=directory, settings=settings), None, invocation)
                self.assertTrue(result.ok, result)
                return result.options["client"]
            a, b = options(settings_a), options(settings_b)
        fields = ("timeout_seconds", "text_lang", "media_type", "streaming_mode", "speed_factor")
        self.assertEqual(tuple(a[key] for key in fields), (11.0, "zh", "wav", False, 0.8))
        self.assertEqual(tuple(b[key] for key in fields), (23.0, "en", "mp3", True, 1.2))
        self.assertNotEqual(a["text_split_method"], b["text_split_method"])

    def test_config_snapshot_applies_effective_values_without_exposing_secrets(self) -> None:
        config_module = SimpleNamespace(
            TEXT_API_KEY="text-secret",
            TEXT_BASE_URL="https://text.example/v1",
            TEXT_MODEL_NAME="text-model",
            TEXT_API_PROTOCOL="openai",
            AUX_API_KEY="aux-secret",
            AUX_BASE_URL="https://aux.example/v1",
            AUX_MODEL_NAME="aux-model",
            AUX_API_PROTOCOL="responses",
            CHAT_API_KEY="chat-secret",
            CHAT_BASE_URL="https://chat.example/v1",
            CHAT_MODEL_NAME="chat-model",
            CHAT_API_PROTOCOL="openai",
            VISION_API_KEY="vision-secret",
            VISION_BASE_URL="https://vision.example/v1",
            VISION_MODEL_NAME="vision-model",
            VISION_API_PROTOCOL="responses",
            VISION_ENABLED=True,
            VISION_REQUEST_TIMEOUT=45,
            VISION_PROMPT_VERSION="v2",
            VISION_AUTO_SCENE_OBSERVE=False,
            VISION_AUTO_OUTFIT_OBSERVE=False,
            VISION_MAX_IMAGE_BYTES=1024 * 1024,
            IMAGE_GENERATION_ENABLED=True,
            IMAGE_GENERATION_API_KEY="image-secret",
            IMAGE_GENERATION_BASE_URL="https://images.example/v1",
            IMAGE_GENERATION_MODEL="gpt-image-2",
            PROMPT_CACHE_HINTS_ENABLED=True,
            PROMPT_CACHE_HINTS_FORCE=True,
            PROMPT_CACHE_NAMESPACE="bot-a",
            PROMPT_CACHE_RETENTION="24h",
            LLM_CONTEXT_WINDOW=12000,
            LLM_AUTO_COMPACT_TOKEN_LIMIT=9000,
            LLM_THINKING_MODE="enabled",
            LLM_REASONING_EFFORT="medium",
            LLM_AUX_REASONING_EFFORT="low",
            LLM_CHAT_REASONING_EFFORT="high",
        )

        view = BotSettingsView.from_config(config_module)
        public = view.public_snapshot()

        self.assertEqual(view.chat_model_name, "chat-model")
        self.assertEqual(view.aux_api_protocol, "responses")
        self.assertEqual(view.vision_model_name, "vision-model")
        self.assertFalse(view.vision_auto_scene_observe)
        self.assertTrue(view.image_generation_enabled)
        self.assertTrue(public["image_generation"]["enabled"])
        self.assertTrue(public["image_generation"]["configured"])
        self.assertNotIn("image-secret", repr(view))
        self.assertEqual(view.prompt_cache_namespace, "bot-a")
        self.assertEqual(view.llm_context_window, 12000)
        self.assertEqual(view.llm_thinking_mode, "enabled")
        self.assertEqual(view.llm_chat_reasoning_effort, "high")
        self.assertNotIn("secret", repr(view))
        self.assertNotIn("api_key", public["chat"])
        self.assertNotIn("vision-secret", repr(view))
        self.assertTrue(public["vision"]["configured"])
        self.assertEqual(public["context"]["auto_compact_token_limit"], 9000)
        self.assertEqual(public["reasoning"]["thinking_mode"], "enabled")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            view.chat_model_name = "other"  # type: ignore[misc]

    def test_overlay_creates_an_independent_snapshot_and_rejects_unknown_fields(self) -> None:
        base = BotSettingsView(
            chat_api_key="base-key",
            chat_base_url="https://base.example/v1",
            chat_model_name="base-model",
            chat_api_protocol="openai",
        )

        overridden = base.overlay(
            {
                "chat_api_key": "bot-key",
                "chat_model_name": "bot-model",
            }
        )

        self.assertEqual(base.chat_model_name, "base-model")
        self.assertEqual(overridden.chat_model_name, "bot-model")
        self.assertEqual(overridden.chat_base_url, base.chat_base_url)
        vision_override = base.overlay(
            {
                "vision_enabled": False,
                "image_generation_enabled": True,
                "prompt_cache_namespace": "bot-b",
                "llm_context_window": 4096,
                "llm_thinking_mode": "enabled",
                "llm_chat_reasoning_effort": "medium",
            }
        )
        self.assertFalse(vision_override.vision_enabled)
        self.assertTrue(vision_override.image_generation_enabled)
        self.assertEqual(vision_override.prompt_cache_namespace, "bot-b")
        self.assertEqual(vision_override.llm_context_window, 4096)
        self.assertEqual(vision_override.llm_thinking_mode, "enabled")
        self.assertEqual(vision_override.llm_chat_reasoning_effort, "medium")
        with self.assertRaisesRegex(ValueError, "bot_settings_reasoning_effort_invalid"):
            base.overlay({"llm_chat_reasoning_effort": "ultra"})
        with self.assertRaisesRegex(ValueError, "bot_settings_thinking_mode_invalid"):
            base.overlay({"llm_thinking_mode": "sometimes"})
        with self.assertRaises(ValueError) as raised:
            base.overlay({"absolute_path": "not-allowed"})
        self.assertEqual(str(raised.exception), "bot_settings_unknown_field:absolute_path")

    def test_model_service_overlay_updates_chat_aux_and_vision_together(self) -> None:
        base = BotSettingsView(
            vision_api_key="old-vision-key",
            vision_base_url="https://old.example/v1",
            vision_model_name="old-vision",
        )
        updated = base.with_model_service(
            SimpleNamespace(
                api_key="provider-key",
                base_url="https://provider.example/v1",
                chat_model="provider-chat",
                protocol="responses",
                use_for_vision=True,
                vision_model="provider-vision",
                chat_reasoning_effort="",
            )
        )

        self.assertEqual(updated.chat_api_key, "provider-key")
        self.assertEqual(updated.aux_model_name, "provider-chat")
        self.assertEqual(updated.vision_model_name, "provider-vision")
        self.assertFalse(updated.standalone_vision)
        self.assertEqual(updated.chat_api_protocol, "responses")
        self.assertEqual(updated.llm_chat_reasoning_effort, "")

    def test_model_service_standalone_vision_provider_wins_over_chat(self) -> None:
        base = BotSettingsView(
            chat_api_key="chat-key",
            chat_base_url="https://chat.example/v1",
            chat_model_name="chat-model",
            chat_api_protocol="openai",
            vision_api_key="",
            vision_base_url="",
            vision_model_name="",
        )
        updated = base.with_model_service(
            SimpleNamespace(
                api_key="chat-key",
                base_url="https://chat.example/v1",
                chat_model="chat-model",
                protocol="openai",
                use_for_vision=True,
                vision_model="gemini-3.5-flash",
                vision_api_key="vision-key",
                vision_base_url="https://api.akane.win/v1",
                vision_api_protocol="openai",
                chat_reasoning_effort="",
            )
        )

        self.assertEqual(updated.chat_api_key, "chat-key")
        self.assertEqual(updated.chat_base_url, "https://chat.example/v1")
        self.assertEqual(updated.chat_model_name, "chat-model")
        self.assertEqual(updated.vision_api_key, "vision-key")
        self.assertEqual(updated.vision_base_url, "https://api.akane.win/v1")
        self.assertEqual(updated.vision_model_name, "gemini-3.5-flash")
        self.assertTrue(updated.standalone_vision)
        self.assertEqual(updated.vision_api_protocol, "openai")

    def test_model_service_standalone_vision_falls_back_to_protocol(self) -> None:
        base = BotSettingsView()
        updated = base.with_model_service(
            SimpleNamespace(
                api_key="chat-key",
                base_url="https://chat.example/v1",
                chat_model="chat-model",
                protocol="responses",
                use_for_vision=True,
                vision_model="gemini-3.5-flash",
                vision_api_key="vision-key",
                vision_base_url="https://api.akane.win/v1",
                vision_api_protocol="",
                chat_reasoning_effort="",
            )
        )

        self.assertEqual(updated.vision_api_protocol, "responses")

    def test_model_service_standalone_vision_requires_full_route(self) -> None:
        base = BotSettingsView(
            chat_api_key="chat-key",
            chat_base_url="https://chat.example/v1",
            chat_model_name="chat-model",
            chat_api_protocol="openai",
        )
        updated = base.with_model_service(
            SimpleNamespace(
                api_key="chat-key",
                base_url="https://chat.example/v1",
                chat_model="chat-model",
                protocol="openai",
                use_for_vision=True,
                vision_model="gemini-3.5-flash",
                vision_api_key="",
                vision_base_url="",
                vision_api_protocol="",
                chat_reasoning_effort="",
            )
        )

        self.assertEqual(updated.vision_api_key, "chat-key")
        self.assertEqual(updated.vision_base_url, "https://chat.example/v1")
        self.assertEqual(updated.vision_model_name, "gemini-3.5-flash")

    def test_model_service_standalone_vision_disabled_clears_route(self) -> None:
        base = BotSettingsView(
            vision_api_key="old-key",
            vision_base_url="https://old.example/v1",
            vision_model_name="old-model",
        )
        updated = base.with_model_service(
            SimpleNamespace(
                api_key="chat-key",
                base_url="https://chat.example/v1",
                chat_model="chat-model",
                protocol="openai",
                use_for_vision=False,
                vision_model="gemini-3.5-flash",
                vision_api_key="vision-key",
                vision_base_url="https://api.akane.win/v1",
                vision_api_protocol="openai",
                chat_reasoning_effort="",
            )
        )

        self.assertEqual(updated.vision_api_key, "")
        self.assertEqual(updated.vision_base_url, "")
        self.assertEqual(updated.vision_model_name, "")

    def test_model_service_preserves_an_explicit_aux_provider(self) -> None:
        base = BotSettingsView(
            aux_api_key="aux-key",
            aux_base_url="https://api.deepseek.com/v1",
            aux_model_name="deepseek-v4-pro",
            aux_api_protocol="openai",
        )

        updated = base.with_model_service(
            SimpleNamespace(
                api_key="chat-key",
                base_url="https://api.pinaic.com/v1",
                chat_model="gpt-5.6-luna",
                protocol="responses",
                use_for_vision=True,
                vision_model="gpt-5.6-luna",
                chat_reasoning_effort="",
            )
        )

        self.assertEqual(updated.chat_model_name, "gpt-5.6-luna")
        self.assertEqual(updated.chat_api_protocol, "responses")
        self.assertEqual(updated.aux_model_name, "deepseek-v4-pro")
        self.assertEqual(updated.aux_base_url, "https://api.deepseek.com/v1")
        self.assertEqual(updated.aux_api_protocol, "openai")
        self.assertEqual(updated.aux_api_key, "aux-key")

    def test_model_service_reasoning_override_is_isolated_per_bot(self) -> None:
        personal = BotSettingsView(llm_chat_reasoning_effort="high")
        finance = personal.with_model_service(
            SimpleNamespace(
                api_key="finance-key",
                base_url="https://api.pinaic.com/v1",
                chat_model="gpt-5.6-luna",
                protocol="responses",
                use_for_vision=True,
                vision_model="gpt-5.6-luna",
                chat_reasoning_effort="",
            )
        )

        self.assertEqual(personal.llm_chat_reasoning_effort, "high")
        self.assertEqual(finance.llm_chat_reasoning_effort, "")


class LLMRuntimeSettingsIsolationTests(unittest.TestCase):
    def test_omitted_summary_model_uses_session_chat_route_after_switch_and_reload(self) -> None:
        captured = []
        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "companion_v01.model_runtime.runtime.build_llm_client",
            side_effect=lambda **kwargs: SimpleNamespace(route=kwargs["base_url"]),
        ), patch(
            "companion_v01.model_runtime.calls.api.collect_memcore_json",
            side_effect=lambda _runtime, **kwargs: captured.append(kwargs["bundle"]) or {"summary": "ok"},
        ):
            runtime = LLMRuntime(
                settings=BotSettingsView(chat_model_name="chat-default", chat_base_url="https://chat.example/v1"),
                config_module=SimpleNamespace(
                    MEMCORE_SUMMARY_MODEL_NAME="",
                    MEMCORE_SUMMARY_API_KEY="unused-summary-key",
                    MEMCORE_SUMMARY_BASE_URL="https://summary.example/v1",
                ),
                log_dir=temp_dir,
            )
            self.assertIsNone(runtime.memcore_summary)
            runtime.call_memcore_json(system_prompt="s", user_prompt="u", fallback={}, chat_model_override="session-pro")
            runtime.call_memcore_json(system_prompt="s", user_prompt="u", fallback={})
            status = runtime.reload_from_config(settings=BotSettingsView(
                chat_model_name="new-default", chat_base_url="https://new-chat.example/v1",
            ))
            runtime.call_memcore_json(system_prompt="s", user_prompt="u", fallback={}, chat_model_override="session-flash")
        self.assertEqual([bundle.model for bundle in captured], ["session-pro", "chat-default", "session-flash"])
        self.assertEqual([bundle.client.route for bundle in captured], [
            "https://chat.example/v1", "https://chat.example/v1", "https://new-chat.example/v1",
        ])
        self.assertEqual(status["memcoreSummaryModel"], "new-default")

    def test_explicit_summary_model_without_separate_route_reuses_current_chat_client(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "companion_v01.model_runtime.runtime.build_llm_client", side_effect=lambda **_kwargs: SimpleNamespace(),
        ):
            runtime = LLMRuntime(settings=BotSettingsView(chat_model_name="chat"),
                config_module=SimpleNamespace(MEMCORE_SUMMARY_MODEL_NAME="gemini-3.1-pro-high"), log_dir=temp_dir)
            old_client = runtime.chat.client
            self.assertIs(runtime.memcore_summary.client, old_client)
            runtime.reload_from_config(settings=BotSettingsView(chat_model_name="different-chat"))
            self.assertIs(runtime.memcore_summary.client, runtime.chat.client)
            self.assertIsNot(runtime.memcore_summary.client, old_client)
            self.assertEqual(runtime.memcore_summary.model, "gemini-3.1-pro-high")

    def test_incomplete_explicit_summary_route_does_not_mix_provider_credentials(self) -> None:
        runtime = LLMRuntime.__new__(LLMRuntime)
        runtime._config_module = SimpleNamespace(
            MEMCORE_SUMMARY_MODEL_NAME="summary-model", MEMCORE_SUMMARY_BASE_URL="https://summary.example/v1",
        )
        with self.assertLogs("akane.llm_runtime", level="WARNING"):
            bundle = runtime._build_memcore_summary_bundle()
        self.assertIsNone(bundle.client)
        self.assertEqual(bundle.model, "summary-model")

    def test_memcore_summary_prefers_complete_host_dedicated_route(self) -> None:
        from tests.test_multimodal_routing import _runtime
        runtime = _runtime()
        runtime.settings = BotSettingsView(
            chat_api_key="chat-key",
            chat_base_url="https://api.pinaic.com/v1",
            chat_api_protocol="responses",
            image_generation_api_key="image-key",
            image_generation_base_url="https://api.pinaic.com/v1",
        )
        runtime._config_module = SimpleNamespace(
            MEMCORE_SUMMARY_API_KEY="summary-key",
            MEMCORE_SUMMARY_BASE_URL="https://tokenrhythm.studio/v1",
            MEMCORE_SUMMARY_MODEL_NAME="deepseek-v4-pro",
            MEMCORE_SUMMARY_API_PROTOCOL="openai",
        )
        calls: list[dict[str, object]] = []

        def fake_build_llm_client(**kwargs: object) -> SimpleNamespace:
            calls.append(dict(kwargs))
            return SimpleNamespace()

        with patch("companion_v01.model_runtime.runtime.build_llm_client", side_effect=fake_build_llm_client):
            bundle = runtime._build_memcore_summary_bundle()

        self.assertEqual(bundle.model, "deepseek-v4-pro")
        self.assertEqual(
            calls,
            [
                {
                    "api_key": "summary-key",
                    "base_url": "https://tokenrhythm.studio/v1",
                    "protocol": "openai",
                    "timeout": 90.0,
                    "max_retries": 0,
                }
            ],
        )
        self.assertEqual(bundle.client._akane_bundle_role, "memcore_summary")

    def test_memcore_json_explicit_route_ignores_session_chat_model(self) -> None:
        from tests.test_multimodal_routing import _runtime
        runtime = _runtime()
        runtime.memcore_summary = SimpleNamespace(client=object(), model="gpt-5.6-luna")
        runtime.chat = SimpleNamespace(client=object(), model="chat-model")
        runtime._record_metric = lambda *_args, **_kwargs: None
        captured: dict[str, object] = {}

        def fake_collect(_runtime, **kwargs):
            captured.update(kwargs)
            return {"summary": "ok"}

        with patch("companion_v01.model_runtime.calls.api.collect_memcore_json", side_effect=fake_collect):
            runtime.call_memcore_json(
                system_prompt="system",
                user_prompt="user",
                fallback={"summary": ""},
                chat_model_override="session-pro",
            )

        self.assertIs(captured["bundle"], runtime.memcore_summary)
        self.assertEqual(captured["payload"]["timeout"], 30.0)

    def test_two_runtime_instances_build_clients_from_their_own_settings(self) -> None:
        settings_a = BotSettingsView(
            aux_api_key="aux-a",
            aux_base_url="https://aux-a.example/v1",
            aux_model_name="aux-a-model",
            aux_api_protocol="openai",
            chat_api_key="chat-a",
            chat_base_url="https://chat-a.example/v1",
            chat_model_name="chat-a-model",
            chat_api_protocol="responses",
        )
        settings_b = BotSettingsView(
            aux_api_key="aux-b",
            aux_base_url="https://aux-b.example/v1",
            aux_model_name="aux-b-model",
            aux_api_protocol="anthropic",
            chat_api_key="chat-b",
            chat_base_url="https://chat-b.example/v1",
            chat_model_name="chat-b-model",
            chat_api_protocol="openai",
        )
        calls: list[dict[str, object]] = []

        def fake_build_llm_client(**kwargs: object) -> SimpleNamespace:
            calls.append(dict(kwargs))
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace()))

        with tempfile.TemporaryDirectory() as temp_dir:
            with patch("companion_v01.model_runtime.runtime.build_llm_client", side_effect=fake_build_llm_client):
                runtime_a = LLMRuntime(
                    settings=settings_a,
                    log_dir=Path(temp_dir) / "a",
                    instance_id="bot-a",
                    config_module=SimpleNamespace(),
                )
                runtime_b = LLMRuntime(
                    settings=settings_b,
                    log_dir=Path(temp_dir) / "b",
                    instance_id="bot-b",
                    config_module=SimpleNamespace(),
                )

        self.assertEqual(
            [(call["api_key"], call["base_url"], call["protocol"]) for call in calls],
            [
                ("aux-a", "https://aux-a.example/v1", "openai"),
                ("chat-a", "https://chat-a.example/v1", "responses"),
                ("aux-b", "https://aux-b.example/v1", "anthropic"),
                ("chat-b", "https://chat-b.example/v1", "openai"),
            ],
        )
        self.assertEqual(runtime_a.chat.model, "chat-a-model")
        self.assertEqual(runtime_b.chat.model, "chat-b-model")
        self.assertEqual(runtime_a.aux.model, "aux-a-model")
        self.assertEqual(runtime_b.aux.model, "aux-b-model")

    def test_chat_request_timeout_flows_from_config_model_service_and_overlay_to_chat_bundle(self) -> None:
        from companion_v01.configuration.models.contracts import DEFAULT_TIMEOUT_SECONDS, ModelServiceSettings
        from companion_v01.configuration.models.mapping import (
            apply_model_service_settings,
            effective_settings_from_config,
            effective_settings_from_runtime_settings,
        )

        self.assertEqual(DEFAULT_TIMEOUT_SECONDS, 300)
        self.assertEqual(BotSettingsView().chat_request_timeout, 300.0)

        cfg = SimpleNamespace(
            CHAT_API_KEY="k",
            CHAT_BASE_URL="https://chat.example/v1",
            CHAT_MODEL_NAME="gemini-4-neon-xhigh",
            CHAT_API_PROTOCOL="openai",
            LLM_CHAT_REQUEST_TIMEOUT=420.0,
            VISION_REQUEST_TIMEOUT=60.0,
        )
        from_cfg = BotSettingsView.from_config(cfg)
        self.assertEqual(from_cfg.chat_request_timeout, 420.0)
        self.assertEqual(from_cfg.public_snapshot()["chat"]["request_timeout"], 420.0)
        self.assertEqual(effective_settings_from_config(cfg).timeout_seconds, 420)
        self.assertEqual(effective_settings_from_runtime_settings(from_cfg).timeout_seconds, 420)

        model_settings = ModelServiceSettings(
            provider_id="openai_compatible",
            protocol="openai",
            base_url="https://chat.example/v1",
            api_key="k",
            chat_model="gemini-4-neon-xhigh",
            timeout_seconds=600,
        )
        with_model = from_cfg.with_model_service(model_settings)
        self.assertEqual(with_model.chat_request_timeout, 600.0)
        self.assertEqual(effective_settings_from_runtime_settings(with_model).timeout_seconds, 600)

        overlaid = with_model.overlay({"chat_request_timeout": 240})
        self.assertEqual(overlaid.chat_request_timeout, 240.0)

        target_cfg = SimpleNamespace()
        apply_model_service_settings(target_cfg, model_settings)
        self.assertEqual(target_cfg.LLM_CHAT_REQUEST_TIMEOUT, 600.0)

        calls: list[dict[str, object]] = []

        def fake_build_llm_client(**kwargs: object) -> SimpleNamespace:
            calls.append(dict(kwargs))
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace()))

        with tempfile.TemporaryDirectory() as temp_dir:
            with patch("companion_v01.model_runtime.runtime.build_llm_client", side_effect=fake_build_llm_client):
                LLMRuntime(
                    settings=with_model,
                    log_dir=Path(temp_dir),
                    instance_id="timeout-test",
                    config_module=SimpleNamespace(),
                )

        chat_call = next(call for call in calls if call["base_url"] == "https://chat.example/v1" and call["timeout"] == 600.0)
        self.assertEqual(chat_call["timeout"], 600.0)


class VisionSettingsIsolationTests(unittest.TestCase):
    def test_two_vision_services_build_clients_from_their_own_settings(self) -> None:
        settings_a = BotSettingsView(
            vision_api_key="vision-a",
            vision_base_url="https://vision-a.example/v1",
            vision_model_name="vision-a-model",
            vision_api_protocol="responses",
        )
        settings_b = BotSettingsView(
            vision_api_key="vision-b",
            vision_base_url="https://vision-b.example/v1",
            vision_model_name="vision-b-model",
            vision_api_protocol="openai",
        )
        calls: list[dict[str, object]] = []

        def fake_build_llm_client(**kwargs: object) -> SimpleNamespace:
            calls.append(dict(kwargs))
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace()))

        with tempfile.TemporaryDirectory() as temp_dir:
            with patch("companion_v01.vision.client.build_llm_client", side_effect=fake_build_llm_client):
                service_a = VisionObservationService(
                    Path(temp_dir) / "a",
                    store=MemoryStore(Path(temp_dir) / "db-a"),
                    settings=settings_a,
                )
                service_b = VisionObservationService(
                    Path(temp_dir) / "b",
                    store=MemoryStore(Path(temp_dir) / "db-b"),
                    settings=settings_b,
                )

        self.assertEqual(
            calls,
            [
                {
                    "api_key": "vision-a",
                    "base_url": "https://vision-a.example/v1",
                    "protocol": "responses",
                    "timeout": 60.0,
                    "max_retries": 0,
                },
                {
                    "api_key": "vision-b",
                    "base_url": "https://vision-b.example/v1",
                    "protocol": "openai",
                    "timeout": 60.0,
                    "max_retries": 0,
                },
            ],
        )
        self.assertIsNotNone(service_a._client)
        self.assertIsNotNone(service_b._client)


if __name__ == "__main__":
    unittest.main()
