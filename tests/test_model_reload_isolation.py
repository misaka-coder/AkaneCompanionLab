"""Reload settings during a real SDK response without cancelling unrelated routes."""
from dataclasses import replace
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import httpx

from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.model_runtime.cooldown import RouteCooldownCoordinator, registration_for
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.agent.subagents.model_route import resolve_subagent_route
from tests.test_model_retry_budget import response_payload, sdk, summary_stream_response
from tests.test_stream_final_nonstream_fallback import exhaust_generator_return


class ModelReloadIsolationTests(unittest.TestCase):
    def run_reload_during_response(self, change, *, stream=False, independent=False):
        settings = BotSettingsView(
            aux_api_key="fixture", aux_base_url="http://127.0.0.1:1/v1", aux_api_protocol="openai",
            chat_api_key="fixture", chat_base_url="http://127.0.0.1:1/v1", chat_api_protocol="openai",
            chat_model_name="test-model", vision_enabled=False,
        )
        calls = []
        holder = {}
        if independent:
            settings = replace(settings, subagent=SimpleNamespace(
                mode="independent", model="child-model", api_key="child-fixture",
                base_url="http://127.0.0.1:1/v1", protocol="openai", timeout_seconds=120,
            ))

        def response(request):
            calls.append(request)
            holder["runtime"].reload_from_config(settings=replace(settings, **change))
            if independent:
                holder["runtime"].reload_from_config(settings=replace(settings, **change))
            if stream:
                return summary_stream_response(response_payload()["choices"][0]["message"]["content"])
            return httpx.Response(200, json=response_payload())

        def build(**kwargs):
            client = sdk(self, response)
            client.api_key = kwargs["api_key"]
            client.base_url = kwargs["base_url"]
            return client

        with tempfile.TemporaryDirectory() as log_dir, patch.object(LLMRuntime, "_build_llm_client", side_effect=build):
            runtime = LLMRuntime(settings=settings, config_module=SimpleNamespace(), log_dir=log_dir,
                                 route_coordinator=RouteCooldownCoordinator())
            holder["runtime"] = runtime
            original = (resolve_subagent_route(SimpleNamespace(llm=runtime)).target.bundle
                        if independent else runtime.chat)
            arguments = dict(
                bundle=original, system_prompt="s", user_prompt="u", fallback={"failed": True},
                temperature=0.2, prompt_cache_key="",
            )
            if stream:
                _, completed = exhaust_generator_return(runtime._stream_chat_json(
                    **arguments,
                ))
                self.assertFalse(completed.error)
                result = completed.parsed
            else:
                result = runtime._call_json(**arguments)
            if independent and "subagent" not in change:
                future = resolve_subagent_route(SimpleNamespace(llm=runtime)).target.bundle
                self.assertIs(registration_for(original).service, registration_for(future).service)
        self.assertEqual(len(calls), 1)
        return runtime, original, result

    def test_image_configuration_does_not_interrupt_chat_response(self):
        runtime, original, result = self.run_reload_during_response({
            "image_generation_enabled": True, "image_generation_api_key": "image-fixture",
            "image_generation_base_url": "https://images.example.invalid/v1",
            "image_generation_model": "image-model",
        })
        self.assertEqual(result["speech"], "A safe answer.")
        self.assertTrue(registration_for(original).current())
        self.assertIs(registration_for(original).scope, runtime._route_scope)

        from companion_v01.model_runtime.cooldown import retire_runtime
        retire_runtime(runtime)
        self.assertFalse(registration_for(original).current())
        self.assertEqual(runtime.settings.image_generation_model, "image-model")

    def test_identical_save_does_not_interrupt_chat_response(self):
        _, original, result = self.run_reload_during_response({})
        self.assertEqual(result["speech"], "A safe answer.")
        self.assertTrue(registration_for(original).current())

    def test_image_edit_during_stream_preserves_complete_answer(self):
        _, _, result = self.run_reload_during_response({"image_generation_enabled": True}, stream=True)
        self.assertEqual(result["speech"], "A safe answer.")

    def test_repeated_image_saves_preserve_frozen_independent_child(self):
        runtime, original, result = self.run_reload_during_response(
            {"image_generation_enabled": True}, independent=True,
        )
        self.assertEqual(result["speech"], "A safe answer.")
        self.assertTrue(registration_for(original).current())
        self.assertIs(registration_for(original).scope, runtime._route_scope)
        from companion_v01.model_runtime.cooldown import retire_runtime
        retire_runtime(runtime)
        self.assertFalse(registration_for(original).current())

    def test_changed_chat_credential_still_invalidates_old_response(self):
        _, original, result = self.run_reload_during_response({"chat_api_key": "rotated-fixture"})
        self.assertEqual(result, {"failed": True})
        self.assertFalse(registration_for(original).current())

    def test_changed_chat_model_still_invalidates_old_response(self):
        _, original, result = self.run_reload_during_response({"chat_model_name": "new-model"})
        self.assertEqual(result, {"failed": True})
        self.assertFalse(registration_for(original).current())


if __name__ == "__main__":
    unittest.main()
