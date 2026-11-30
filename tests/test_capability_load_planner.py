from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from capcore import CapabilityToolSpec

from companion_v01.skills.registry import SkillRegistry
from companion_v01.tools.contracts import ToolExecutionContext, ToolExecutionResult
from companion_v01.tools.exposure.discovery import (
    CAPABILITY_LOAD_TOOL_ID,
    CAPABILITY_SEARCH_TOOL_ID,
    CapabilityDiscoveryCatalog,
    MANAGE_TOOL_EXPOSURE_TOOL_ID,
    build_capability_discovery_handlers,
)
from companion_v01.tools.exposure.models import CapabilitySelection
from companion_v01.tools.exposure.planner import (
    DEFAULT_LOAD_MAX_BYTES,
    plan_capability_load,
)
from companion_v01.tools.handlers.skills import LoadSkillToolHandler


class _DependentToolHandler:
    def __init__(
        self,
        capability_id: str,
        description: str,
        *,
        required_skills: tuple[str, ...] = (),
        required_tools: tuple[str, ...] = (),
        usage_guide_text: str = "",
    ) -> None:
        self.tool_type = capability_id
        self.required_skills = required_skills
        self.required_tools = required_tools
        self._usage_guide_text = usage_guide_text
        self._spec = CapabilityToolSpec(
            capability_id=capability_id,
            display_name=description,
            description=description,
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Input query"}},
                "required": ["query"],
                "additionalProperties": False,
            },
            output_schema={"type": "object"},
            risk="low",
            confirm="never",
            effects=(),
            visible_in=("desktop",),
        )

    def tool_spec(self) -> CapabilityToolSpec:
        return self._spec

    def usage_guide(self) -> str:
        return self._usage_guide_text

    def execute(self, *, call, context) -> ToolExecutionResult:
        return ToolExecutionResult(followup_context="ok", stream_events=[])


def _write_skill(
    root: Path,
    name: str,
    description: str,
    body: str,
    *,
    required_tools: tuple[str, ...] = (),
    resource: str = "",
) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    meta = ""
    if required_tools:
        meta = "metadata:\n  required_tools:\n" + "".join(f"    - {tool}\n" for tool in required_tools)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n{meta}---\n\n{body}\n",
        encoding="utf-8",
    )
    if resource:
        target = skill_dir / resource
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"resource for {name}\n", encoding="utf-8")
    return skill_dir


class CapabilityLoadPlannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bundled = self.root / "bundled"
        self.managed = self.root / "managed"
        self.workspace = self.root / "workspace"
        self.bundled.mkdir()
        self.managed.mkdir()
        self.workspace.mkdir()
        self.registry = SkillRegistry(
            bundled_root=self.bundled,
            managed_root=self.managed,
            execution_workspace_root=self.workspace,
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _build_env(
        self,
        extra_handlers: dict[str, object] | None = None,
        *,
        include_load_skill: bool = True,
        search_enabled: bool = True,
        load_max_bytes: int = DEFAULT_LOAD_MAX_BYTES,
    ):
        handlers: dict[str, object] = {}
        if include_load_skill:
            handlers["load_skill"] = LoadSkillToolHandler(registry=self.registry)
        if extra_handlers:
            handlers.update(extra_handlers)
        discovery, catalog = build_capability_discovery_handlers(
            handlers,
            profile_user_id="alice",
            session_id="s1",
            search_enabled=search_enabled,
            skill_registry=self.registry,
            load_max_bytes=load_max_bytes,
        )
        all_handlers = {**handlers, **discovery}
        return discovery, catalog, all_handlers

    def test_real_skill_registry_transitive_closure_and_cycle_dedup(self) -> None:
        _write_skill(
            self.managed,
            "skill-a",
            "Workflow A",
            "Follow workflow A instructions carefully.",
            required_tools=("demo.alpha", "demo.beta"),
            resource="references/step_a.md",
        )
        _write_skill(
            self.managed,
            "skill-b",
            "Workflow B",
            "Follow workflow B instructions carefully.",
            required_tools=("demo.gamma",),
        )
        alpha = _DependentToolHandler(
            "demo.alpha",
            "Alpha tool",
            required_skills=("skill-b",),
            usage_guide_text="Alpha usage guide.",
        )
        beta = _DependentToolHandler(
            "demo.beta",
            "Beta tool",
            required_skills=("skill-a", "skill-b"),
        )
        gamma = _DependentToolHandler("demo.gamma", "Gamma tool")
        discovery, catalog, all_handlers = self._build_env(
            {"demo.alpha": alpha, "demo.beta": beta, "demo.gamma": gamma}
        )
        selection = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(all_handlers.keys())),
            module_names=(),
            schema_tool_names=tuple(sorted(discovery.keys())),
            resolved_handlers=all_handlers,
            capability_catalog=catalog,
        )
        result = discovery[CAPABILITY_LOAD_TOOL_ID].execute(
            call={
                "type": CAPABILITY_LOAD_TOOL_ID,
                "capability_ids": ["skill:skill-a", "tool:demo.alpha", "demo.alpha"],
            },
            context=ToolExecutionContext(
                profile_user_id="alice",
                session_id="s1",
                now_ts=1,
                visual_payload={},
                capability_selection=selection,
            ),
        )
        receipt = json.loads(result.followup_context.split("\n", 1)[1])
        self.assertEqual(receipt["status"], "ok")
        self.assertEqual(
            receipt["accepted_ids"],
            ["skill:skill-a", "demo.alpha", "demo.beta", "skill:skill-b", "demo.gamma"],
        )
        self.assertEqual(len(result.tool_instruction_documents), 1)
        bundle = result.tool_instruction_documents[0]
        self.assertEqual(bundle["kind"], "capability_bundle")
        member_pairs = [(m["kind"], m["id"]) for m in bundle["members"]]
        self.assertEqual(
            member_pairs,
            [
                ("skill", "skill-a"),
                ("tool", "demo.alpha"),
                ("tool", "demo.beta"),
                ("skill", "skill-b"),
                ("tool", "demo.gamma"),
            ],
        )
        self.assertEqual(len(member_pairs), len(set(member_pairs)))
        self.assertIn("Follow workflow A instructions carefully.", bundle["content"])
        self.assertIn("references/step_a.md", bundle["content"])
        self.assertIn("Follow workflow B instructions carefully.", bundle["content"])
        self.assertIn("Alpha usage guide.", bundle["content"])
        self.assertIn("query: string", bundle["content"])
        # Source paths on host must not leak in rendered member content
        self.assertNotIn(str(self.root), bundle["content"])

    def test_missing_transitive_dependency_and_invalid_targets_reject_atomically(self) -> None:
        _write_skill(
            self.managed,
            "broken-skill",
            "Broken workflow",
            "Needs missing tool.",
            required_tools=("nonexistent.tool",),
        )
        alpha = _DependentToolHandler("demo.alpha", "Alpha tool", required_skills=("missing-skill",))
        discovery, catalog, all_handlers = self._build_env({"demo.alpha": alpha})
        selection = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(all_handlers.keys())),
            module_names=(),
            schema_tool_names=tuple(sorted(discovery.keys())),
            resolved_handlers=all_handlers,
            capability_catalog=catalog,
        )
        ctx = ToolExecutionContext(
            profile_user_id="alice",
            session_id="s1",
            now_ts=1,
            visual_payload={},
            capability_selection=selection,
        )
        for targets, expected_missing in (
            (["skill:broken-skill"], ["nonexistent.tool"]),
            (["tool:demo.alpha"], ["skill:missing-skill"]),
            (["bad:prefix"], ["bad:prefix"]),
        ):
            res = discovery[CAPABILITY_LOAD_TOOL_ID].execute(
                call={"type": CAPABILITY_LOAD_TOOL_ID, "capability_ids": targets},
                context=ctx,
            )
            payload = json.loads(res.followup_context)
            self.assertEqual(payload["status"], "rejected")
            self.assertEqual(payload["accepted_ids"], [])
            self.assertEqual(payload["missing_capability_ids"], expected_missing)
            self.assertEqual(res.tool_instruction_documents, [])

    def test_budget_exceeded_rejects_whole_bundle_without_split_hint(self) -> None:
        _write_skill(
            self.managed,
            "heavy-skill",
            "Heavy workflow",
            "详细步骤。" * 400,
            required_tools=("demo.alpha",),
        )
        alpha = _DependentToolHandler("demo.alpha", "Alpha tool")
        discovery, catalog, all_handlers = self._build_env(
            {"demo.alpha": alpha},
            load_max_bytes=512,
        )
        selection = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(all_handlers.keys())),
            module_names=(),
            schema_tool_names=tuple(sorted(discovery.keys())),
            resolved_handlers=all_handlers,
            capability_catalog=catalog,
        )
        res = discovery[CAPABILITY_LOAD_TOOL_ID].execute(
            call={"type": CAPABILITY_LOAD_TOOL_ID, "capability_ids": ["skill:heavy-skill"]},
            context=ToolExecutionContext(
                profile_user_id="alice",
                session_id="s1",
                now_ts=1,
                visual_payload={},
                capability_selection=selection,
            ),
        )
        payload = json.loads(res.followup_context)
        self.assertEqual(payload["status"], "rejected")
        self.assertEqual(payload["reason"], "capability_load_budget_exceeded")
        self.assertEqual(payload["accepted_ids"], [])
        self.assertEqual(res.tool_instruction_documents, [])
        self.assertIn("完整能力包", payload["recovery_hint"])
        self.assertIn("不得拆分依赖/截断正文", payload["recovery_hint"])
        self.assertNotIn("分批", payload["recovery_hint"])

    def test_restricted_catalog_without_load_skill_drops_skill_registry_even_if_load_skill_absent_from_catalog_entries(
        self,
    ) -> None:
        _write_skill(self.managed, "secret-skill", "Secret", "Secret manual.")
        alpha = _DependentToolHandler("demo.alpha", "Alpha tool")
        # Construct catalog directly with skill_registry injected, while "load_skill"
        # is NOT in catalog._by_id (mirroring real host setup where load_skill may be
        # passed only via registry or filtered out).
        catalog = CapabilityDiscoveryCatalog(
            {"demo.alpha": alpha},
            profile_user_id="alice",
            session_id="s1",
            skill_registry=self.registry,
        )
        restricted_no_skill = catalog.restricted({"demo.alpha"})
        rejected = restricted_no_skill.load(["skill:secret-skill"])
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["reason"], "capability_not_available")
        self.assertEqual(rejected["missing_capability_ids"], ["skill:secret-skill"])
        self.assertEqual(rejected["documents"], [])

        # Even if skill_registry is passed directly, execution_allowlist without load_skill rejects skills.
        blocked_by_allowlist = plan_capability_load(
            ["skill:secret-skill"],
            catalog=catalog,
            skill_registry=self.registry,
            execution_allowlist={"demo.alpha"},
        )
        self.assertEqual(blocked_by_allowlist["status"], "rejected")
        self.assertEqual(blocked_by_allowlist["reason"], "capability_not_available")
        self.assertEqual(blocked_by_allowlist["missing_capability_ids"], ["skill:secret-skill"])

        # When "load_skill" IS in allowed, restricted() preserves skill_registry.
        restricted_with_skill = catalog.restricted({"demo.alpha", "load_skill"})
        allowed = restricted_with_skill.load(["skill:secret-skill"])
        self.assertEqual(allowed["status"], "ok")
        self.assertEqual(
            [(m["kind"], m["id"]) for m in allowed["documents"][0]["members"]],
            [("skill", "secret-skill")],
        )

    def test_native_discovery_dependency_requires_proven_schema_or_renders_or_rejects(self) -> None:
        _write_skill(
            self.managed,
            "search-helper",
            "Needs capability_search",
            "Call capability_search first.",
            required_tools=(CAPABILITY_SEARCH_TOOL_ID,),
        )
        # 1) search_enabled=True and capability_search IS in schema_tool_names -> satisfied natively, omitted from bundle
        discovery, catalog, all_handlers = self._build_env(search_enabled=True)
        proven_selection = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(all_handlers.keys())),
            module_names=(),
            schema_tool_names=(CAPABILITY_LOAD_TOOL_ID, CAPABILITY_SEARCH_TOOL_ID),
            resolved_handlers=all_handlers,
            capability_catalog=catalog,
        )
        res_native = discovery[CAPABILITY_LOAD_TOOL_ID].execute(
            call={"type": CAPABILITY_LOAD_TOOL_ID, "capability_ids": ["skill:search-helper"]},
            context=ToolExecutionContext(
                profile_user_id="alice",
                session_id="s1",
                now_ts=1,
                visual_payload={},
                capability_selection=proven_selection,
            ),
        )
        self.assertEqual(
            [(m["kind"], m["id"]) for m in res_native.tool_instruction_documents[0]["members"]],
            [("skill", "search-helper")],
        )

        # 2) search_enabled=True, but schema_tool_names does NOT include capability_search ->
        # must include capability_search TS contract in bundle instead of silently skipping!
        unproven_selection = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(all_handlers.keys())),
            module_names=(),
            schema_tool_names=(CAPABILITY_LOAD_TOOL_ID,),
            resolved_handlers=all_handlers,
            capability_catalog=catalog,
        )
        res_bundled = discovery[CAPABILITY_LOAD_TOOL_ID].execute(
            call={"type": CAPABILITY_LOAD_TOOL_ID, "capability_ids": ["skill:search-helper"]},
            context=ToolExecutionContext(
                profile_user_id="alice",
                session_id="s1",
                now_ts=1,
                visual_payload={},
                capability_selection=unproven_selection,
            ),
        )
        bundle = res_bundled.tool_instruction_documents[0]
        self.assertEqual(
            [(m["kind"], m["id"]) for m in bundle["members"]],
            [("skill", "search-helper"), ("tool", CAPABILITY_SEARCH_TOOL_ID)],
        )
        self.assertIn("capability_search", bundle["members"][1]["content"])
        self.assertIn("query?: string;", bundle["members"][1]["content"])

        # 3) search_enabled=False -> capability_search is disabled/absent, must reject atomically!
        disc_no_search, cat_no_search, handlers_no_search = self._build_env(search_enabled=False)
        no_search_selection = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(handlers_no_search.keys())),
            module_names=(),
            schema_tool_names=tuple(sorted(disc_no_search.keys())),
            resolved_handlers=handlers_no_search,
            capability_catalog=cat_no_search,
        )
        res_disabled = disc_no_search[CAPABILITY_LOAD_TOOL_ID].execute(
            call={"type": CAPABILITY_LOAD_TOOL_ID, "capability_ids": ["skill:search-helper"]},
            context=ToolExecutionContext(
                profile_user_id="alice",
                session_id="s1",
                now_ts=1,
                visual_payload={},
                capability_selection=no_search_selection,
            ),
        )
        disabled_payload = json.loads(res_disabled.followup_context)
        self.assertEqual(disabled_payload["status"], "rejected")
        self.assertEqual(disabled_payload["reason"], "capability_not_available")
        self.assertEqual(disabled_payload["missing_capability_ids"], [CAPABILITY_SEARCH_TOOL_ID])
        self.assertEqual(res_disabled.tool_instruction_documents, [])

        # 4) ManageToolExposureHandler upgrade also passes proven schema_tool_names cleanly
        from companion_v01.tools.exposure.discovery import ManageToolExposureHandler

        alpha = _DependentToolHandler("demo.alpha", "Alpha tool", required_skills=("search-helper",))
        disc2, cat2, handlers2 = self._build_env({"demo.alpha": alpha}, search_enabled=True)
        mgr = ManageToolExposureHandler(
            cat2,
            base_dir=self.root / "cabinet",
            storage_profile_user_id="alice",
            memory_coordinates={"profile_user_id": "alice", "session_id": "s1", "character_pack_id": ""},
            published_modes={"demo.alpha": "on_demand"},
        )
        # 4a) capability_search proven in schema_tool_names -> not duplicated in upgrade bundle
        sel2 = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(handlers2.keys())),
            module_names=(),
            schema_tool_names=tuple(sorted(disc2.keys())),
            resolved_handlers={**handlers2, MANAGE_TOOL_EXPOSURE_TOOL_ID: mgr},
            capability_catalog=cat2,
            exposure_modes={"demo.alpha": "on_demand"},
        )
        upgrade_res = mgr.execute(
            call={
                "type": MANAGE_TOOL_EXPOSURE_TOOL_ID,
                "action": "set",
                "capability_ids": ["demo.alpha"],
                "mode": "resident",
            },
            context=ToolExecutionContext(
                profile_user_id="alice",
                session_id="s1",
                now_ts=1,
                visual_payload={},
                capability_selection=sel2,
            ),
        )
        self.assertEqual(
            [(m["kind"], m["id"]) for m in upgrade_res.tool_instruction_documents[0]["members"]],
            [("tool", "demo.alpha"), ("skill", "search-helper")],
        )

        # 4b) capability_search NOT in schema_tool_names -> included in upgrade bundle
        sel2_unproven = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(handlers2.keys())),
            module_names=(),
            schema_tool_names=(MANAGE_TOOL_EXPOSURE_TOOL_ID,),
            resolved_handlers={**handlers2, MANAGE_TOOL_EXPOSURE_TOOL_ID: mgr},
            capability_catalog=cat2,
            exposure_modes={"demo.alpha": "on_demand"},
        )
        upgrade_unproven = mgr.execute(
            call={
                "type": MANAGE_TOOL_EXPOSURE_TOOL_ID,
                "action": "set",
                "capability_ids": ["demo.alpha"],
                "mode": "catalog_only",
            },
            context=ToolExecutionContext(
                profile_user_id="alice",
                session_id="s1",
                now_ts=1,
                visual_payload={},
                capability_selection=sel2_unproven,
            ),
        )
        # Note: reset/downgrade doesn't upgrade; test another upgrade from on_demand -> resident
        alpha2 = _DependentToolHandler("demo.beta", "Beta tool", required_skills=("search-helper",))
        disc3, cat3, handlers3 = self._build_env({"demo.beta": alpha2}, search_enabled=True)
        mgr3 = ManageToolExposureHandler(
            cat3,
            base_dir=self.root / "cabinet2",
            storage_profile_user_id="alice",
            memory_coordinates={"profile_user_id": "alice", "session_id": "s1", "character_pack_id": ""},
            published_modes={"demo.beta": "on_demand"},
        )
        sel3_unproven = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(handlers3.keys())),
            module_names=(),
            schema_tool_names=(MANAGE_TOOL_EXPOSURE_TOOL_ID,),
            resolved_handlers={**handlers3, MANAGE_TOOL_EXPOSURE_TOOL_ID: mgr3},
            capability_catalog=cat3,
            exposure_modes={"demo.beta": "on_demand"},
        )
        upgrade_res_3 = mgr3.execute(
            call={
                "type": MANAGE_TOOL_EXPOSURE_TOOL_ID,
                "action": "set",
                "capability_ids": ["demo.beta"],
                "mode": "resident",
            },
            context=ToolExecutionContext(
                profile_user_id="alice",
                session_id="s1",
                now_ts=1,
                visual_payload={},
                capability_selection=sel3_unproven,
            ),
        )
        self.assertEqual(
            [(m["kind"], m["id"]) for m in upgrade_res_3.tool_instruction_documents[0]["members"]],
            [("tool", "demo.beta"), ("skill", "search-helper"), ("tool", CAPABILITY_SEARCH_TOOL_ID)],
        )
        _ = upgrade_unproven

    def test_execution_allowlist_none_without_legacy_load_skill_handler_resolves_and_loads_skill(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch
        import config
        from companion_v01.engine_services.tool_capabilities import ToolCapabilitiesMixin
        from companion_v01.tools.exposure.projection import project_selection
        from companion_v01.tools.exposure.resolution import restrict_capability_selection

        _write_skill(
            self.managed,
            "alpha-skill",
            "Alpha workflow",
            "Follow alpha workflow steps.",
            required_tools=("demo.alpha",),
        )
        alpha = _DependentToolHandler("demo.alpha", "Alpha tool", usage_guide_text="Alpha guide.")

        class _FakeEngine(ToolCapabilitiesMixin):
            def __init__(self, reg) -> None:
                self._reg = reg
                self.capability_config_base_dir = None
                self.tool_handlers = {"demo.alpha": alpha}
                self.tool_registry = SimpleNamespace(
                    tool_names_for_modules=lambda modules: (),
                    modules=lambda: {},
                )

            def _get_skill_registry(self):
                return self._reg

            def _resolve_capability_selection(self, **kwargs):
                raise RuntimeError("unused")

        fake_engine = _FakeEngine(self.registry)
        raw_selection = CapabilitySelection(
            light_hints=(),
            tool_names=("demo.alpha",),
            module_names=(),
            schema_tool_names=(),
            resolved_handlers={"demo.alpha": alpha},
        )
        with patch.object(config, "ENABLE_PROGRESSIVE_CAPABILITY_DISCOVERY", True):
            projected = project_selection(
                fake_engine,
                raw_selection,
                fake_engine.tool_handlers,
                profile_user_id="alice",
                session_id="s1",
                client_context=None,
                client_mode="desktop_pet",
                domain_profile_id="desktop_pet",
            )
            # Legacy load_skill handler is absent, execution_allowlist is None -> Skill discovery & loading work
            self.assertNotIn("load_skill", projected.resolved_handlers)
            self.assertIsNone(projected.execution_allowlist)
            self.assertIs(projected.capability_catalog.restricted(None), projected.capability_catalog)

            ctx_open = ToolExecutionContext(
                profile_user_id="alice",
                session_id="s1",
                now_ts=1,
                visual_payload={},
                capability_selection=projected,
            )
            listed = json.loads(
                projected.resolved_handlers["capability_list"]
                .execute(call={"type": "capability_list", "kind": "skill"}, context=ctx_open)
                .followup_context.split("\n", 1)[1]
            )
            self.assertEqual([item["capability_id"] for item in listed["items"]], ["skill:alpha-skill"])

            loaded_res = projected.resolved_handlers[CAPABILITY_LOAD_TOOL_ID].execute(
                call={"type": "capability_load", "capability_ids": ["skill:alpha-skill"]},
                context=ctx_open,
            )
            receipt = json.loads(loaded_res.followup_context.split("\n", 1)[1])
            self.assertEqual(receipt["status"], "ok")
            self.assertEqual(receipt["accepted_ids"], ["skill:alpha-skill", "demo.alpha"])
            self.assertIn("Follow alpha workflow steps.", loaded_res.tool_instruction_documents[0]["content"])

            # Explicit allowlist without load_skill (like shopkeeper service domain) denies Skill across list, load & prompt projection
            restricted = restrict_capability_selection(
                projected,
                allowed_tool_names=("capability_list", CAPABILITY_LOAD_TOOL_ID, "demo.alpha"),
            )
            self.assertEqual(restricted.capability_catalog.list(kind="skill")["items"], [])
            blocked_load = restricted.resolved_handlers[CAPABILITY_LOAD_TOOL_ID].execute(
                call={"type": "capability_load", "capability_ids": ["skill:alpha-skill"]},
                context=ToolExecutionContext(
                    profile_user_id="alice",
                    session_id="s1",
                    now_ts=1,
                    visual_payload={},
                    capability_selection=restricted,
                ),
            )
            self.assertEqual(json.loads(blocked_load.followup_context)["reason"], "capability_not_available")

            # Tool prompt projection also hides skills when explicit execution_allowlist omits load_skill
            proj_denied_ctx, _, _ = fake_engine._build_loadable_capability_catalog_projection(
                ready_tool_names=list(restricted.tool_names),
                profile_user_id="alice",
                execution_allowlist=restricted.execution_allowlist,
                capability_catalog=restricted.capability_catalog,
            )
            self.assertNotIn("alpha-skill", proj_denied_ctx)

            proj_allowed_ctx, _, _ = fake_engine._build_loadable_capability_catalog_projection(
                ready_tool_names=list(projected.tool_names),
                profile_user_id="alice",
                execution_allowlist=None,
                capability_catalog=projected.capability_catalog,
            )
            self.assertIn("alpha-skill", proj_allowed_ctx)

    def test_budget_env_config_applies_and_rejects_invalid_or_non_positive(self) -> None:
        import os
        from unittest.mock import patch

        _write_skill(
            self.managed,
            "heavy-skill",
            "Heavy workflow",
            "详细步骤。" * 300,
            required_tools=("demo.alpha",),
        )
        alpha = _DependentToolHandler("demo.alpha", "Alpha tool")
        # Construct with load_max_bytes=None (default) so env var drives budget
        discovery, catalog, all_handlers = self._build_env(
            {"demo.alpha": alpha},
            include_load_skill=False,
            load_max_bytes=None,
        )
        selection = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(all_handlers.keys())),
            module_names=(),
            schema_tool_names=tuple(sorted(discovery.keys())),
            resolved_handlers=all_handlers,
            capability_catalog=catalog,
        )
        ctx = ToolExecutionContext(
            profile_user_id="alice",
            session_id="s1",
            now_ts=1,
            visual_payload={},
            capability_selection=selection,
        )
        with patch.dict(os.environ, {"AKANE_CAPABILITY_LOAD_MAX_BYTES": "512"}, clear=False):
            over = json.loads(
                discovery[CAPABILITY_LOAD_TOOL_ID]
                .execute(call={"type": CAPABILITY_LOAD_TOOL_ID, "capability_ids": ["skill:heavy-skill"]}, context=ctx)
                .followup_context
            )
            self.assertEqual(over["status"], "rejected")
            self.assertEqual(over["reason"], "capability_load_budget_exceeded")
            self.assertIn("AKANE_CAPABILITY_LOAD_MAX_BYTES", over["recovery_hint"])

        for bad_val in ("0", "-10", "not-a-number", "12.5"):
            with patch.dict(os.environ, {"AKANE_CAPABILITY_LOAD_MAX_BYTES": bad_val}, clear=False):
                bad = json.loads(
                    discovery[CAPABILITY_LOAD_TOOL_ID]
                    .execute(call={"type": CAPABILITY_LOAD_TOOL_ID, "capability_ids": ["tool:demo.alpha"]}, context=ctx)
                    .followup_context
                )
                self.assertEqual(bad["status"], "rejected")
                self.assertEqual(bad["reason"], "capability_load_budget_config_invalid")
                self.assertEqual(bad["accepted_ids"], [])

        # Explicit positive argument overrides invalid/small env
        with patch.dict(os.environ, {"AKANE_CAPABILITY_LOAD_MAX_BYTES": "128"}, clear=False):
            ok = catalog.load(["skill:heavy-skill"], load_max_bytes=65536)
            self.assertEqual(ok["status"], "ok")

    def test_manage_tool_exposure_skill_real_handler_cas_to_next_request_projection(self) -> None:
        from types import SimpleNamespace
        from companion_v01.engine_services.tool_capabilities import ToolCapabilitiesMixin
        from companion_v01.engine_services.tool_prompt_context import ToolPromptContextMixin
        from companion_v01.tools.exposure.session_preferences import (
            bind_cabinet_handler,
            read_session_preferences,
        )

        _write_skill(
            self.managed,
            "alpha-skill",
            "Alpha workflow",
            "Follow alpha resident workflow carefully.",
            required_tools=("demo.alpha",),
        )
        alpha = _DependentToolHandler("demo.alpha", "Alpha tool", usage_guide_text="Alpha tool guide.")
        cabinet_dir = self.root / "cabinet_cas"
        coords = {"profile_user_id": "alice", "session_id": "s1", "character_pack_id": "cecilia"}

        class _FakeHostEngine(ToolCapabilitiesMixin, ToolPromptContextMixin):
            def __init__(self, reg) -> None:
                self._reg = reg
                self.capability_config_base_dir = cabinet_dir
                self.tool_handlers = {"demo.alpha": alpha}
                self.tool_registry = SimpleNamespace(
                    tool_names_for_modules=lambda modules: (),
                    modules=lambda: {},
                )

            def _get_skill_registry(self):
                return self._reg

            def _resolve_tool_handlers(self, *, capability_selection=None, **_kwargs):
                return dict(capability_selection.resolved_handlers) if capability_selection is not None else {}

        host_engine = _FakeHostEngine(self.registry)

        def _build_turn_selection(*, allowlist=None):
            # Build discovery catalog WITHOUT legacy load_skill handler
            disc, cat = build_capability_discovery_handlers(
                {"demo.alpha": alpha},
                profile_user_id="alice",
                session_id="s1",
                character_pack_id="cecilia",
                skill_registry=self.registry,
            )
            overrides = read_session_preferences(
                base_dir=cabinet_dir,
                profile_user_id="alice",
                memory_coordinates=coords,
            )
            base_sel = CapabilitySelection(
                light_hints=(),
                tool_names=tuple(sorted({"demo.alpha", *disc.keys()})),
                module_names=(),
                schema_tool_names=tuple(sorted(disc.keys())),
                resolved_handlers={"demo.alpha": alpha, **disc},
                capability_catalog=cat,
                exposure_modes={"demo.alpha": overrides.get("demo.alpha", "on_demand")},
                execution_allowlist=allowlist,
            )
            bound = bind_cabinet_handler(
                base_sel,
                base_dir=cabinet_dir,
                storage_profile_user_id="alice",
                memory_coordinates=coords,
                published_modes=dict(base_sel.exposure_modes),
                publication={"mode": "memcore_snapshot", "boundary": "next_rebuild"},
            )
            return bound

        # Turn 1: bind ManageToolExposureHandler and set skill:alpha-skill -> resident
        sel_turn1 = _build_turn_selection()
        ctx_turn1 = ToolExecutionContext(
            profile_user_id="alice",
            session_id="s1",
            now_ts=1,
            visual_payload={},
            capability_selection=sel_turn1,
        )
        res_set = sel_turn1.resolved_handlers[MANAGE_TOOL_EXPOSURE_TOOL_ID].execute(
            call={
                "type": MANAGE_TOOL_EXPOSURE_TOOL_ID,
                "action": "set",
                "capability_ids": ["skill:alpha-skill"],
                "mode": "resident",
            },
            context=ctx_turn1,
        )
        set_payload = json.loads(res_set.followup_context)
        self.assertEqual(set_payload["status"], "updated")
        self.assertEqual(set_payload["accepted_ids"], ["skill:alpha-skill", "demo.alpha"])
        self.assertEqual(
            set_payload["selections"][0],
            {
                "capability_id": "skill:alpha-skill",
                "override_mode": "resident",
                "published_mode": "on_demand",
                "effective": "next_rebuild",
                "note": set_payload["selections"][0]["note"],
            },
        )
        self.assertEqual(len(res_set.tool_instruction_documents), 1)
        self.assertEqual(res_set.tool_instruction_documents[0]["kind"], "capability_bundle")
        self.assertIn("Follow alpha resident workflow carefully.", res_set.tool_instruction_documents[0]["content"])

        # Turn 2 (next request): re-read persistent CAS and project prompt sections
        sel_turn2 = _build_turn_selection()
        self.assertEqual(sel_turn2.skill_exposure_modes, {"skill:alpha-skill": "resident"})
        sections_turn2 = host_engine._build_tool_prompt_context_sections(
            allow_tool_call=True,
            profile_user_id="alice",
            session_id="s1",
            domain_profile_id="desktop_pet",
            capability_selection=sel_turn2,
        )
        catalog_ctx_turn2 = sections_turn2["catalog_context"]
        self.assertIn("【常驻 Skill 完整使用包（非原生工具声明）】", catalog_ctx_turn2)
        self.assertIn("Follow alpha resident workflow carefully.", catalog_ctx_turn2)
        self.assertIn("Alpha tool guide.", catalog_ctx_turn2)
        self.assertNotIn("【按需可用的 Skills", catalog_ctx_turn2)

        # Turn 2 get (both explicit skill ID and ids=None) reflects published_mode="resident", effective="unchanged"
        ctx_turn2 = ToolExecutionContext(
            profile_user_id="alice",
            session_id="s1",
            now_ts=2,
            visual_payload={},
            capability_selection=sel_turn2,
        )
        for get_call in (
            {"type": MANAGE_TOOL_EXPOSURE_TOOL_ID, "action": "get", "capability_ids": ["skill:alpha-skill"]},
            {"type": MANAGE_TOOL_EXPOSURE_TOOL_ID, "action": "get"},
        ):
            get_payload = json.loads(
                sel_turn2.resolved_handlers[MANAGE_TOOL_EXPOSURE_TOOL_ID]
                .execute(call=get_call, context=ctx_turn2)
                .followup_context
            )
            self.assertEqual(get_payload["status"], "ok")
            self.assertEqual(get_payload["selections"][0]["capability_id"], "skill:alpha-skill")
            self.assertEqual(get_payload["selections"][0]["override_mode"], "resident")
            self.assertEqual(get_payload["selections"][0]["published_mode"], "resident")
            self.assertEqual(get_payload["selections"][0]["effective"], "unchanged")

        # Turn 2 -> set skill:alpha-skill -> catalog_only, then Turn 3 projection omits it from both short & resident
        res_cat = sel_turn2.resolved_handlers[MANAGE_TOOL_EXPOSURE_TOOL_ID].execute(
            call={
                "type": MANAGE_TOOL_EXPOSURE_TOOL_ID,
                "action": "set",
                "capability_ids": ["skill:alpha-skill"],
                "mode": "catalog_only",
            },
            context=ctx_turn2,
        )
        self.assertEqual(res_cat.tool_instruction_documents, [])
        sel_turn3 = _build_turn_selection()
        sections_turn3 = host_engine._build_tool_prompt_context_sections(
            allow_tool_call=True,
            profile_user_id="alice",
            session_id="s1",
            domain_profile_id="desktop_pet",
            capability_selection=sel_turn3,
        )
        self.assertNotIn("alpha-skill", sections_turn3["catalog_context"])

        # Turn 3 upgrade catalog_only -> on_demand emits capability_bundle immediately
        ctx_turn3 = ToolExecutionContext(
            profile_user_id="alice",
            session_id="s1",
            now_ts=3,
            visual_payload={},
            capability_selection=sel_turn3,
        )
        res_up = sel_turn3.resolved_handlers[MANAGE_TOOL_EXPOSURE_TOOL_ID].execute(
            call={
                "type": MANAGE_TOOL_EXPOSURE_TOOL_ID,
                "action": "set",
                "capability_ids": ["skill:alpha-skill"],
                "mode": "on_demand",
            },
            context=ctx_turn3,
        )
        up_payload = json.loads(res_up.followup_context)
        self.assertEqual(up_payload["accepted_ids"], ["skill:alpha-skill", "demo.alpha"])
        self.assertEqual(len(res_up.tool_instruction_documents), 1)

        # Turn 3 explicit allowlist without load_skill cannot set skill:alpha-skill, but can reset saved override
        sel_denied = _build_turn_selection(allowlist=(MANAGE_TOOL_EXPOSURE_TOOL_ID, "demo.alpha"))
        ctx_denied = ToolExecutionContext(
            profile_user_id="alice",
            session_id="s1",
            now_ts=3,
            visual_payload={},
            capability_selection=sel_denied,
        )
        denied_set = json.loads(
            sel_denied.resolved_handlers[MANAGE_TOOL_EXPOSURE_TOOL_ID]
            .execute(
                call={
                    "type": MANAGE_TOOL_EXPOSURE_TOOL_ID,
                    "action": "set",
                    "capability_ids": ["skill:alpha-skill"],
                    "mode": "resident",
                },
                context=ctx_denied,
            )
            .followup_context
        )
        self.assertEqual(denied_set["status"], "rejected")
        self.assertEqual(denied_set["reason"], "capability_not_available")

        reset_payload = json.loads(
            sel_denied.resolved_handlers[MANAGE_TOOL_EXPOSURE_TOOL_ID]
            .execute(
                call={
                    "type": MANAGE_TOOL_EXPOSURE_TOOL_ID,
                    "action": "reset",
                    "capability_ids": ["skill:alpha-skill"],
                },
                context=ctx_denied,
            )
            .followup_context
        )
        self.assertEqual(reset_payload["status"], "updated")
        sel_turn4 = _build_turn_selection()
        self.assertEqual(sel_turn4.skill_exposure_modes, {})
        sections_turn4 = host_engine._build_tool_prompt_context_sections(
            allow_tool_call=True,
            profile_user_id="alice",
            session_id="s1",
            domain_profile_id="desktop_pet",
            capability_selection=sel_turn4,
        )
        self.assertIn("【可按需加载的 Skills", sections_turn4["catalog_context"])
        self.assertIn("alpha-skill", sections_turn4["catalog_context"])

    def test_manage_tool_exposure_upgrade_load_failure_surfaces_rejected_status_and_reason(self) -> None:
        import os
        from unittest.mock import patch
        from companion_v01.tools.exposure.session_preferences import (
            bind_cabinet_handler,
            read_session_preferences,
        )

        _write_skill(
            self.managed,
            "alpha-skill",
            "Alpha workflow",
            "Follow alpha resident workflow carefully with detailed instructions.",
            required_tools=("demo.alpha",),
        )
        alpha = _DependentToolHandler("demo.alpha", "Alpha tool", usage_guide_text="Alpha tool guide.")
        cabinet_dir = self.root / "cabinet_cas_fail"
        coords = {"profile_user_id": "alice", "session_id": "s1", "character_pack_id": "cecilia"}

        disc, cat = build_capability_discovery_handlers(
            {"demo.alpha": alpha},
            profile_user_id="alice",
            session_id="s1",
            character_pack_id="cecilia",
            skill_registry=self.registry,
        )
        base_sel = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted({"demo.alpha", *disc.keys()})),
            module_names=(),
            schema_tool_names=tuple(sorted(disc.keys())),
            resolved_handlers={"demo.alpha": alpha, **disc},
            capability_catalog=cat,
            exposure_modes={"demo.alpha": "on_demand"},
        )
        bound = bind_cabinet_handler(
            base_sel,
            base_dir=cabinet_dir,
            storage_profile_user_id="alice",
            memory_coordinates=coords,
            published_modes=dict(base_sel.exposure_modes),
            publication={"mode": "memcore_snapshot", "boundary": "next_rebuild"},
        )
        ctx = ToolExecutionContext(
            profile_user_id="alice",
            session_id="s1",
            now_ts=1,
            visual_payload={},
            capability_selection=bound,
        )

        # Upgrade succeeds in saving preference, while bundle load fails under 64-byte budget -> explicit load_status/load_reason
        with patch.dict(os.environ, {"AKANE_CAPABILITY_LOAD_MAX_BYTES": "64"}, clear=False):
            res = bound.resolved_handlers[MANAGE_TOOL_EXPOSURE_TOOL_ID].execute(
                call={
                    "type": MANAGE_TOOL_EXPOSURE_TOOL_ID,
                    "action": "set",
                    "capability_ids": ["skill:alpha-skill"],
                    "mode": "resident",
                },
                context=ctx,
            )
        payload = json.loads(res.followup_context)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "updated")
        self.assertEqual(payload["accepted_ids"], [])
        self.assertEqual(payload["load_status"], "rejected")
        self.assertEqual(payload["load_reason"], "capability_load_budget_exceeded")
        self.assertIn("64 字节", payload["load_recovery_hint"])
        self.assertIn("不得拆分依赖", payload["load_recovery_hint"])
        self.assertEqual(res.tool_instruction_documents, [])
        # Preference was saved independently without rollback
        saved = read_session_preferences(
            base_dir=cabinet_dir,
            profile_user_id="alice",
            memory_coordinates=coords,
        )
        self.assertEqual(saved, {"skill:alpha-skill": "resident"})


if __name__ == "__main__":
    unittest.main()
