"""Only working agents discard resource manifests before prompt assembly."""
from dataclasses import replace
import unittest
from unittest.mock import Mock, sentinel

from companion_v01.agent.contracts import AgentSessionConfig, AgentSessionScope
from companion_v01.prompts.context.environment import ContextEnvironmentMixin, resolve_environment
from companion_v01.prompts.contracts import ContextRequest


class _Engine(ContextEnvironmentMixin):
    pass


class PromptEnvironmentManifestTests(unittest.TestCase):
    def setUp(self):
        self.engine = _Engine()
        self.engine.resource_manifest = Mock()
        self.override = Mock()

    def request(self, mode, **kwargs):
        return ContextRequest(
            session_id="fixture-session", user_message="fixture", recent_raw=[], confirmed_snippets=[],
            now_ts=1700000000, profile_user_id="fixture-user",
            client_context=self.engine._resolve_client_protocol_context({"client_mode": mode}), **kwargs,
        )

    def test_working_agent_never_refreshes_either_manifest(self):
        self.engine.resource_manifest.refresh.side_effect = AssertionError("unused default resource refresh")
        self.override.refresh.side_effect = AssertionError("unused explicit resource refresh")
        agent = AgentSessionConfig(
            AgentSessionScope("agent", "fixture-agent", "fixture-user", "fixture-session", "fixture"),
            None, None, "agent persona",
        )
        for mode in ("desktop_pet", "qq_text"):
            for manifest in (None, self.override):
                with self.subTest(mode=mode, override=manifest is not None):
                    request = self.request(mode, resource_manifest=manifest,
                                           request_projection_state={"_agent_config": agent})
                    environment = resolve_environment(self.engine, request)
                    self.assertIsNone(environment.resource_manifest)
                    self.assertIsNone(environment.manifest)
                    self.assertFalse(environment.character_pack_persona_enabled)
                    self.assertEqual(environment.prompt_profile.system_prompt_override, "agent persona")
        self.engine.resource_manifest.refresh.assert_not_called()
        self.override.refresh.assert_not_called()

    def test_role_refreshes_fresh_defaults_or_explicit_override_without_qq_fallback(self):
        self.engine.resource_manifest.refresh.side_effect = [sentinel.generation1, sentinel.generation2]
        self.override.refresh.return_value = sentinel.override_contents
        desktop = self.request("desktop_pet")
        for expected in (sentinel.generation1, sentinel.generation2):
            result = resolve_environment(self.engine, desktop)
            self.assertIs(result.resource_manifest, self.engine.resource_manifest)
            self.assertIs(result.manifest, expected)
        for request in (desktop, self.request("qq_text")):
            result = resolve_environment(self.engine, replace(request, resource_manifest=self.override))
            self.assertIs(result.resource_manifest, self.override)
            self.assertIs(result.manifest, sentinel.override_contents)
        qq_default = resolve_environment(self.engine, self.request("qq_text"))
        self.assertIsNone(qq_default.resource_manifest)
        self.assertIsNone(qq_default.manifest)
        self.assertEqual(self.engine.resource_manifest.refresh.call_count, 2)
        self.assertEqual(self.override.refresh.call_count, 2)
