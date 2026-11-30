"""Generation-frozen tool exposure and capability catalog reconciliation."""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from typing import Any

from ...tools.exposure.discovery import PromptSkillSample
from ...tools.protocol import native as tool_native
from ..contracts import ContextEnvironment, ContextRequest
from .memory_projection import MemoryProjectionView, _memory_backend, _projection_failure_context
from .tool_catalog import _shape_capability_catalog_projection, _visible_projection_source_ids

logger = logging.getLogger("akane.local_timing")
SLOW_LOCAL_MS = 150.0


def _measure(section: str, call):
    """Run one local preparation step and name it when it costs real time."""

    started = time.perf_counter()
    try:
        return call()
    finally:
        elapsed = (time.perf_counter() - started) * 1000
        if elapsed >= SLOW_LOCAL_MS:
            logger.info("local_slow section=tool_context:%s ms=%.1f", section, elapsed)


class ToolContext:
    def __init__(
        self, engine: Any, request: ContextRequest, environment: ContextEnvironment, projection: MemoryProjectionView
    ):
        self.engine = engine
        self.request = request
        self.environment = environment
        self.projection = projection
        self.native_tools: list[dict[str, Any]] = []
        self.block_reader = getattr(self.environment.prompt_builder, "_registered_stable_system_blocks", None)
        self.capability_selection, self.current_plugin_blocks = self._read_current_exposure()
        self.desired_capability_selection = self.capability_selection
        self.published_plugin_blocks = self.current_plugin_blocks
        self.exposure_lifecycle = {"ok": True, "status": "immediate", "reason": "memcore_authority_required"}
        self.exposure_supported = bool(
            _memory_backend() == "memcore"
            and self.projection.projection_read_active
            and self.projection.projection_authoritative
            and self.projection.projection_recovery_failure is None
            and "compaction_generation" in self.projection.provider_projection
            and (
                not self.environment.tool_capability_available
                or self.capability_selection.capability_catalog is not None
            )
        )

    def prepare(self) -> dict[str, Any] | None:
        _measure("synchronize_exposure", self.synchronize_exposure)
        if not self.exposure_lifecycle.get("ok"):
            return _projection_failure_context(self.exposure_lifecycle, prompt_scope=self.request.prompt_scope)
        _measure("build_native_exposure", self._build_native_exposure)
        _measure("prepare_sections", self._prepare_sections)
        _measure("synchronize_catalog", lambda: self.synchronize_catalog(exposure_prepared=True))
        failure = self.failure_context()
        if failure is not None:
            return failure
        if not self.capability_catalog_lifecycle_enabled:
            self.shape_projection()
        return None

    def failure_context(self) -> dict[str, Any] | None:
        if not self.exposure_lifecycle.get("ok"):
            return _projection_failure_context(self.exposure_lifecycle, prompt_scope=self.request.prompt_scope)
        if (
            self.exposure_supported
            and self.capability_catalog_lifecycle_enabled
            and not self.capability_catalog_lifecycle.get("ok")
        ):
            return _projection_failure_context(
                self.capability_catalog_lifecycle, prompt_scope=self.request.prompt_scope
            )
        return None

    def shape_projection(self) -> None:
        if not (self.projection.projection_authoritative and self.projection.projection_read_active):
            return
        shaped, base = _shape_capability_catalog_projection(
            self.projection.provider_projection,
            compaction_generation=int(self.projection.provider_projection.get("compaction_generation") or 0),
            client_scope=self.catalog_client_scope,
        )
        self.projection.provider_projection = shaped
        if base:
            self.capability_catalog_context = base

    def _read_current_exposure(self):
        # Allocate anew when compaction reloads authority. Never publish this sample with the selection.
        self._prompt_skill_sample = PromptSkillSample()
        selection = self.resolve_current_selection(
            self.engine, self.request, self.environment, prompt_skill_sample=self._prompt_skill_sample,
        )
        blocks = tuple(self.block_reader()) if callable(self.block_reader) else ()
        return selection, blocks

    @staticmethod
    def resolve_current_selection(engine, request, environment, *, prompt_skill_sample: PromptSkillSample | None = None):
        """Resolve live authority without publishing prompt or exposure state."""
        coordinates = request.tool_coordinates
        capability_selection = (
            engine._resolve_capability_selection(
                client_context=environment.client_context,
                profile_user_id=coordinates["profile_user_id"],
                session_id=coordinates["session_id"],
                domain_profile_id=environment.domain_profile.id,
                intent_text=request.user_message,
                authorization_profile_user_id=request.authorization_profile_user_id,
                character_pack_id=coordinates["character_pack_id"],
                prompt_skill_sample=prompt_skill_sample,
            )
            if environment.tool_capability_available
            else None
        )
        if capability_selection is not None and request.agent_config is not None:
            from ...agent.subagents.preferences import project_work_style
            capability_selection = project_work_style(capability_selection)
        if capability_selection is not None:
            from ...tools.exposure.session_preferences import read_session_preferences
            from ...tools.exposure.projection import apply_exposure_modes
            overrides = read_session_preferences(
                base_dir=getattr(engine, "capability_config_base_dir", None),
                profile_user_id=coordinates["profile_user_id"],
                memory_coordinates={"profile_user_id": request.profile_user_id,
                                    "session_id": request.session_id,
                                    "character_pack_id": request.character_pack_id},
            )
            effective_overrides = dict(overrides)
            collaboration = getattr(engine, "collaboration", None)
            if (
                collaboration is not None
                and "agent_room" in capability_selection.exposure_modes
                and "agent_room" not in overrides
                and "tool:agent_room" not in overrides
                and collaboration.should_auto_expose_room_tool(
                    request,
                    client_mode=str(environment.client_context.effective_mode.value),
                )
            ):
                effective_overrides["agent_room"] = "resident"
            capability_selection = apply_exposure_modes(capability_selection, effective_overrides)
        activity = (request.request_projection_state or {}).get("_initiative_activity")
        if capability_selection is not None and activity is not None and activity["read_only"]:
            from dataclasses import replace
            ceiling = set(capability_selection.tool_names if capability_selection.execution_allowlist is None
                          else capability_selection.execution_allowlist)
            capability_selection = replace(capability_selection,
                execution_allowlist=frozenset(ceiling.intersection(activity["allowed_tools"])))
        return capability_selection

    def _memory_coordinates(self):
        return {"profile_user_id": self.request.profile_user_id, "session_id": self.request.session_id,
                "character_pack_id": self.request.character_pack_id}

    def synchronize_exposure(self) -> None:
        if self.exposure_supported:
            # Compaction may await an external summary while providers/settings
            # change. A newly published generation must sample current authority.
            if self.exposure_lifecycle.get("compaction_generation") is not None:
                self.desired_capability_selection, self.current_plugin_blocks = self._read_current_exposure()
            from ...tools.exposure.projection import freeze_for_projection
            from ...tools.exposure.session_preferences import read_session_preferences

            auto_promoted: tuple[str, ...] = ()
            desired = self.desired_capability_selection
            collaboration = getattr(self.engine, "collaboration", None)
            if (
                desired is not None
                and collaboration is not None
                and desired.exposure_modes.get("agent_room") == "resident"
            ):
                persisted = read_session_preferences(
                    base_dir=getattr(self.engine, "capability_config_base_dir", None),
                    profile_user_id=self.request.tool_coordinates["profile_user_id"],
                    memory_coordinates=self._memory_coordinates(),
                )
                if (
                    "agent_room" not in persisted
                    and "tool:agent_room" not in persisted
                    and collaboration.should_auto_expose_room_tool(
                        self.request,
                        client_mode=str(self.environment.client_context.effective_mode.value),
                    )
                ):
                    auto_promoted = ("agent_room",)

            self.capability_selection, self.published_plugin_blocks, self.exposure_lifecycle = freeze_for_projection(
                self.engine,
                self.desired_capability_selection,
                self.projection.provider_projection,
                plugin_blocks=self.current_plugin_blocks,
                profile_user_id=self.request.profile_user_id,
                session_id=self.request.session_id,
                character_pack_id=self.request.character_pack_id,
                client_mode=str(self.environment.client_context.effective_mode.value),
                domain_profile_id=self.environment.domain_profile.id,
                authorization_profile_user_id=self.request.authorization_profile_user_id,
                prompt_skill_sample=self._prompt_skill_sample,
                auto_promoted_tools=auto_promoted,
            )
        if self.capability_selection is not None:
            from ...tools.exposure.session_preferences import bind_cabinet_handler
            self.capability_selection = bind_cabinet_handler(
                self.capability_selection,
                base_dir=getattr(self.engine, "capability_config_base_dir", None),
                storage_profile_user_id=self.request.tool_coordinates["profile_user_id"],
                memory_coordinates=self._memory_coordinates(),
                published_modes=self.capability_selection.exposure_modes,
                publication={"boundary": "compaction_or_inventory_change" if self.exposure_supported else "next_request"},
            )

    def _build_native_exposure(self) -> None:
        # A rebuilt generation may have lost provider support or native-tool
        # permission. The new plan owns all schema and alias fields.
        self.native_tools = []
        schema_tool_names: tuple[str, ...] = ()
        if self.request.enable_native_tools and self.environment.tool_capability_available:
            ready_handlers = self.engine._resolve_tool_handlers(
                client_context=self.environment.client_context,
                profile_user_id=self.request.tool_coordinates["profile_user_id"],
                session_id=self.request.tool_coordinates["session_id"],
                domain_profile_id=self.environment.domain_profile.id,
                capability_selection=self.capability_selection,
            )
            schema_tool_names = self.capability_selection.schema_tool_names or self.capability_selection.tool_names
            frozen_handlers = self.capability_selection.resolved_handlers
            schema_handlers = {name: frozen_handlers[name] for name in schema_tool_names if name in frozen_handlers}
            provider_supports_native_tools = self.engine.llm.chat_supports_native_tools(
                chat_model_override=self.request.chat_model_override,
                execution_target=self.request.execution_target,
            )
            native_plan = tool_native.build_native_tool_decision_plan(
                schema_handlers or ready_handlers,
                allow_tool_call=self.environment.tool_capability_available,
                provider_supports_native_tools=provider_supports_native_tools,
                allowed_tool_names=schema_tool_names,
            )
            if native_plan.enabled:
                self.native_tools = native_plan.tools
            elif native_plan.status == "unsupported":
                self.engine.llm.record_metric("native_tool_provider_unsupported")
        self._bind_native_names(schema_tool_names)

    def _bind_native_names(self, schema_tool_names: tuple[str, ...]) -> None:
        if self.capability_selection is None:
            return
        from ...tools.protocol.native import native_tool_capability_ids
        from ...tools.protocol.schema import native_tool_model_name_map

        exposed_capability_ids = native_tool_capability_ids(self.native_tools)
        resolved_native_names = tuple(name for name in schema_tool_names if name in exposed_capability_ids)
        aliases = native_tool_model_name_map(self.native_tools)
        self.capability_selection = replace(
            self.capability_selection,
            native_tool_names=resolved_native_names,
            native_tool_aliases=aliases,
        )

    def _prepare_sections(self) -> None:
        self.current_capability_state = None
        self._refresh_sections()
        self.capability_catalog_context = self.catalog_source_content
        self.capability_catalog_lifecycle: dict[str, Any] = {
            "ok": False,
            "status": "skipped",
            "reason": "projection_not_authoritative",
        }
        self.catalog_writer = getattr(
            getattr(self.engine, "memcore_manager", None), "reconcile_capability_catalog", None
        )
        from ...conversation.private.scope import current_private_scope

        private_scope = current_private_scope(self.engine)
        self.catalog_client_scope = (
            self.environment.client_context.effective_mode.value if private_scope and private_scope.shared else ""
        )
        self._update_catalog_enabled()

    def _update_catalog_enabled(self) -> None:
        self.capability_catalog_lifecycle_enabled = bool(
            callable(self.catalog_writer) and self.capability_catalog_status == "ready" and self.catalog_source_content
        )

    def _refresh_sections(self) -> None:
        prompt_skill_sample, self._prompt_skill_sample = self._prompt_skill_sample, None
        prompt_context_kwargs = {
            "allow_tool_call": self.environment.tool_capability_available,
            "client_context": self.environment.client_context,
            "profile_user_id": self.request.tool_coordinates["profile_user_id"],
            "session_id": self.request.tool_coordinates["session_id"],
            "domain_profile_id": self.environment.domain_profile.id,
            "capability_selection": self.capability_selection,
            "include_capability_status": not bool(self.native_tools),
            "actor_stable_id": self.request.actor_stable_id,
            "actor_profile_user_id": self.request.actor_profile_user_id,
            "prompt_skill_sample": prompt_skill_sample,
        }
        if self.request.agent_config:
            prompt_context_kwargs["agent_session"] = self.request.agent_config.scope
        state = self.request.request_projection_state
        if state is not None and "_execution_coordinates" in state:
            prompt_context_kwargs["execution_coordinates"] = state["_execution_coordinates"]
        tool_prompt_sections = self.engine._build_tool_prompt_context_sections(**prompt_context_kwargs)
        if state is not None and "_execution_coordinates" not in state and tool_prompt_sections.get("execution_coordinates"):
            state["_execution_coordinates"] = dict(tool_prompt_sections["execution_coordinates"])
            from ...jobs.observations import observe
            observe("execution_context", dict(state["_execution_coordinates"]))
        self.execution_context = str(tool_prompt_sections.get("execution_context") or "").strip()
        self.execution_stable_context = str(tool_prompt_sections.get("execution_stable_context") or "").strip()
        self.working_directory_prefix = str(tool_prompt_sections.get("working_directory_prefix") or "").strip()
        self.catalog_source_content = str(tool_prompt_sections.get("catalog_context") or "").strip()
        self.capability_catalog_status = str(tool_prompt_sections.get("catalog_status") or "skipped").strip()
        self.skill_catalog_entries = tool_prompt_sections.get("skill_catalog_entries")
        self.tool_prompt_context = str(tool_prompt_sections.get("round_context") or "").strip()
        # Native-channel guidance is shared in the stable system rules. Only
        # current availability and host guidance belong here.
        if (
            self.desired_capability_selection is not None
            and self.desired_capability_selection.capability_catalog is not None
        ) or self.skill_catalog_entries is not None:
            from ...tools.exposure.projection import catalog_state

            self.current_capability_state = catalog_state(
                self.capability_selection, self.current_plugin_blocks, skills=self.skill_catalog_entries
            )

    def synchronize_catalog(self, *, exposure_prepared: bool = False) -> None:
        previous_generation = self.exposure_lifecycle.get("compaction_generation")
        exposure_prepared = exposure_prepared and (
            previous_generation == self.projection.provider_projection.get("compaction_generation")
        )
        previous_native_tools = self.native_tools
        # Initial preparation already owns a complete exposure. Compaction
        # calls this without the flag and must re-read current authority.
        if not exposure_prepared:
            self.synchronize_exposure()
        if not self.exposure_lifecycle.get("ok"):
            self.capability_catalog_lifecycle = dict(self.exposure_lifecycle)
            return
        if not exposure_prepared:
            self._build_native_exposure()
        if (
            previous_generation != self.exposure_lifecycle.get("compaction_generation")
            or previous_native_tools != self.native_tools
        ):
            self._refresh_sections()
            self._update_catalog_enabled()
        if not (
            self.projection.projection_authoritative
            and self.projection.projection_read_active
            and self.capability_catalog_lifecycle_enabled
        ):
            return
        generation = int(self.projection.provider_projection.get("compaction_generation") or 0)
        self.capability_catalog_lifecycle = self.catalog_writer(
            content=self.catalog_source_content,
            visible_source_ids=_visible_projection_source_ids(self.projection.provider_projection),
            compaction_generation=generation,
            anchor_source_id=self.projection.current_source_id,
            profile_user_id=self.request.profile_user_id,
            session_id=self.request.session_id,
            character_pack_id=self.request.character_pack_id,
            timestamp=self.request.now_ts,
            **({"client_scope": self.catalog_client_scope} if self.catalog_client_scope else {}),
            **(
                {"capability_state": self.current_capability_state} if self.current_capability_state is not None else {}
            ),
        )
        if self.capability_catalog_lifecycle.get("ok") and self.capability_catalog_lifecycle.get("changed"):
            refreshed_projection = self.projection.read(self.engine, self.request)
            if refreshed_projection.get("ok"):
                self.projection.adopt(refreshed_projection)
            else:
                self.capability_catalog_lifecycle = {
                    **dict(self.capability_catalog_lifecycle),
                    "ok": False,
                    "status": "projection_refresh_failed",
                    "reason": str(refreshed_projection.get("reason") or "projection_build_failed"),
                }
        shaped_projection, base_context = _shape_capability_catalog_projection(
            self.projection.provider_projection,
            compaction_generation=generation,
            client_scope=self.catalog_client_scope,
        )
        self.projection.provider_projection = shaped_projection
        if base_context:
            self.capability_catalog_context = base_context

    def _resolve_live_skill_registry(self, selection: Any, current_catalog: Any = None) -> Any:
        catalog_registry = getattr(current_catalog, "_skill_registry", None)
        if catalog_registry is not None:
            return catalog_registry
        base_catalog = getattr(selection, "capability_catalog", None)
        base_registry = getattr(base_catalog, "_skill_registry", None)
        if base_registry is not None:
            return base_registry
        resolved_handlers = getattr(selection, "resolved_handlers", None) or {}
        load_skill_handler = resolved_handlers.get("load_skill") if isinstance(resolved_handlers, dict) or hasattr(resolved_handlers, "get") else None
        handler_registry = getattr(load_skill_handler, "registry", None)
        if handler_registry is not None:
            return handler_registry
        getter = getattr(self.engine, "_get_skill_registry", None)
        if callable(getter):
            try:
                return getter()
            except Exception:
                return None
        return None

    def live_loadable_capabilities(self) -> tuple[dict[str, str], dict[str, str]]:
        """Return currently authorized & loadable ``(live_tools, live_skills)`` -> revision."""
        if not self.environment.effective_allow_tool_call:
            return {}, {}
        selection = self.capability_selection
        if selection is None:
            return {}, {}
        from ...tools.protocol.names import canonical_tool_name

        ceiling = getattr(selection, "execution_allowlist", None)
        tool_names = {
            canonical_tool_name(str(name or "").strip())
            for name in (getattr(selection, "tool_names", ()) or ())
            if str(name or "").strip()
        }
        if ceiling is not None:
            allowed_ceiling = {
                canonical_tool_name(str(name or "").strip())
                for name in ceiling
                if str(name or "").strip()
            }
            ready_tools = tool_names & allowed_ceiling
        else:
            allowed_ceiling = None
            ready_tools = tool_names

        live_tools: dict[str, str] = {}
        current_catalog = None
        if "capability_load" in ready_tools:
            catalog = getattr(selection, "capability_catalog", None)
            current_catalog = (
                catalog.current()
                if catalog is not None and callable(getattr(catalog, "current", None))
                else catalog
            )
            if current_catalog is not None:
                handler_fn = getattr(current_catalog, "handler", None)
                snapshot_fn = getattr(current_catalog, "snapshot", None)
                for raw_id in getattr(current_catalog, "capability_ids", ()) or ():
                    tool_id = canonical_tool_name(str(raw_id or "").strip())
                    if not tool_id:
                        continue
                    if allowed_ceiling is not None and tool_id not in allowed_ceiling:
                        continue
                    if callable(handler_fn) and handler_fn(tool_id) is None:
                        continue
                    snapshot = snapshot_fn(tool_id) if callable(snapshot_fn) else None
                    live_tools[tool_id] = str((snapshot or {}).get("fingerprint") or "").strip()

        live_skills: dict[str, str] = {}
        can_use_load_skill = "load_skill" in ready_tools
        can_load_skill_via_cap_load = ("capability_load" in ready_tools) and (
            allowed_ceiling is None or "load_skill" in allowed_ceiling
        )
        if can_use_load_skill or can_load_skill_via_cap_load:
            from ...tools.exposure.discovery import CapabilityDiscoveryCatalog

            if isinstance(current_catalog, CapabilityDiscoveryCatalog):
                available_for_skill = (ready_tools & current_catalog.discovery_tool_ids) | set(live_tools)
            else:
                available_for_skill = ready_tools | set(live_tools)
            registry = self._resolve_live_skill_registry(selection, current_catalog)
            if registry is not None:
                list_discoverable = getattr(registry, "list_discoverable_skills", None)
                if callable(list_discoverable):
                    merged_skill_modes = {
                        **dict(getattr(selection, "exposure_modes", None) or {}),
                        **dict(getattr(selection, "skill_exposure_modes", None) or {}),
                    }
                    for item in list_discoverable(
                        available_tool_names=available_for_skill,
                        exposure_modes=merged_skill_modes,
                    ):
                        skill_name = str(item.get("name") or "").strip()
                        if skill_name:
                            live_skills[skill_name] = str(item.get("revision") or "").strip()
                else:
                    snap_fn = getattr(registry, "snapshot", None)
                    if callable(snap_fn):
                        for entry in snap_fn().entries:
                            req_tools = [
                                canonical_tool_name(
                                    tool_text[5:].strip() if tool_text.startswith("tool:") else tool_text
                                )
                                for raw_tool in entry.required_tools
                                for tool_text in (str(raw_tool or "").strip(),)
                                if tool_text
                            ]
                            if any(not tool or tool not in available_for_skill for tool in req_tools):
                                continue
                            live_skills[entry.name] = entry.revision
            else:
                skill_entries = getattr(self, "skill_catalog_entries", None)
                if isinstance(skill_entries, dict):
                    for raw_name, meta in skill_entries.items():
                        skill_name = str(raw_name or "").strip()
                        if not skill_name or not isinstance(meta, dict):
                            continue
                        req_tools = [
                            canonical_tool_name(
                                tool_text[5:].strip() if tool_text.startswith("tool:") else tool_text
                            )
                            for raw_tool in (meta.get("required_tools") or ())
                            for tool_text in (str(raw_tool or "").strip(),)
                            if tool_text
                        ]
                        if any(not tool or tool not in available_for_skill for tool in req_tools):
                            continue
                        live_skills[skill_name] = str(meta.get("revision") or "").strip()
        return live_tools, live_skills


