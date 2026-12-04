"""Authenticated Skill catalog reads over the real workbench scope and registry."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock

from companion_v01.channels.modes import ModeProfileRegistry
from companion_v01.prompts.domains import DomainProfileRegistry
from companion_v01.prompts.profiles import PromptProfileRegistry
from companion_v01.skills.registry import SkillRegistry
from companion_v01.tools.exposure.models import CapabilitySelection
from tests import test_workbench_sessions as fixtures


class WorkbenchSkillCatalogTests(IsolatedAsyncioTestCase):
    asyncTearDown = fixtures.WorkbenchSessionTests.asyncTearDown
    get = fixtures.WorkbenchSessionTests.get
    post = fixtures.WorkbenchSessionTests.post

    async def asyncSetUp(self):
        await fixtures.WorkbenchSessionTests.asyncSetUp(self)
        self.registry = SkillRegistry(bundled_root=self.root / "bundled", managed_root=self.root / "managed",
                                      execution_workspace_root=self.root / "workspace")
        self.engine._get_skill_registry = Mock(return_value=self.registry)
        client = ModeProfileRegistry().resolve_from_payload({"client_mode": "desktop_pet"})
        self.engine._resolve_client_protocol_context = Mock(return_value=client)
        self.engine._get_prompt_profile_registry = Mock(return_value=PromptProfileRegistry())
        self.catalog = SimpleNamespace(capability_ids=("run_command",), discovery_tool_ids=("capability_load",))
        self.selection = CapabilitySelection(tool_names=("run_command", "capability_load"), light_hints=(), module_names=(),
            resolved_handlers={"run_command": object(), "capability_load": object()}, capability_catalog=self.catalog)
        self.engine._resolve_capability_selection = Mock(return_value=self.selection)

    def package(self, name, *, tool="", root=None):
        path = (root or self.registry.bundled_root) / name / "SKILL.md"
        path.parent.mkdir(parents=True)
        dependencies = f"metadata:\n  required_tools:\n    - {tool}\n" if tool else ""
        path.write_text(f"---\nname: {name}\ndescription: Fixture {name}\n{dependencies}---\nPRIVATE BODY\n", encoding="utf-8")
        return path

    async def test_role_catalog_is_filtered_stable_and_read_only(self):
        self.package("zeta", tool="run_command")
        self.package("alpha")
        self.package("not-admitted", tool="browser_page")
        self.engine.owner_private_policy = SimpleNamespace(resolve=Mock(return_value=SimpleNamespace(
            memory_identity=("private-profile", "private-session"))))
        response = await self.get("/skills", client_mode="qq_text", domain_profile="ignored")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        result = response.json()
        self.assertEqual(set(result), {"ok", "status", "skills"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "ready")
        self.assertEqual([entry["name"] for entry in result["skills"]], ["alpha", "zeta"])
        for entry in result["skills"]:
            self.assertEqual(set(entry), {"name", "description", "source", "revision"})
            self.assertEqual(entry["source"], "bundled")
            self.assertRegex(entry["revision"], r"^[0-9a-f]{16}$")
        self.assertNotIn("PRIVATE BODY", response.text)
        self.assertEqual((await self.get("/skills")).json(), result)
        self.engine._resolve_client_protocol_context.assert_called_with({"client_mode": "desktop_pet"})
        self.engine._resolve_capability_selection.assert_called_with(
            client_context=self.engine._resolve_client_protocol_context.return_value,
            profile_user_id="private-profile", session_id="private-session", character_pack_id="cecilia",
            authorization_profile_user_id="owner", domain_profile_id=DomainProfileRegistry().get("").id, intent_text="",
            prompt_skill_sample=None,
        )
        self.assertIsNone(self.engine.store.get_session(self.scope.profile, self.scope.session))
        self.assertEqual(self.engine.inputs, [])
        self.assertEqual(self.engine.llm.requests, [])

    async def test_agent_uses_parent_tool_scope_and_cannot_cross_session(self):
        self.package("alpha")
        created = await self.post("/sessions", name="Catalog fixture", request_id="catalog-fixture")
        agent = created.json()["agent_id"]
        self.engine.owner_private_policy = SimpleNamespace(resolve=Mock(side_effect=AssertionError("not agent tool scope")))
        self.assertEqual((await self.get("/skills", agent_id=agent)).json()["skills"][0]["name"], "alpha")
        self.engine._resolve_capability_selection.assert_called_once_with(
            client_context=self.engine._resolve_client_protocol_context.return_value,
            profile_user_id="owner", session_id="desktop", character_pack_id="cecilia",
            authorization_profile_user_id="owner", domain_profile_id=DomainProfileRegistry().get("").id, intent_text="",
            prompt_skill_sample=None,
        )
        for changes in ({"user_id": "other-session"}, {"real_user_id": "other-owner"},
                        {"character_pack_id": "other-character"}, {"agent_id": "unknown"}):
            response = await self.get("/skills", **{"agent_id": agent, **changes})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["detail"], "subagent_not_found")
        self.assertEqual(self.engine._resolve_capability_selection.call_count, 1)

    async def test_authentication_and_role_character_binding(self):
        path = "/api/bots/one/workbench/skills"
        anonymous = await self.client.get(path, params=self.identity)
        self.assertIn(anonymous.status_code, (401, 403))
        self.assertEqual((await self.client.get(path, params=self.identity, headers={
            "x-akane-desktop-chat-token": "invalid"})).status_code, 401)
        self.assertEqual((await self.client.post(path, json=self.identity, headers=self.headers)).status_code, 405)
        self.engine.store.ensure_session(profile_user_id=self.scope.profile, session_id=self.scope.session,
                                         character_pack_id="different")
        mismatch = await self.get("/skills")
        self.assertEqual(mismatch.status_code, 400)
        self.assertEqual(mismatch.json()["detail"], "session_character_mismatch")
        self.engine._resolve_capability_selection.assert_not_called()

    async def test_diagnostics_and_failed_or_disallowed_directory(self):
        self.assertEqual((await self.get("/skills")).json(), {"ok": True, "status": "ready", "skills": []})
        self.package("alpha")
        broken = self.package("broken")
        broken.write_text("not a package", encoding="utf-8")
        response = await self.get("/skills")
        self.assertEqual(response.json()["status"], "degraded")
        self.assertEqual([entry["name"] for entry in response.json()["skills"]], ["alpha"])
        self.assertNotIn("broken", response.text)

        self.engine._resolve_capability_selection.return_value = replace(self.selection,
            execution_allowlist=frozenset({"capability_load", "run_command"}))
        self.assertEqual((await self.get("/skills")).json(), {"ok": True, "status": "ready", "skills": []})
        self.engine._resolve_capability_selection.return_value = self.selection
        self.engine._get_skill_registry.side_effect = RuntimeError("SECRET FILE PATH")
        with self.assertLogs("companion_v01.channels.desktop.workbench.skills", level="WARNING") as logs:
            unavailable = (await self.get("/skills")).json()
        self.assertEqual(unavailable, {"ok": True, "status": "unavailable", "skills": []})
        self.assertNotIn("SECRET FILE PATH", str(logs.output))
