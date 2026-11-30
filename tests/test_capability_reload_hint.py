"""Real MemCore + ToolContext + prompt reload-index tests across compaction and permissions."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import tempfile
from unittest import TestCase, mock

from capcore import CapabilityResult, CapabilityToolSpec
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.memcore_integration.projection.tool_instructions import KIND as TOOL_INSTRUCTION_KIND
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.prompts.context.budget import _trim_oldest_provider_history_group
from companion_v01.prompts.context.composition import build_generation_context
from companion_v01.prompts.context.memory_projection import MemoryProjectionView, _build_memcore_provider_history
from companion_v01.prompts.context.tool_context import (
    CAPABILITY_RELOAD_MARKER,
    ToolContext,
    prepare_capability_reload_hint,
)
from companion_v01.prompts.contracts import (
    ContextEnvironment,
    ContextMaterials,
    ContextRequest,
    ExtraContextSections,
)
from companion_v01.prompts.contributions import MaterializedPromptContexts
from companion_v01.prompts.domains import DomainProfile
from companion_v01.prompts.profiles import PromptProfile
from companion_v01.skills.registry import SkillRegistry
from companion_v01.tools.contracts import BaseToolHandler, ToolExecutionContext, ToolExecutionResult
from companion_v01.tools.exposure.discovery import CapabilityDiscoveryCatalog, build_capability_discovery_handlers
from companion_v01.tools.exposure.models import CapabilitySelection
from companion_v01.tools.exposure.planner import plan_capability_load
from companion_v01.tools.handlers.skills import LoadSkillToolHandler
from tests.support.memcore import _FakeEmbeddingProvider, _FakeLLM


class _DemoTool(BaseToolHandler):
    def __init__(self, tool_type: str, *, contract_revision: str = "v1") -> None:
        self.tool_type = tool_type
        self.contract_revision = contract_revision

    def tool_spec(self) -> CapabilityToolSpec:
        return CapabilityToolSpec(
            capability_id=self.tool_type,
            display_name=self.tool_type,
            description=f"demo tool {self.tool_type} ({self.contract_revision})",
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            risk="low",
            confirm="never",
            effects=(),
            visible_in=("desktop", "qq", "web"),
        )

    def usage_guide(self) -> str:
        return f"guide for {self.tool_type} {self.contract_revision}"

    def execute(self, *, call: dict, context: ToolExecutionContext) -> ToolExecutionResult:
        return ToolExecutionResult(
            tool_type=self.tool_type,
            capability_result=CapabilityResult(status="ok", content={"tool": self.tool_type}),
            followup_context='{"status":"ok"}',
        )


def _write_skill(root: Path, name: str, body: str, *, required_tools: tuple[str, ...] = ()) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    req_block = ""
    if required_tools:
        req_block = "metadata:\n  required_tools:\n" + "".join(f"    - {item}\n" for item in required_tools)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        f"description: skill {name}\n"
        f"{req_block}"
        "---\n\n"
        f"{body}\n",
        encoding="utf-8",
    )
    return skill_dir


def _build_environment(*, effective_allow_tool_call: bool = True, client_mode: ClientMode = ClientMode.DESKTOP_PET) -> ContextEnvironment:
    prompt_builder = SimpleNamespace(
        build_generation_context=lambda **kwargs: {
            "system_prompt": "sys",
            "user_prompt": "usr",
            "history_turns": list(kwargs.get("history_turns") or []),
            "ephemeral_turns": [],
            "post_user_turns": [],
        }
    )
    client_context = ClientProtocolContext(
        requested_mode=client_mode,
        effective_mode=client_mode,
    )
    return ContextEnvironment(
        client_context=client_context,
        care_enabled=False,
        prompt_builder=prompt_builder,
        prompt_profile=PromptProfile(id="default", mode=client_mode),
        domain_profile=DomainProfile(id="default", enabled=False),
        domain_profile_context="",
        tool_capability_available=effective_allow_tool_call,
        effective_allow_tool_call=effective_allow_tool_call,
        debug_enabled=False,
        resource_manifest=None,
        manifest=None,
        desktop_pet_character_only=False,
        character_pack_persona_enabled=False,
    )


def _empty_materials() -> ContextMaterials:
    return ContextMaterials(
        memory_text="",
        persona_context={},
        current_visual_context="",
        resource_context="",
        visual_defaults={},
        extra=ExtraContextSections(
            materialized=MaterializedPromptContexts(sections=(), skipped_event_backed=()),
            audit_sections=[],
            stable="",
            volatile="",
        ),
        mode_prompt_override="",
        system_prompt_override="",
    )


class CapabilityReloadHintTests(TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.db_path = base / "memory.db"
        self.bundled_skills = base / "bundled_skills"
        self.managed_skills = base / "managed_skills"
        self.exec_root = base / "exec"
        self.bundled_skills.mkdir(parents=True, exist_ok=True)
        self.managed_skills.mkdir(parents=True, exist_ok=True)
        self.exec_root.mkdir(parents=True, exist_ok=True)

        _write_skill(self.managed_skills, "alpha_skill", "# Alpha Skill\nDo alpha carefully.", required_tools=("demo.alpha",))
        _write_skill(self.managed_skills, "hidden_skill", "# Hidden Skill\nCatalog-only instructions.", required_tools=("demo.beta",))
        self.skill_registry = SkillRegistry(
            bundled_root=self.bundled_skills,
            managed_root=self.managed_skills,
            execution_workspace_root=self.exec_root,
        )

        self.scope = dict(profile_user_id="alice", session_id="s1", character_pack_id="a")
        self.manager = MemcoreManager(
            backend="memcore",
            storage_path=self.db_path,
            visible_scope="conversation",
            enable_flavor=True,
            shadow_compare=False,
            llm=_FakeLLM(),
            embedding_provider=_FakeEmbeddingProvider(),
        )
        self.addCleanup(self.manager.close)
        self.system = self.manager._get_system_or_none(operation="test", **self.scope)

        self.live_handlers: dict[str, BaseToolHandler] = {
            "demo.alpha": _DemoTool("demo.alpha", contract_revision="r1"),
            "demo.beta": _DemoTool("demo.beta", contract_revision="r1"),
            "demo.legacy": _DemoTool("demo.legacy", contract_revision="r1"),
        }
        self.execution_allowlist: frozenset[str] | None = None
        self.effective_allow_tool_call = True
        self.exposure_modes: dict[str, str] = {
            "demo.alpha": "on_demand",
            "demo.beta": "on_demand",
            "demo.legacy": "on_demand",
            "skill:alpha_skill": "on_demand",
            "skill:hidden_skill": "catalog_only",
        }
        # Only on_demand skills appear in prompt_catalog_projection; catalog_only
        # hidden_skill is intentionally omitted from skill_catalog_entries!
        self.prompt_skill_entries = {
            "alpha_skill": {
                "description": "skill alpha_skill",
                "revision": self.skill_registry.snapshot().by_name()["alpha_skill"].revision,
                "required_tools": ["demo.alpha"],
            }
        }
        self.current_handler_probe_calls: list[str] = []

    def _build_catalog(self) -> tuple[CapabilityDiscoveryCatalog, dict[str, BaseToolHandler]]:
        def refresh():
            cat, _ = self._build_catalog()
            return cat

        def resolve_handler(name: str):
            self.current_handler_probe_calls.append(name)
            return self.live_handlers.get(name)

        all_handlers: dict[str, BaseToolHandler] = dict(self.live_handlers)
        all_handlers["load_skill"] = LoadSkillToolHandler(registry=self.skill_registry)
        discovery_handlers, catalog = build_capability_discovery_handlers(
            all_handlers,
            profile_user_id=self.scope["profile_user_id"],
            session_id=self.scope["session_id"],
            client_mode="desktop_pet",
            refresh=refresh,
            resolve_handler=resolve_handler,
            skill_registry=self.skill_registry,
        )
        return catalog, {**all_handlers, **discovery_handlers}

    def _build_exposure(
        self,
        projection: MemoryProjectionView,
        *,
        client_mode: ClientMode = ClientMode.DESKTOP_PET,
        allow_tool_call: bool | None = None,
    ) -> tuple[ToolContext, ContextEnvironment, ContextRequest]:
        catalog, all_handlers = self._build_catalog()
        allow_tools = self.effective_allow_tool_call if allow_tool_call is None else allow_tool_call
        env = _build_environment(effective_allow_tool_call=allow_tools, client_mode=client_mode)
        selection = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(sorted(all_handlers.keys())),
            module_names=(),
            resolved_handlers=all_handlers,
            capability_catalog=catalog,
            exposure_modes=dict(self.exposure_modes),
            execution_allowlist=self.execution_allowlist,
        )
        request = ContextRequest(
            session_id=self.scope["session_id"],
            user_message="continue",
            recent_raw=[],
            confirmed_snippets=[],
            now_ts=100,
            profile_user_id=self.scope["profile_user_id"],
            character_pack_id=self.scope["character_pack_id"],
            client_context=env.client_context,
            current_user_source_id=projection.current_source_id,
        )
        engine = SimpleNamespace(
            memcore_manager=self.manager,
            llm=SimpleNamespace(chat_provider_protocol=lambda **_kwargs: "native_openai"),
            _get_skill_registry=lambda: self.skill_registry,
        )
        exposure = ToolContext.__new__(ToolContext)
        exposure.engine = engine
        exposure.request = request
        exposure.environment = env
        exposure.projection = projection
        exposure.native_tools = []
        exposure.block_reader = None
        exposure.capability_selection = selection
        exposure.desired_capability_selection = selection
        exposure.current_plugin_blocks = ()
        exposure.published_plugin_blocks = ()
        exposure.exposure_lifecycle = {"ok": True, "status": "immediate", "reason": "test"}
        exposure.exposure_supported = True
        exposure.capability_catalog_context = ""
        exposure.execution_context = ""
        exposure.execution_stable_context = ""
        exposure.working_directory_prefix = ""
        exposure.tool_prompt_context = ""
        exposure.skill_catalog_entries = dict(self.prompt_skill_entries)
        exposure.capability_catalog_lifecycle_enabled = False
        exposure.capability_catalog_lifecycle = {"ok": True, "status": "skipped", "reason": "test"}
        return exposure, env, request

    def _read_projection_view(
        self,
        *,
        current_source_id: str,
        client_mode: str = "desktop_pet",
        generation_delta: int = 0,
    ) -> MemoryProjectionView:
        engine = SimpleNamespace(
            memcore_manager=self.manager,
            llm=SimpleNamespace(chat_provider_protocol=lambda **_kwargs: "native_openai"),
        )
        if generation_delta:
            original_get_gens = self.system.store.get_conversation_generations

            def bumped_generations(**kwargs):
                compaction_gen, proj_gen = original_get_gens(**kwargs)
                return compaction_gen + generation_delta, proj_gen

            ctx = mock.patch.object(self.system.store, "get_conversation_generations", side_effect=bumped_generations)
        else:
            ctx = nullcontext()
        with ctx:
            surface = _build_memcore_provider_history(
                engine,
                **self.scope,
                current_source_id=current_source_id,
                tool_instruction_client_mode=client_mode,
                chat_model_override="",
            )
        self.assertTrue(surface["ok"], surface)
        view = MemoryProjectionView(
            excluded_prompt_sources=set(),
            current_record={"source_id": current_source_id},
            current_source_id=current_source_id,
            current_message_text="continue",
            raw_records=[],
            provider_projection=surface,
            projection_read_active=True,
            projection_migration_window=False,
            projection_authoritative=True,
            projection_recovery_failure=None,
            event_timeline_authoritative=True,
        )
        view.prepare_turns(
            ContextRequest(
                session_id=self.scope["session_id"],
                user_message="continue",
                recent_raw=[],
                confirmed_snippets=[],
                now_ts=100,
                profile_user_id=self.scope["profile_user_id"],
                character_pack_id=self.scope["character_pack_id"],
            )
        )
        return view

    def _append_bundle(self, targets: list[str], *, anchor: str = "turn1-input", client_mode: str = "desktop_pet"):
        catalog, _ = self._build_catalog()
        planned = plan_capability_load(targets, catalog=catalog, skill_registry=self.skill_registry)
        self.assertEqual(planned["status"], "ok", planned)
        receipt = self.manager.append_tool_instructions(
            documents=planned["documents"],
            anchor_source_id=anchor,
            client_mode=client_mode,
            **self.scope,
        )
        self.assertTrue(receipt["ok"], receipt)
        return receipt

    def test_real_memcore_compaction_invalidation_partial_reload_and_ephemeral_only(self):
        opened = self.manager.begin_input_turn({"source_id": "turn1-input", "raw_text": "help"}, **self.scope)
        self.assertTrue(opened["ok"], opened)
        turn1 = opened["turn_id"]

        # Load bundle (alpha_skill -> demo.alpha, hidden_skill [catalog_only] -> demo.beta)
        self._append_bundle(["skill:alpha_skill", "skill:hidden_skill"], anchor="turn1-input")
        # Also append a legacy tool instruction document
        legacy_doc = {
            "capability_id": "demo.legacy",
            "description": "legacy desc",
            "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        }
        legacy_receipt = self.manager.append_tool_instructions(
            documents=[legacy_doc], anchor_source_id="turn1-input", client_mode="desktop_pet", **self.scope
        )
        self.assertTrue(legacy_receipt["ok"], legacy_receipt)

        # Before compaction: everything is visible verbatim -> NO reload hint
        # (including legacy visible doc: must NOT false-trigger [revision_updated]).
        view_same_gen = self._read_projection_view(current_source_id="turn1-input", generation_delta=0)
        exposure, env, request = self._build_exposure(view_same_gen)
        self.assertIsNone(prepare_capability_reload_hint(view_same_gen, exposure))
        # Efficiency check: catalog.current() ran once, never per-item current_handler probe.
        self.assertEqual(self.current_handler_probe_calls, [])

        # Cross compaction generation: old instructions are filtered out of surface,
        # yet open turn retains loaded capabilities -> reload hint must list all 5 exact items
        # (including catalog_only hidden_skill!).
        view_next_gen = self._read_projection_view(current_source_id="turn1-input", generation_delta=1)
        exposure_next, env_next, req_next = self._build_exposure(view_next_gen)
        hint = prepare_capability_reload_hint(view_next_gen, exposure_next)
        self.assertIsNotNone(hint)
        text = hint["content"]
        self.assertIn(CAPABILITY_RELOAD_MARKER, text)
        self.assertIn("使用 capability_load 重新加载", text)
        self.assertIn("skill:<name>", text)
        self.assertIn("兼容旧入口 load_skill", text)
        self.assertIn("- skill: alpha_skill", text)
        self.assertIn("- skill: hidden_skill", text)
        self.assertIn("- tool: demo.alpha", text)
        self.assertIn("- tool: demo.beta", text)
        self.assertIn("- tool: demo.legacy", text)

        # Verify build_generation_context places the hint ONLY in ephemeral_turns,
        # never mutating durable MemCore entries.
        before_entries = len(self.system.store.get_turn_entries(namespace=self.system.namespace, turn_id=turn1))
        gen_ctx = build_generation_context(
            exposure_next.engine,
            req_next,
            env_next,
            view_next_gen,
            _empty_materials(),
            exposure_next,
        )
        self.assertTrue(any(CAPABILITY_RELOAD_MARKER in str(t.get("content") or "") for t in gen_ctx["ephemeral_turns"]))
        self.assertNotIn(CAPABILITY_RELOAD_MARKER, str(gen_ctx["history_turns"]))
        after_entries = len(self.system.store.get_turn_entries(namespace=self.system.namespace, turn_id=turn1))
        self.assertEqual(before_entries, after_entries)

        # Partial reload in the new generation: reload only tool:demo.alpha at generation + 1;
        # demo.alpha becomes visible again so only the remaining 4 items should be hinted.
        original_get_gens = self.system.store.get_conversation_generations
        with mock.patch.object(
            self.system.store,
            "get_conversation_generations",
            side_effect=lambda **kw: (original_get_gens(**kw)[0] + 1, original_get_gens(**kw)[1]),
        ):
            self._append_bundle(["tool:demo.alpha"], anchor="turn1-input")
        view_partial = self._read_projection_view(current_source_id="turn1-input", generation_delta=1)
        exposure_partial, _, _ = self._build_exposure(view_partial)
        partial_hint = prepare_capability_reload_hint(view_partial, exposure_partial)
        self.assertIsNotNone(partial_hint)
        partial_text = partial_hint["content"]
        self.assertNotIn("- tool: demo.alpha", partial_text)
        self.assertIn("- skill: alpha_skill", partial_text)
        self.assertIn("- skill: hidden_skill", partial_text)
        self.assertIn("- tool: demo.beta", partial_text)
        self.assertIn("- tool: demo.legacy", partial_text)

        # Cross-client isolation: qq_text has no loads in this open turn -> None.
        view_qq = self._read_projection_view(current_source_id="turn1-input", client_mode="qq_text", generation_delta=1)
        exposure_qq, _, _ = self._build_exposure(view_qq, client_mode=ClientMode.QQ_TEXT)
        self.assertIsNone(prepare_capability_reload_hint(view_qq, exposure_qq))

        # New turn isolation: close turn1 and open turn2 -> turn2 must NOT inherit turn1 loads.
        done = self.manager.complete_input_turn(
            turn_id=turn1,
            assistant_record={"source_id": "turn1-done", "content": "ok"},
            memory_metadata={},
            provider_profile="native_openai",
            provider_projection={"role": "assistant", "content": "ok"},
            **self.scope,
        )
        self.assertTrue(done["ok"], done)
        opened2 = self.manager.begin_input_turn({"source_id": "turn2-input", "raw_text": "next"}, **self.scope)
        self.assertTrue(opened2["ok"], opened2)
        view_turn2 = self._read_projection_view(current_source_id="turn2-input", generation_delta=1)
        exposure_turn2, _, _ = self._build_exposure(view_turn2)
        self.assertIsNone(prepare_capability_reload_hint(view_turn2, exposure_turn2))

    def test_measured_tool_cards_do_not_hide_loaded_instructions_or_trigger_reload(self):
        from memcore import ChatContextSnapshot

        opened = self.manager.begin_input_turn({"source_id": "card-input", "raw_text": "work"}, **self.scope)
        self.assertTrue(opened["ok"], opened)
        self._append_bundle(["skill:alpha_skill"], anchor="card-input")
        observation = "large tool output " * 200
        recorded = self.manager.record_tool_batch(
            turn_id=opened["turn_id"],
            exchanges=[{"tool_call_id": "card-call", "tool_name": "lookup", "tool_input": {"q": "a"},
                        "result": observation, "timestamp": 101, "source_id_prefix": "card-call"}],
            **self.scope,
        )
        self.assertTrue(recorded["ok"], recorded)
        before = self._read_projection_view(current_source_id="card-input")
        loaded = before.provider_projection["open_turn_loaded_capabilities"]
        self.assertTrue(loaded)
        self.assertTrue(all(item["visible_in_surface"] for item in loaded))
        self.assertIn(observation, str(before.effective_post_user_turns))

        profile = "openai_chat"
        projection = self.system.build_context_projection(provider_profile=profile)
        measurement = ChatContextSnapshot(
            profile, projection.payloads, tuple(item.source_ids for item in projection.messages), object(),
            projection_generations=(projection.compaction_generation, projection.projection_generation),
        )
        self.system.capture_chat_context(measurement)
        self.assertTrue(self.system.report_chat_input_usage(measurement, self.system.config.tool_card_input_token_trigger))
        self.system.config.compaction_request_mode = "independent"
        with mock.patch.object(self.manager.llm, "call_memcore_json", create=True,
                               return_value={"tool_card_handoff": "The tool observation is available for readback."}) as summary:
            stats = self.manager.compact_due_sync(provider_profile=profile, **self.scope)["stats"]
        self.assertEqual((stats["status"], stats["compaction_stage"]), ("compacted", "tool_cards"), stats)
        self.assertEqual(stats["summary_request_mode"], "independent", stats)
        summary.assert_called_once()

        after = self._read_projection_view(current_source_id="card-input")
        self.assertIn("[compact_reloadable]", str(after.effective_post_user_turns))
        self.assertNotIn(observation, str(after.effective_post_user_turns))
        self.assertEqual(after.provider_projection["open_turn_loaded_capabilities"], loaded)
        exposure, _, _ = self._build_exposure(after)
        self.assertIsNone(prepare_capability_reload_hint(after, exposure))

    def test_revision_update_and_budget_head_trimming_detection(self):
        opened = self.manager.begin_input_turn({"source_id": "rev-input", "raw_text": "check rev"}, **self.scope)
        self.assertTrue(opened["ok"], opened)
        self._append_bundle(["skill:alpha_skill"], anchor="rev-input")

        # Mutate live tool & skill revisions while generation 0 instructions remain visible
        self.live_handlers["demo.alpha"] = _DemoTool("demo.alpha", contract_revision="r2")
        _write_skill(self.managed_skills, "alpha_skill", "# Alpha Skill v2\nUpdated steps.", required_tools=("demo.alpha",))

        view = self._read_projection_view(current_source_id="rev-input", generation_delta=0)
        exposure, _, _ = self._build_exposure(view)
        hint = prepare_capability_reload_hint(view, exposure)
        self.assertIsNotNone(hint)
        self.assertIn("- skill: alpha_skill [revision_updated]", hint["content"])
        self.assertIn("- tool: demo.alpha [revision_updated]", hint["content"])

        # Restore matching revisions, then simulate emergency budget trimming removing
        # the surviving history group containing the visible instruction source_id.
        self.live_handlers["demo.alpha"] = _DemoTool("demo.alpha", contract_revision="r1")
        _write_skill(self.managed_skills, "alpha_skill", "# Alpha Skill\nDo alpha carefully.", required_tools=("demo.alpha",))
        entry = self.system.store.get_turn_entries(
            namespace=self.system.namespace,
            turn_id=opened["turn_id"],
            kinds=(TOOL_INSTRUCTION_KIND,),
        )[0]
        synthetic_surface = {
            "history_turns": [
                {"role": "user", "content": "loaded manual"},
                {"role": "user", "content": "later turn"},
            ],
            "history_message_source_ids": [[entry.source_id], ["later-src"]],
            "open_turn_loaded_capabilities": [
                {
                    "kind": "tool",
                    "id": "demo.alpha",
                    "loaded_revision": "r1",
                    "visible_entries": [{"source_id": entry.source_id, "revision": "r1"}],
                    "visible_revisions": ["r1"],
                    "visible_in_surface": True,
                }
            ],
        }
        # Re-read live revision from catalog so r1 matches live_tools["demo.alpha"]
        catalog, _ = self._build_catalog()
        r1_fp = catalog.snapshot("demo.alpha")["fingerprint"]
        synthetic_surface["open_turn_loaded_capabilities"][0]["loaded_revision"] = r1_fp
        synthetic_surface["open_turn_loaded_capabilities"][0]["visible_entries"][0]["revision"] = r1_fp
        synthetic_surface["open_turn_loaded_capabilities"][0]["visible_revisions"] = [r1_fp]

        trimmed_view = MemoryProjectionView(
            excluded_prompt_sources=set(),
            current_record={},
            current_source_id="cur",
            current_message_text="cur",
            raw_records=[],
            provider_projection=synthetic_surface,
            projection_read_active=True,
            projection_migration_window=False,
            projection_authoritative=True,
            projection_recovery_failure=None,
            event_timeline_authoritative=True,
            authoritative_history_turns=list(synthetic_surface["history_turns"]),
        )
        exposure_trim, _, _ = self._build_exposure(trimmed_view)
        self.assertIsNone(prepare_capability_reload_hint(trimmed_view, exposure_trim))
        removed = _trim_oldest_provider_history_group(trimmed_view.authoritative_history_turns)
        self.assertEqual(removed, 1)
        hint_after_trim = prepare_capability_reload_hint(trimmed_view, exposure_trim)
        self.assertIsNotNone(hint_after_trim)
        self.assertIn("- tool: demo.alpha", hint_after_trim["content"])

    def test_authorization_and_permission_filtering_never_leaks_revoked_items(self):
        opened = self.manager.begin_input_turn({"source_id": "perm-input", "raw_text": "perm"}, **self.scope)
        self.assertTrue(opened["ok"], opened)
        self._append_bundle(["skill:alpha_skill", "skill:hidden_skill"], anchor="perm-input")
        view = self._read_projection_view(current_source_id="perm-input", generation_delta=1)

        # 1. effective_allow_tool_call=False -> None
        exposure_disabled, _, _ = self._build_exposure(view, allow_tool_call=False)
        self.assertIsNone(prepare_capability_reload_hint(view, exposure_disabled))

        # 2. Tool removed from live handlers -> tool AND dependent skill both filtered out
        removed_beta = self.live_handlers.pop("demo.beta")
        exposure_missing_tool, _, _ = self._build_exposure(view)
        hint_missing_tool = prepare_capability_reload_hint(view, exposure_missing_tool)
        self.assertIsNotNone(hint_missing_tool)
        self.assertNotIn("demo.beta", hint_missing_tool["content"])
        self.assertNotIn("hidden_skill", hint_missing_tool["content"])
        self.assertIn("- tool: demo.alpha", hint_missing_tool["content"])
        self.assertIn("- skill: alpha_skill", hint_missing_tool["content"])
        self.live_handlers["demo.beta"] = removed_beta

        # 3. execution_allowlist excludes demo.alpha -> demo.alpha & alpha_skill both hidden
        self.execution_allowlist = frozenset({"capability_load", "load_skill", "demo.beta"})
        exposure_narrow, _, _ = self._build_exposure(view)
        hint_narrow = prepare_capability_reload_hint(view, exposure_narrow)
        self.assertIsNotNone(hint_narrow)
        self.assertNotIn("demo.alpha", hint_narrow["content"])
        self.assertNotIn("alpha_skill", hint_narrow["content"])
        self.assertIn("- tool: demo.beta", hint_narrow["content"])
        self.assertIn("- skill: hidden_skill", hint_narrow["content"])

        # 4. capability_load excluded from execution_allowlist -> tools not loadable,
        #    and catalog-only demo.beta skill dependency cannot be satisfied via capability_load?
        #    Wait: demo.beta IS in ready_tools (execution_allowlist), so hidden_skill stays only if
        #    load_skill is allowed; if load_skill is also excluded, nothing remains.
        self.execution_allowlist = frozenset({"load_skill", "demo.alpha"})
        exposure_no_cap_load, _, _ = self._build_exposure(view)
        hint_no_cap_load = prepare_capability_reload_hint(view, exposure_no_cap_load)
        self.assertIsNotNone(hint_no_cap_load)
        self.assertNotIn("- tool:", hint_no_cap_load["content"])
        self.assertIn("- skill: alpha_skill", hint_no_cap_load["content"])

        self.execution_allowlist = frozenset({"capability_load", "demo.alpha"})
        exposure_no_load_skill, _, _ = self._build_exposure(view)
        hint_no_load_skill = prepare_capability_reload_hint(view, exposure_no_load_skill)
        self.assertIsNotNone(hint_no_load_skill)
        self.assertNotIn("- skill:", hint_no_load_skill["content"])
        self.assertIn("- tool: demo.alpha", hint_no_load_skill["content"])

        # 4b. capability_load-only (load_skill absent from tool_names, no narrow allowlist):
        # unified capability_load still supports skill:<name>, and hint omits retired load_skill.
        self.execution_allowlist = None
        exposure_cap_only, _, _ = self._build_exposure(view)
        cap_only_selection = replace(
            exposure_cap_only.capability_selection,
            tool_names=tuple(name for name in exposure_cap_only.capability_selection.tool_names if name != "load_skill"),
        )
        exposure_cap_only.capability_selection = cap_only_selection
        hint_cap_only = prepare_capability_reload_hint(view, exposure_cap_only)
        self.assertIsNotNone(hint_cap_only)
        self.assertIn("- skill: alpha_skill", hint_cap_only["content"])
        self.assertIn("- tool: demo.alpha", hint_cap_only["content"])
        self.assertIn("使用 capability_load 重新加载", hint_cap_only["content"])
        self.assertNotIn("load_skill", hint_cap_only["content"])

        # 5. projection_recovery_failure -> None
        self.execution_allowlist = None
        recovered_view = replace(view, projection_recovery_failure={"status": "current_turn_recovery", "reason": "x"})
        exposure_ok, _, _ = self._build_exposure(recovered_view)
        self.assertIsNone(prepare_capability_reload_hint(recovered_view, exposure_ok))

    def test_bounded_output_caps_at_24_and_marks_incomplete(self):
        for idx in range(30):
            name = f"demo.tool_{idx:02d}"
            self.live_handlers[name] = _DemoTool(name, contract_revision="r1")
        view = MemoryProjectionView(
            excluded_prompt_sources=set(),
            current_record={},
            current_source_id="x",
            current_message_text="x",
            raw_records=[],
            provider_projection={
                "open_turn_loaded_capabilities": [
                    {
                        "kind": "tool",
                        "id": f"demo.tool_{idx:02d}",
                        "loaded_revision": "r1",
                        "visible_entries": [],
                        "visible_revisions": [],
                        "visible_in_surface": False,
                    }
                    for idx in range(30)
                ]
            },
            projection_read_active=True,
            projection_migration_window=False,
            projection_authoritative=True,
            projection_recovery_failure=None,
            event_timeline_authoritative=True,
        )
        exposure, _, _ = self._build_exposure(view)
        hint = prepare_capability_reload_hint(view, exposure)
        self.assertIsNotNone(hint)
        lines = hint["content"].splitlines()
        item_lines = [line for line in lines if line.startswith("- tool: ")]
        self.assertEqual(len(item_lines), 24)
        self.assertIn("仅展示前 24/30 项，其余 6 项已省略", hint["content"])
        self.assertIn("此提示不保证历史已加载清单完整", hint["content"])
        self.assertIn("capability_list 仅可浏览当前可用能力目录，无法据此恢复被省略的已加载记录", hint["content"])