CAPABILITY_RELOAD_MARKER = "【本轮已加载能力重读提示（非新指令）】"
_MAX_RELOAD_HINT_ITEMS = 24


def prepare_capability_reload_hint(
    projection: MemoryProjectionView,
    exposure: ToolContext,
) -> dict[str, Any] | None:
    """Emit a bounded request-only hint when open-turn loaded manuals dropped out of view."""
    if (
        not projection.projection_read_active
        or not projection.projection_authoritative
        or projection.projection_recovery_failure is not None
    ):
        return None
    surface = projection.provider_projection
    if not isinstance(surface, dict):
        return None
    loaded = list(surface.get("open_turn_loaded_capabilities") or ())
    if not loaded:
        return None
    live_tools, live_skills = exposure.live_loadable_capabilities()
    if not live_tools and not live_skills:
        return None

    history_groups = list(surface.get("history_message_source_ids") or ())
    trimmed_count = max(0, len(history_groups) - len(projection.authoritative_history_turns))
    trimmed_source_ids = {
        str(sid or "").strip()
        for group in history_groups[:trimmed_count]
        for sid in (group or ())
        if str(sid or "").strip()
    }

    missing_targets: list[tuple[str, str, bool]] = []
    for item in loaded:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        item_id = str(item.get("id") or "").strip()
        if not item_id:
            continue
        if kind == "tool":
            if item_id not in live_tools:
                continue
            live_revision = live_tools[item_id]
        elif kind == "skill":
            if item_id not in live_skills:
                continue
            live_revision = live_skills[item_id]
        else:
            continue

        visible_entries = list(item.get("visible_entries") or ())
        if visible_entries:
            surviving = [
                entry
                for entry in visible_entries
                if isinstance(entry, dict)
                and str(entry.get("source_id") or "").strip() not in trimmed_source_ids
            ]
        elif item.get("visible_in_surface"):
            surviving = [
                {"source_id": "", "revision": str(rev or "").strip()}
                for rev in (item.get("visible_revisions") or ())
            ]
        else:
            surviving = []

        if not surviving:
            missing_targets.append((kind, item_id, False))
            continue
        if live_revision:
            surviving_revisions = {
                str(entry.get("revision") or "").strip()
                for entry in surviving
                if str(entry.get("revision") or "").strip()
            }
            if surviving_revisions and live_revision not in surviving_revisions:
                missing_targets.append((kind, item_id, True))

    if not missing_targets:
        return None

    bounded = missing_targets[:_MAX_RELOAD_HINT_ITEMS]
    selection = getattr(exposure, "capability_selection", None)
    raw_tool_names = getattr(selection, "tool_names", ()) or ()
    raw_allowlist = getattr(selection, "execution_allowlist", None)
    ready_set = {str(name or "").strip() for name in raw_tool_names if str(name or "").strip()}
    if raw_allowlist is not None:
        ready_set &= {str(name or "").strip() for name in raw_allowlist if str(name or "").strip()}
    has_capability_load = "capability_load" in ready_set
    has_load_skill = "load_skill" in ready_set
    if has_capability_load and has_load_skill:
        reload_guidance = "请按精确类型与 ID 使用 capability_load 重新加载（Skill 用 skill:<name>，Tool 用 <tool_id>；Skill 亦兼容旧入口 load_skill）："
    elif has_capability_load:
        reload_guidance = "请按精确类型与 ID 使用 capability_load 重新加载（Skill 用 skill:<name>，Tool 用 <tool_id>）："
    elif has_load_skill:
        reload_guidance = "请按精确 ID 使用 load_skill(name=...) 重新加载："
    else:
        reload_guidance = "请按精确类型与 ID 使用当前可用的加载工具重新加载："
    lines = [
        CAPABILITY_RELOAD_MARKER,
        "当前开放回合曾加载以下仍可用能力，但完整说明已不在当前上下文（或版本已更新）。" + reload_guidance,
    ]
    for kind, item_id, revision_changed in bounded:
        suffix = " [revision_updated]" if revision_changed else ""
        lines.append(f"- {kind}: {item_id}{suffix}")
    omitted = len(missing_targets) - len(bounded)
    if omitted > 0:
        lines.append(
            f"（仅展示前 {len(bounded)}/{len(missing_targets)} 项，其余 {omitted} 项已省略；"
            "此提示不保证历史已加载清单完整，capability_list 仅可浏览当前可用能力目录，无法据此恢复被省略的已加载记录）"
        )
    return {"role": "user", "content": "\n".join(lines)}
