"""Builtin tool construction, channel binding and capability selection adapters."""
from __future__ import annotations

import logging
from typing import Any

from companion_v01.tools.handlers import memory_results as memory_results

from companion_v01.channels.protocol import ClientProtocolContext
from ..tools.contracts import BaseToolHandler, ToolExecutionContext, ToolExecutionResult
from ..tools.exposure.discovery import PromptSkillSample
from ..tools.exposure.models import CapabilitySelection, CapabilitySnapshot

logger = logging.getLogger("akane.engine")


class ToolCapabilitiesMixin:
    def _build_tool_handlers(self) -> dict[str, BaseToolHandler]:
        from ..tools.assembly import build_builtin_tool_handlers

        handlers = build_builtin_tool_handlers(
            executor_broker=getattr(self, "executor_broker", None),
            store=self.store,
            sticker_assets=self.sticker_assets,
            capability_offer_source=self.capability_offer_source,
            capability_config_base_dir=self.capability_config_base_dir,
            memory_timeline_service=self._build_memory_timeline_tool_service(),
            memory_note_manager=self.memcore_manager,
            goal_service=self.goal_service,
            goal_continuation=getattr(self, "goal_continuation", None),
            question_service=self.question_service,
            question_receiver_available=self._question_receiver_available,
            question_agent_delegation_active=self._question_delegation_active,
            goal_owner_qq_provider=lambda: str(getattr(getattr(self, "owner_private_policy", None), "master_qq", "") or ""),
            context_libraries=getattr(
                self.desktop_pet_character_resources,
                "context_libraries",
                None,
            ),
            attachment_service=self._get_attachment_inbox_service(),
            image_material_resolver=self._get_image_material_resolver(),
            project_workspace_service=self._get_project_workspace_service(),
            workspace_file_service=self._get_workspace_file_service(),
            attachment_ingest_service=self._get_attachment_ingest_service(),
            generated_file_service=self._get_generated_file_service(),
            character_resource_service=self.desktop_pet_character_resources,
            retrieve_fn=self._execute_retrieve_memory_tool,
            memory_retrieval_enabled=getattr(
                getattr(self, "memcore_manager", None), "retrieval_mode", getattr(self, "memory_retrieval_mode", "hybrid")
            ) == "hybrid",
            memory_read_policy_provider=lambda: getattr(self, "memory_read_policy", None),
            skill_registry=self._get_skill_registry(),
            execution_provider=self._build_execution_provider(),
            approval_store=self._get_approval_store(),
            mcp_management_service=getattr(self, "mcp_management_service", None),
            extension_management_service=getattr(self, "extension_management_service", None),
            engine=self,
            orchestration_workspace_store=getattr(self, "orchestration_workspaces", None),
        )
        from ..tools.handlers.character_shop import CharacterShopToolHandler
        from ..conversation.targets import registry_for
        manager = self.memcore_manager

        def append_shop_event(*args, **kwargs):
            if manager is None or not manager.enabled:
                return None
            return manager.append_standalone_event(*args, **kwargs)

        shop_dependencies = dict(resources=self.desktop_pet_character_resources, registry=registry_for(self),
                                 card_cache_dir=self.base_dir / "qq_commerce_cache", append_event=append_shop_event)
        handlers["read_character_shop"] = CharacterShopToolHandler(**shop_dependencies)
        handlers["edit_character_shop"] = CharacterShopToolHandler(**shop_dependencies, write=True)
        from ..tools.handlers.local_music import LocalMusicControlToolHandler
        handlers["local_music_control"] = LocalMusicControlToolHandler(lambda: getattr(self, "local_music_control", None))
        return handlers

    def _question_receiver_available(self, context: ToolExecutionContext) -> bool:
        """A registered desktop receiver supports durable pending questions, not read ACKs."""
        mode = str(getattr(context.client_mode, "value", context.client_mode) or "")
        return mode == "desktop_pet" and getattr(self, "desktop_workbench", None) is not None

    def _question_delegation_active(self, context: ToolExecutionContext) -> bool:
        """Use this run's persisted origin, never its historical fork lineage."""
        scope = context.agent_session
        if scope is None or not scope.run_id:
            return False
        runtime = getattr(self, "host_subagent_jobs", None)
        if runtime is None:
            return True
        from companion_v01.jobs.contracts import HostJobOwner

        job = runtime.store.get(scope.run_id, owner=HostJobOwner(
            scope.parent_profile_user_id, scope.parent_session_id))
        if (job is None or job.payload.get("child_session_id") != scope.agent_id
                or job.character_pack_id != scope.parent_character_pack_id):
            return True
        return job.payload.get("origin") == "delegation" and job.status in {"queued", "running"}

    def bind_qq_delivery_port(self, delivery_port: Any | None) -> None:
        """Bind the live QQ transport port to QQ-only delivery handlers.

        The engine is constructed before the channel gateway, so the handlers
        are assembled first and receive the narrow port once the runtime owns a
        real gateway.  No delivery target or transport state enters prompts.
        """
        for tool_name in ("send_music_card", "send_audio", "onebot_action"):
            handler = self.tool_handlers.get(tool_name)
            binder = getattr(handler, "bind_delivery_port", None)
            if callable(binder):
                binder(delivery_port)

    def _resolve_tool_handlers(
        self,
        *,
        client_context: ClientProtocolContext | None = None,
        profile_user_id: str = "",
        session_id: str = "",
        domain_profile_id: str = "",
        capability_selection: CapabilitySelection | None = None,
    ) -> dict[str, BaseToolHandler]:
        from ..tools.exposure.resolution import resolve_tool_handlers as _fn

        return _fn(
            self,
            client_context=client_context,
            profile_user_id=profile_user_id,
            session_id=session_id,
            domain_profile_id=domain_profile_id,
            capability_selection=capability_selection,
        )

    def _build_loadable_capability_catalog(
        self,
        *,
        ready_tool_names,
        profile_user_id,
        skill_exposure_modes=None,
        capability_catalog=None,
        execution_allowlist=None,
    ):
        """One catalog renderer for conversation and isolated task prompts."""
        text, errors, _ = self._build_loadable_capability_catalog_projection(
            ready_tool_names=ready_tool_names,
            profile_user_id=profile_user_id,
            skill_exposure_modes=skill_exposure_modes,
            capability_catalog=capability_catalog,
            execution_allowlist=execution_allowlist,
        )
        return text, errors

    def _build_loadable_capability_catalog_projection(
        self,
        *,
        ready_tool_names,
        profile_user_id,
        skill_exposure_modes=None,
        capability_catalog=None,
        execution_allowlist=None,
        warnings_out=None,
        prompt_skill_sample: PromptSkillSample | None = None,
    ):
        from ..tools.protocol.names import canonical_tool_name

        parts, errors = [], []
        entries = {}
        effective_ready = {
            canonical_tool_name(str(name or "").strip())
            for name in (ready_tool_names or ())
            if str(name or "").strip()
        }
        if execution_allowlist is not None:
            allowed = {
                canonical_tool_name(str(name or "").strip())
                for name in execution_allowlist
                if str(name or "").strip()
            }
            effective_ready.intersection_update(allowed)

        skill_read_allowed = execution_allowlist is None or "load_skill" in allowed
        if skill_read_allowed and (
            "load_skill" in effective_ready or "capability_load" in effective_ready
        ):
            try:
                registry = self._get_skill_registry()
                skill_modes = dict(skill_exposure_modes) if skill_exposure_modes is not None else None
                if skill_modes:
                    from ..tools.exposure.skill_preferences import project_resident_skills

                    resident = project_resident_skills(
                        skill_registry=registry,
                        catalog=capability_catalog,
                        exposure_modes=skill_modes,
                        available_tool_names=effective_ready,
                        execution_allowlist=execution_allowlist,
                    )
                    if resident["status"] == "rejected":
                        resident_errors = list(resident.get("errors") or ["常驻 Skill 闭包投影失败；未发布缺件或超预算正文。"])
                        if isinstance(warnings_out, list):
                            warnings_out.extend(resident_errors)
                        else:
                            errors.extend(resident_errors)
                    elif resident["status"] == "ok" and resident.get("text"):
                        parts.append(str(resident["text"]).strip())
                if not errors:
                    snapshot = prompt_skill_sample.for_registry(registry) if prompt_skill_sample is not None else None
                    projection = registry.prompt_catalog_projection(
                        available_tool_names=effective_ready,
                        **({"exposure_modes": skill_modes} if skill_modes is not None else {}),
                        **({"snapshot": snapshot} if snapshot is not None else {}),
                    )
                    parts.append(str(projection["text"] or "").strip())
                    entries = projection["entries"]
            except Exception as exc:
                logger.warning("skill catalog projection failed: %s", type(exc).__name__)
                errors.append("Skill 目录当前读取失败；保留上一版目录。")
        text = "\n\n".join(part for part in parts if part)
        return ("" if errors else text or "【可按需加载的 Skill】\n- 当前没有可按需加载的 Skill。", errors, entries)

    def _resolve_capability_selection(
        self,
        *,
        client_context: ClientProtocolContext | None = None,
        profile_user_id: str = "",
        session_id: str = "",
        domain_profile_id: str = "",
        intent_text: str = "",
        authorization_profile_user_id: str = "",
        character_pack_id: str = "",
        prompt_skill_sample: PromptSkillSample | None = None,
    ) -> CapabilitySelection:
        from ..tools.exposure.resolution import resolve_capability_selection as _fn

        return _fn(
            self,
            client_context=client_context,
            profile_user_id=profile_user_id,
            session_id=session_id,
            domain_profile_id=domain_profile_id,
            intent_text=intent_text,
            authorization_profile_user_id=authorization_profile_user_id,
            character_pack_id=character_pack_id,
            prompt_skill_sample=prompt_skill_sample,
        )

    def _build_mcp_adapter_tool_handlers(
        self,
        *,
        profile_user_id: str = "",
        client_context: ClientProtocolContext | None = None,
    ) -> dict[str, BaseToolHandler]:
        from ..tools.exposure.providers import build_mcp_adapter_tool_handlers as _fn

        return _fn(
            self,
            profile_user_id=profile_user_id,
            client_context=client_context,
        )

    def _build_python_adapter_tool_handlers(
        self,
        *,
        profile_user_id: str = "",
        client_context: ClientProtocolContext | None = None,
    ) -> dict[str, BaseToolHandler]:
        from ..tools.exposure.providers import build_python_adapter_tool_handlers as _fn

        return _fn(
            self,
            profile_user_id=profile_user_id,
            client_context=client_context,
        )

    def _legacy_mode_tool_names(
        self,
        client_context: ClientProtocolContext,
        *,
        domain_profile_id: str = "",
    ) -> list[str]:
        from ..tools.exposure.resolution import legacy_mode_tool_names as _fn

        return _fn(self, client_context, domain_profile_id=domain_profile_id)

    def _build_capability_snapshot(
        self,
        *,
        client_context: ClientProtocolContext,
        profile_user_id: str,
        session_id: str,
    ) -> CapabilitySnapshot:
        from ..tools.exposure.resolution import build_capability_snapshot as _fn

        return _fn(
            self,
            client_context=client_context,
            profile_user_id=profile_user_id,
            session_id=session_id,
        )

    def _execute_retrieve_memory_tool(
        self,
        *,
        call: dict[str, Any],
        context: ToolExecutionContext,
    ) -> ToolExecutionResult:
        return memory_results.execute_retrieve_memory_tool(
            self,
            call=call,
            context=context,
        )
