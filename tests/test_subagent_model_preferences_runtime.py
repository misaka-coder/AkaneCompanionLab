"""Model-id overrides select no new service and never mutate shared bundles."""
from dataclasses import replace
from types import SimpleNamespace as NS
import unittest

from companion_v01.agent.subagents.model_route import resolve_subagent_route, model_route_fingerprint
from companion_v01.agent.subagents.recovery import RouteReferenceRegistry
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.model_runtime.contracts import ModelBundle, ModelExecutionTarget


class RouteRuntime:
    def __init__(self, mode):
        self.client = NS(base_url="http://chat.invalid/v1", _akane_protocol="openai", api_key="fixture")
        self.chat = ModelBundle(self.client, "default-chat")
        self.vision = ModelBundle(NS(base_url="http://vision.invalid/v1", _akane_protocol="openai"), "default-vision")
        self.settings = BotSettingsView(subagent=NS(mode=mode, model="default-child", api_key="fixture",
            base_url="http://child.invalid/v1", protocol="openai", timeout_seconds=120),
            chat_api_key="fixture", chat_base_url="http://chat.invalid/v1", chat_api_protocol="openai")
    def _settings_view(self):
        return self.settings
    def _configured_reasoning_effort(self, bundle):
        return "low"
    def _route_client(self, **kwargs):
        return NS(base_url=kwargs["base_url"], api_key=kwargs["api_key"], _akane_protocol=kwargs["protocol"])
    def resolve_turn_execution_target(self, *, has_real_images, chat_model_override=""):
        bundle = self.vision if has_real_images else ModelBundle(self.chat.client, chat_model_override or self.chat.model)
        return ModelExecutionTarget("vision" if has_real_images else "chat", bundle, bundle.model, "fixture")


class SubagentModelPreferencesRuntimeTests(unittest.TestCase):
    def test_three_modes_freeze_selected_model_after_default_changes(self):
        for mode in ("inherit", "shared_service", "independent"):
            with self.subTest(mode=mode):
                llm = RouteRuntime(mode)
                engine = NS(llm=llm)
                route = resolve_subagent_route(engine, model_override="selected")
                registry = RouteReferenceRegistry()
                ref = registry.capture(route)["route_ref"]
                llm.settings = replace(llm.settings, subagent=NS(**{**vars(llm.settings.subagent), "model": "changed"}))
                llm.chat = ModelBundle(llm.chat.client, "changed-chat")
                restored = resolve_subagent_route(engine, frozen_model="selected")
                self.assertEqual(restored.target.model, "selected")
                self.assertEqual(model_route_fingerprint(restored.target), model_route_fingerprint(route.target))
                self.assertTrue(registry.capture(restored, expected=ref)["ok"])
                self.assertEqual(registry.request_snapshot(ref)["model"], "selected")
                snapshot = registry.request_snapshot(ref)
                self.assertEqual(set(snapshot), {"model", "reasoning_effort", "execution_context"})
                self.assertEqual(set(snapshot["execution_context"]), {"model_role", "route_fingerprint",
                    "route_mode", "thinking_mode", "max_output_tokens", "request_timeout"})
                self.assertTrue(all(type(value) is str for value in snapshot["execution_context"].values()))
                self.assertNotIn("http://", str(snapshot))
                self.assertNotIn("api_key", str(snapshot))
                snapshot["execution_context"]["route_mode"] = "tampered"
                self.assertEqual(registry.request_snapshot(ref)["execution_context"]["route_mode"], mode)
                self.assertIsNone(RouteReferenceRegistry().request_snapshot(ref))

    def test_explicit_inherit_uses_chat_but_frozen_vision_preserves_service(self):
        engine = NS(llm=RouteRuntime("inherit"))
        parent = engine.llm.resolve_turn_execution_target(has_real_images=True)
        self.assertIs(resolve_subagent_route(engine, parent_target=parent).target, parent)
        selected = resolve_subagent_route(engine, parent_target=parent, model_override="selected")
        self.assertEqual(selected.target.role, "chat")
        self.assertIs(selected.target.bundle.client, engine.llm.chat.client)
        self.assertEqual(engine.llm.chat.model, "default-chat")
        restored = resolve_subagent_route(engine, inherited_role="vision", frozen_model="old-vision")
        self.assertEqual(restored.target.role, "vision")
        self.assertIs(restored.target.bundle.client, parent.bundle.client)
        self.assertEqual(restored.target.bundle.model, "old-vision")
        self.assertEqual(parent.bundle.model, "default-vision")

    def test_service_and_mode_changes_still_fail_identity_validation(self):
        engine = NS(llm=RouteRuntime("independent"))
        route = resolve_subagent_route(engine, model_override="selected")
        registry = RouteReferenceRegistry()
        ref = registry.capture(route)["route_ref"]
        engine.llm.settings = replace(engine.llm.settings,
            subagent=NS(**{**vars(engine.llm.settings.subagent), "base_url": "http://changed.invalid/v1"}))
        changed = resolve_subagent_route(engine, frozen_model="selected")
        self.assertNotEqual(model_route_fingerprint(changed.target), model_route_fingerprint(route.target))
        self.assertEqual(registry.capture(changed, expected=ref)["reason"], "model_route_changed")


if __name__ == "__main__":
    unittest.main()
