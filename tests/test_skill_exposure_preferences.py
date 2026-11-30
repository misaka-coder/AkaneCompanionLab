"""Behavior tests for Skill three-mode exposure preferences and initial prompt projection."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from capcore import CapabilityToolSpec

from companion_v01.capabilities.configuration.storage import tool_exposure_config
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.skills.registry import SkillRegistry
from companion_v01.tools.contracts import BaseToolHandler, ToolExecutionResult
from companion_v01.tools.exposure.discovery import build_capability_discovery_handlers
from companion_v01.tools.exposure.models import CapabilitySelection
from companion_v01.tools.exposure.preferences import read_initial_preferences
from companion_v01.tools.exposure.service import read_exposure_state, save_exposure_state
from companion_v01.tools.exposure.session_preferences import (
    bind_cabinet_handler,
    read_session_preferences,
    session_revision,
    update_session_preferences,
)
from companion_v01.tools.exposure.skill_preferences import (
    DEFAULT_SKILL_EXPOSURE_MODE,
    extract_skill_exposure_modes,
    normalize_capability_preference_id,
    normalize_skill_capability_id,
    project_resident_skills,
    read_skill_session_preferences,
    update_skill_session_preferences,
)


def _write_skill(
    root: Path,
    name: str,
    *,
    description: str,
    body: str,
    required_tools: list[str] | None = None,
) -> None:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    req_block = ""
    if required_tools:
        req_lines = "\n".join(f"    - {item}" for item in required_tools)
        req_block = f"metadata:\n  required_tools:\n{req_lines}\n"
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n{req_block}---\n{body}\n",
        encoding="utf-8",
    )


class _DummyToolHandler(BaseToolHandler):
    def __init__(self, tool_id: str, description: str, *, required_skills: tuple[str, ...] = ()) -> None:
        self.tool_type = tool_id
        self.required_skills = required_skills
        self._spec = CapabilityToolSpec(
            capability_id=tool_id,
            display_name=tool_id,
            description=description,
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {"text": {"type": "string"}},
                "required": [],
            },
            output_schema={"type": "object"},
            risk="low",
            confirm="never",
            effects=(),
            visible_in=("desktop",),
        )

    def tool_spec(self):
        return self._spec

    def normalize_call(self, call):
        return dict(call)

    def execute(self, *, call, context):
        del call, context
        return ToolExecutionResult(tool_type=self.tool_type, followup_context="ok")


def _build_catalog(handlers: dict[str, _DummyToolHandler]):
    _, catalog = build_capability_discovery_handlers(handlers, profile_user_id="owner", session_id="desktop-main")
    return catalog


class SkillExposurePreferencesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.bundled = self.root / "bundled"
        self.managed = self.root / "managed"
        self.bundled.mkdir()
        self.managed.mkdir()
        self.coords = {
            "profile_user_id": "owner",
            "session_id": "desktop-main",
            "character_pack_id": "cecilia",
        }
        self.store_args = {
            "base_dir": self.root,
            "profile_user_id": "owner",
            "memory_coordinates": self.coords,
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_engine(self, registry: SkillRegistry) -> AkaneMemoryEngine:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine._skill_registry = registry
        engine._get_skill_registry = lambda: registry
        return engine

    def test_normalization_and_alias_canonicalization(self) -> None:
        self.assertEqual(normalize_skill_capability_id("skill:my-skill"), "skill:my-skill")
        self.assertEqual(normalize_skill_capability_id("my-skill", allow_bare=True), "skill:my-skill")
        with self.assertRaises(ValueError):
            normalize_skill_capability_id("my-skill", allow_bare=False)
        with self.assertRaises(ValueError):
            normalize_skill_capability_id("skill:Invalid_Name")
        with self.assertRaises(ValueError):
            normalize_skill_capability_id("tool:run_command")

        self.assertEqual(normalize_capability_preference_id("exec_run"), "run_command")
        self.assertEqual(normalize_capability_preference_id("tool:exec_run"), "run_command")
        self.assertEqual(normalize_capability_preference_id("skill:alpha-1"), "skill:alpha-1")
        self.assertEqual(normalize_capability_preference_id("alpha-1", target_kind="skill"), "skill:alpha-1")
        with self.assertRaises(ValueError):
            normalize_capability_preference_id("skill:alpha-1", target_kind="tool")
        with self.assertRaises(ValueError):
            normalize_capability_preference_id("tool:run_command", target_kind="skill")
        self.assertEqual(
            extract_skill_exposure_modes(
                {
                    "skill:alpha": "resident",
                    "skill:beta": "catalog_only",
                    "skill:bad_mode": "always",
                    "skill:INVALID": "resident",
                    "run_command": "resident",
                }
            ),
            {"skill:alpha": "resident", "skill:beta": "catalog_only"},
        )

    def test_shared_cas_revision_and_isolated_resets(self) -> None:
        tool_res = update_session_preferences(
            **self.store_args,
            action="set",
            capability_ids=["exec_run"],
            mode="resident",
            target_kind="tool",
        )
        self.assertTrue(tool_res["ok"])
        self.assertEqual(tool_res["overrides"], {"run_command": "resident"})
        rev1 = tool_res["revision"]

        stale = update_skill_session_preferences(
            **self.store_args,
            action="set",
            skill_ids=["alpha"],
            mode="catalog_only",
            expected_revision="stale-rev",
        )
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["reason"], "tool_exposure_revision_conflict")

        skill_res = update_skill_session_preferences(
            **self.store_args,
            action="set",
            skill_ids=["alpha", "skill:beta"],
            mode="resident",
            expected_revision=rev1,
        )
        self.assertTrue(skill_res["ok"])
        rev2 = skill_res["revision"]
        self.assertNotEqual(rev2, rev1)
        self.assertEqual(
            read_session_preferences(**self.store_args),
            {"run_command": "resident", "skill:alpha": "resident", "skill:beta": "resident"},
        )
        self.assertEqual(
            read_skill_session_preferences(**self.store_args),
            {"skill:alpha": "resident", "skill:beta": "resident"},
        )

        # Control-center read keeps shared revision while exposing only tool overrides in toolModes.
        cc_catalog = _build_catalog({"run_command": _DummyToolHandler("run_command", "Run command")})
        cc_selection = CapabilitySelection(
            light_hints=(),
            tool_names=("run_command",),
            module_names=(),
            schema_tool_names=("run_command",),
            resolved_handlers={},
            capability_catalog=cc_catalog,
            exposure_preferences=read_initial_preferences(base_dir=self.root, profile_user_id="owner"),
        )
        cc_engine = SimpleNamespace(
            _resolve_client_protocol_context=lambda payload: SimpleNamespace(effective_mode=SimpleNamespace(value="desktop_pet")),
            _resolve_capability_selection=lambda **_: cc_selection,
            memcore_manager=None,
        )
        state = read_exposure_state(
            cc_engine,
            base_dir=self.root,
            profile_user_id="owner",
            session_id=self.coords["session_id"],
            character_pack_id=self.coords["character_pack_id"],
        )
        self.assertTrue(state["ok"])
        self.assertEqual(state["preferences"]["revision"], rev2)
        self.assertEqual(state["preferences"]["toolModes"], {"run_command": "resident"})

        # Tool no-ID reset preserves skill overrides.
        reset_tools = save_exposure_state(
            cc_engine,
            base_dir=self.root,
            profile_user_id="owner",
            session_id=self.coords["session_id"],
            character_pack_id=self.coords["character_pack_id"],
            payload={"action": "reset", "revision": rev2},
        )
        self.assertTrue(reset_tools["ok"])
        self.assertEqual(
            read_session_preferences(**self.store_args),
            {"skill:alpha": "resident", "skill:beta": "resident"},
        )

        # Restore a tool override, then reset only skills.
        re_tool = update_session_preferences(
            **self.store_args,
            action="set",
            capability_ids=["run_command"],
            mode="catalog_only",
            target_kind="tool",
        )
        reset_skills = update_skill_session_preferences(
            **self.store_args,
            action="reset",
            expected_revision=re_tool["revision"],
        )
        self.assertTrue(reset_skills["ok"])
        self.assertEqual(read_session_preferences(**self.store_args), {"run_command": "catalog_only"})

        # Unified reset clears both tools and skills.
        update_skill_session_preferences(
            **self.store_args,
            action="set",
            skill_ids=["skill:alpha"],
            mode="catalog_only",
        )
        reset_all = update_session_preferences(
            **self.store_args,
            action="reset",
        )
        self.assertTrue(reset_all["ok"])
        self.assertEqual(read_session_preferences(**self.store_args), {})

    def test_malformed_saved_skill_key_is_rejected_explicitly(self) -> None:
        update_skill_session_preferences(
            **self.store_args,
            action="set",
            skill_ids=["alpha"],
            mode="resident",
        )

        def corrupt(section):
            key = next(iter(section["sessionSelections"]))
            section["sessionSelections"][key]["skill:BAD NAME"] = "resident"
            return {"ok": True}

        tool_exposure_config(base_dir=self.root, profile_user_id="owner", update=corrupt)
        with self.assertRaises(ValueError) as ctx:
            read_session_preferences(**self.store_args)
        self.assertEqual(str(ctx.exception), "tool_exposure_session_config_invalid")

    def test_list_discoverable_skills_and_prompt_catalog_projection(self) -> None:
        _write_skill(self.bundled, "alpha", description="Alpha skill", body="Alpha instructions")
        _write_skill(
            self.bundled,
            "beta",
            description="Beta skill",
            body="Beta instructions",
            required_tools=["exec_run"],
        )
        _write_skill(
            self.bundled,
            "gamma",
            description="Gamma skill",
            body="Gamma instructions",
            required_tools=["missing_tool"],
        )
        registry = SkillRegistry(
            bundled_root=self.bundled,
            managed_root=self.managed,
            execution_workspace_root=self.root,
        )

        modes = {"skill:alpha": "catalog_only", "skill:beta": "resident"}
        discoverable = registry.list_discoverable_skills(
            available_tool_names={"load_skill", "run_command"},
            exposure_modes=modes,
        )
        self.assertEqual([item["capability_id"] for item in discoverable], ["skill:alpha", "skill:beta"])
        self.assertEqual(discoverable[0]["mode"], "catalog_only")
        self.assertEqual(discoverable[1]["mode"], "resident")
        self.assertEqual(discoverable[1]["required_tools"], ["exec_run"])
        self.assertEqual(
            set(discoverable[0].keys()),
            {"capability_id", "name", "display_name", "description", "source", "revision", "required_tools", "mode"},
        )

        # Default mode when exposure_modes omitted is on_demand.
        defaults = registry.list_discoverable_skills(available_tool_names={"load_skill", "run_command"})
        self.assertTrue(all(item["mode"] == DEFAULT_SKILL_EXPOSURE_MODE for item in defaults))

        projection = registry.prompt_catalog_projection(
            available_tool_names={"load_skill", "run_command"},
            exposure_modes=modes,
        )
        self.assertNotIn("- skill:alpha：", projection["text"])
        self.assertNotIn("- skill:beta：", projection["text"])
        self.assertIn("capability_load", projection["text"])
        self.assertIn("当前没有按需展示的 Skill", projection["text"])
        self.assertEqual(projection["entries"]["alpha"], {"mode": "catalog_only"})
        self.assertEqual(projection["entries"]["beta"]["mode"], "resident")

    def test_resident_projection_requires_full_closure_and_fails_closed(self) -> None:
        _write_skill(
            self.bundled,
            "root-skill",
            description="Root resident skill",
            body="ROOT_SECRET_BODY",
            required_tools=["tool.dep"],
        )
        _write_skill(
            self.bundled,
            "nested-skill",
            description="Nested skill",
            body="NESTED_SECRET_BODY",
            required_tools=["tool.leaf"],
        )
        _write_skill(
            self.bundled,
            "on-demand-skill",
            description="Visible on-demand skill",
            body="ONDEMAND_BODY",
        )
        _write_skill(
            self.bundled,
            "hidden-skill",
            description="Hidden catalog skill",
            body="HIDDEN_BODY",
        )
        registry = SkillRegistry(
            bundled_root=self.bundled,
            managed_root=self.managed,
            execution_workspace_root=self.root,
        )
        catalog = _build_catalog(
            {
                "load_skill": _DummyToolHandler("load_skill", "Load skill"),
                "tool.dep": _DummyToolHandler("tool.dep", "Dep tool", required_skills=("nested-skill",)),
                "tool.leaf": _DummyToolHandler("tool.leaf", "Leaf tool"),
            }
        )
        modes = {
            "skill:root-skill": "resident",
            "skill:hidden-skill": "catalog_only",
        }

        # Complete closure succeeds and includes transitive tool + skill bodies.
        ok = project_resident_skills(
            skill_registry=registry,
            catalog=catalog,
            exposure_modes=modes,
            available_tool_names={"load_skill", "tool.dep", "tool.leaf"},
        )
        self.assertEqual(ok["status"], "ok")
        self.assertIn("ROOT_SECRET_BODY", ok["text"])
        self.assertIn("NESTED_SECRET_BODY", ok["text"])
        self.assertIn("Dep tool", ok["text"])
        self.assertIn("Leaf tool", ok["text"])
        self.assertIn("skill:root-skill", ok["accepted_ids"])
        self.assertIn("skill:nested-skill", ok["accepted_ids"])
        self.assertIn("tool.dep", ok["accepted_ids"])
        self.assertIn("tool.leaf", ok["accepted_ids"])

        # Missing transitive dependency (tool.leaf absent from catalog) fails closed with NO partial body.
        incomplete_catalog = _build_catalog(
            {
                "load_skill": _DummyToolHandler("load_skill", "Load skill"),
                "tool.dep": _DummyToolHandler("tool.dep", "Dep tool", required_skills=("nested-skill",)),
            }
        )
        rejected_dep = project_resident_skills(
            skill_registry=registry,
            catalog=incomplete_catalog,
            exposure_modes=modes,
            available_tool_names={"load_skill", "tool.dep", "tool.leaf"},
        )
        self.assertEqual(rejected_dep["status"], "rejected")
        self.assertEqual(rejected_dep["text"], "")
        self.assertIn("tool.leaf", rejected_dep["missing_capability_ids"])

        # Exceeding byte budget fails closed with NO partial body.
        rejected_budget = project_resident_skills(
            skill_registry=registry,
            catalog=catalog,
            exposure_modes=modes,
            available_tool_names={"load_skill", "tool.dep", "tool.leaf"},
            load_max_bytes=64,
        )
        self.assertEqual(rejected_budget["status"], "rejected")
        self.assertEqual(rejected_budget["reason"], "capability_load_budget_exceeded")
        self.assertEqual(rejected_budget["text"], "")

        # Default resident loading uses the same configured atomic budget as explicit loads.
        from unittest.mock import patch
        with patch.dict("os.environ", {"AKANE_CAPABILITY_LOAD_MAX_BYTES": "64"}):
            configured = project_resident_skills(
                skill_registry=registry,
                catalog=catalog,
                exposure_modes=modes,
                available_tool_names={"load_skill", "tool.dep", "tool.leaf"},
            )
        self.assertEqual(configured["reason"], "capability_load_budget_exceeded")
        self.assertEqual(configured["text"], "")

        # Engine projection integrates resident bundle + on_demand short catalog + hidden catalog_only.
        engine = self._make_engine(registry)
        handlers_map = {
            "load_skill": _DummyToolHandler("load_skill", "Load skill"),
            "tool.dep": _DummyToolHandler("tool.dep", "Dep tool", required_skills=("nested-skill",)),
            "tool.leaf": _DummyToolHandler("tool.leaf", "Leaf tool"),
        }
        engine._resolve_tool_handlers = lambda **_kwargs: handlers_map
        selection = CapabilitySelection(
            light_hints=(),
            tool_names=("load_skill", "tool.dep", "tool.leaf"),
            module_names=(),
            schema_tool_names=("load_skill",),
            resolved_handlers=handlers_map,
            capability_catalog=catalog,
        )
        update_skill_session_preferences(
            **self.store_args,
            action="set",
            skill_ids=["root-skill"],
            mode="resident",
        )
        update_skill_session_preferences(
            **self.store_args,
            action="set",
            skill_ids=["hidden-skill"],
            mode="catalog_only",
        )
        bound = bind_cabinet_handler(
            selection,
            base_dir=self.root,
            storage_profile_user_id="owner",
            memory_coordinates=self.coords,
            published_modes={},
            publication={"boundary": "compaction_or_initial_baseline"},
        )
        self.assertEqual(
            dict(bound.skill_exposure_modes),
            {"skill:root-skill": "resident", "skill:hidden-skill": "catalog_only"},
        )

        sections = engine._build_tool_prompt_context_sections(
            allow_tool_call=True,
            capability_selection=bound,
            profile_user_id="owner",
            include_capability_status=False,
        )
        self.assertEqual(sections["catalog_status"], "ready")
        self.assertIn("【常驻 Skill 完整使用包（非原生工具声明）】", sections["catalog_context"])
        self.assertIn("ROOT_SECRET_BODY", sections["catalog_context"])
        self.assertIn("NESTED_SECRET_BODY", sections["catalog_context"])
        self.assertIn("- skill:on-demand-skill：", sections["catalog_context"])
        self.assertNotIn("- skill:hidden-skill：", sections["catalog_context"])
        self.assertNotIn("- skill:root-skill：", sections["catalog_context"])
        self.assertEqual(sections["skill_catalog_entries"]["hidden-skill"], {"mode": "catalog_only"})
        self.assertEqual(sections["skill_catalog_entries"]["root-skill"]["mode"], "resident")

        # Unified capability path (capability_load without legacy load_skill) still projects Skills.
        unified_handlers = {
            "capability_load": _DummyToolHandler("capability_load", "Load capability"),
            "tool.dep": _DummyToolHandler("tool.dep", "Dep tool", required_skills=("nested-skill",)),
            "tool.leaf": _DummyToolHandler("tool.leaf", "Leaf tool"),
        }
        engine._resolve_tool_handlers = lambda **_kwargs: unified_handlers
        unified_selection = CapabilitySelection(
            light_hints=(),
            tool_names=("capability_load", "tool.dep", "tool.leaf"),
            module_names=(),
            schema_tool_names=("capability_load",),
            resolved_handlers=unified_handlers,
            capability_catalog=catalog,
            skill_exposure_modes={"skill:root-skill": "resident", "skill:hidden-skill": "catalog_only"},
        )
        unified_sections = engine._build_tool_prompt_context_sections(
            allow_tool_call=True,
            capability_selection=unified_selection,
            profile_user_id="owner",
            include_capability_status=False,
        )
        self.assertEqual(unified_sections["catalog_status"], "ready")
        self.assertIn("ROOT_SECRET_BODY", unified_sections["catalog_context"])
        self.assertIn("- skill:on-demand-skill：", unified_sections["catalog_context"])
        self.assertNotIn("- skill:hidden-skill：", unified_sections["catalog_context"])

        # A generic loader does not grant Skill read access through an explicit ceiling.
        restricted_text, restricted_errors, restricted_entries = (
            engine._build_loadable_capability_catalog_projection(
                ready_tool_names=tuple(unified_handlers),
                profile_user_id="owner",
                skill_exposure_modes=unified_selection.skill_exposure_modes,
                capability_catalog=catalog,
                execution_allowlist=frozenset(unified_handlers),
            )
        )
        self.assertNotIn("ROOT_SECRET_BODY", restricted_text)
        self.assertNotIn("skill:on-demand-skill", restricted_text)
        self.assertEqual(restricted_entries, {})
        self.assertEqual(restricted_errors, [])

        # When resident closure fails (e.g. missing catalog/dependency), fail closed without resident body
        # AND keep catalog_status="ready" so MemCore reconciles and purges any old revoked resident body.
        engine._resolve_tool_handlers = lambda **_kwargs: handlers_map
        broken_selection = CapabilitySelection(
            light_hints=(),
            tool_names=("load_skill", "tool.dep", "tool.leaf"),
            module_names=(),
            schema_tool_names=("load_skill",),
            resolved_handlers=handlers_map,
            capability_catalog=None,
            skill_exposure_modes={"skill:root-skill": "resident", "skill:hidden-skill": "catalog_only"},
        )
        broken_sections = engine._build_tool_prompt_context_sections(
            allow_tool_call=True,
            capability_selection=broken_selection,
            profile_user_id="owner",
            include_capability_status=False,
        )
        self.assertEqual(broken_sections["catalog_status"], "ready")
        self.assertNotIn("ROOT_SECRET_BODY", broken_sections["catalog_context"])
        self.assertNotIn("【常驻 Skill 完整使用包", broken_sections["catalog_context"])
        self.assertIn("- skill:on-demand-skill：", broken_sections["catalog_context"])
        self.assertIn("【能力目录状态】", broken_sections["round_context"])
        self.assertIn("常驻 Skill 闭包投影失败", broken_sections["round_context"])


if __name__ == "__main__":
    unittest.main()
