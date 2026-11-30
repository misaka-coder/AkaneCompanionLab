"""Configuration and ordered assembly of one BotRuntime."""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

from companion_v01.bots.profiles import BotConfig
from companion_v01.instances.profiles import bot_config_from_instance_context
from companion_v01.host.security.deployment import resolve_instance_deployment_security
from charpack_core.character_resources import DesktopPetCharacterResourceService
from companion_v01.channels.desktop.satellite.service import DesktopSatelliteService
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.instances.profiles import instance_context_from_bot_config, resolve_instance_context
from companion_v01.instances.binding import InstanceRuntimeLayout, InstanceRuntimeLease, bind_instance_runtime
from companion_v01.configuration.models.storage import ModelServiceConfigStore
from companion_v01.execution.policies.limits import ExecutionResourcePolicy
from companion_v01.execution.policies.selection import load_execution_policies
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.conversation.requests import HostTurnRequests
from companion_v01.host.security.admission import PublicThinkGuard
from companion_v01.channels.qq.profiles import QQChannelDeploymentProfile
from charpack_core.resource_manifest import ResourceManifest
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.configuration.overrides import (
    RuntimeConfigView,
    SettingsOverrideStore,
    load_saved_overrides,
)
from companion_v01.configuration.memcore_profiles import MemcoreProfilesStore
from companion_v01.voice.tts.providers import resolve_character_tts_client
from companion_v01.voice.runtime.service import AkaneVoiceRuntimeService
from companion_v01.bots.runtime import BotRuntime, RuntimeMetrics

from companion_v01.bots.bindings.plugins import build_plugin_services, bind_plugin_engine
from companion_v01.bots.bindings.conversation import build_conversation_services
from companion_v01.bots.bindings.jobs import build_host_job_services
from companion_v01.initiative.scheduler import InitiativeScheduler
from companion_v01.initiative.service import InitiativeRuleService


def _load_runtime_settings(
    *,
    config_module: Any,
    logger: logging.Logger,
    runtime_layout: InstanceRuntimeLayout,
    bot_config: BotConfig | None,
    effective_bot_config: BotConfig,
    settings_overrides: Mapping[str, Any] | None,
) -> tuple[Any, BotSettingsView, ModelServiceConfigStore, SettingsOverrideStore]:
    model_store = ModelServiceConfigStore(runtime_layout.config_dir / "model_service.json")
    try:
        saved_model_settings = model_store.load()
    except Exception as exc:
        saved_model_settings = None
        logger.warning("Model service config ignored: %s", type(exc).__name__)
    settings_store = SettingsOverrideStore(runtime_layout.config_dir / "settings_overrides.json")
    saved_overrides = load_saved_overrides(
        settings_store,
        on_error=lambda exc: logger.warning("Settings override ignored: %s", type(exc).__name__),
    )
    if bot_config is None:
        # The implicit single Bot still has process-level config readers.
        # Explicit Bots keep their overrides in the view below.
        for key, value in saved_overrides.items():
            setattr(config_module, key, value)
        runtime_config = config_module
    else:
        runtime_config = RuntimeConfigView(
            config_module,
            {
                **saved_overrides,
                "DATA_DIR": str(runtime_layout.data_root),
                "DATA_ROOT": str(runtime_layout.data_root),
            },
        )
    settings = BotSettingsView.from_config(runtime_config)
    if saved_model_settings is not None:
        settings = settings.with_model_service(saved_model_settings)
    settings = settings.overlay(settings_overrides)
    if bot_config is not None:
        settings = settings.overlay(
            {"prompt_cache_namespace": (f"{settings.prompt_cache_namespace}:bot:{effective_bot_config.bot_id}")}
        )
    return runtime_config, settings, model_store, settings_store


def _bind_voice_runtime(runtime: BotRuntime) -> None:
    engine = runtime.engine
    runtime.voice_runtime_service = AkaneVoiceRuntimeService(
        engine=engine,
        settings=runtime.settings,
        state_dir=runtime.runtime_layout.state_dir,
        instance_id=runtime.instance_context.instance_id,
        bot_id=runtime.bot_config.bot_id,
        default_character_pack_id=runtime.instance_context.character_pack_id,
        tts_client=runtime.tts_client,
        tts_client_resolver=lambda *, profile_user_id, session_id, character_pack_id: resolve_character_tts_client(
            engine=engine,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        ),
        runtime_metrics=runtime.runtime_metrics,
    )


class BotRuntimeFactory:
    """Construct one BotRuntime from the current process defaults."""

    def __init__(self, *, config_module: Any, assets_dir: Path, logger: logging.Logger | None = None) -> None:
        self.config_module = config_module
        self.assets_dir = Path(assets_dir)
        self.logger = logger or logging.getLogger("akane.bot_runtime")

    def create(
        self,
        *,
        data_root: Path,
        bot_config: BotConfig | None = None,
        qq_channel_profile: QQChannelDeploymentProfile | None = None,
        desktop_satellite_service: DesktopSatelliteService | None = None,
        selected_instance_id: str = "",
        explicit_data_root: bool = False,
        settings_overrides: Mapping[str, Any] | None = None,
    ) -> BotRuntime:
        if bot_config is None:
            instance_context = resolve_instance_context(
                data_root=Path(data_root), selected_instance_id=selected_instance_id
            )
            effective_bot_config = bot_config_from_instance_context(instance_context)
        else:
            if selected_instance_id:
                raise ValueError("bot_config_and_selected_instance_id_are_mutually_exclusive")
            instance_context = instance_context_from_bot_config(bot_config)
            effective_bot_config = bot_config
        instance_runtime: InstanceRuntimeLease | None = None
        engine: AkaneMemoryEngine | None = None
        try:
            instance_runtime = bind_instance_runtime(
                instance_context, data_root=Path(data_root), explicit_data_root=explicit_data_root
            )
            runtime_layout = instance_runtime.layout
            resources = ResourceManifest(self.assets_dir)
            route_prefix = f"/api/bots/{effective_bot_config.bot_id}"
            character_resources = DesktopPetCharacterResourceService(
                characters_dir=runtime_layout.characters_dir,
                public_prefix=f"{route_prefix}/desktop-pet-character-packs",
            )
            runtime_config, settings, model_store, settings_store = _load_runtime_settings(
                config_module=self.config_module,
                logger=self.logger,
                runtime_layout=runtime_layout,
                bot_config=bot_config,
                effective_bot_config=effective_bot_config,
                settings_overrides=settings_overrides,
            )
            memcore_profiles_store = MemcoreProfilesStore(runtime_layout.config_dir / "memory_profiles.json")
            memcore_context_profiles, memcore_profiles_status = memcore_profiles_store.load(runtime_config)
            if memcore_profiles_status == "invalid_config":
                self.logger.warning("MemCore context profiles config ignored: invalid_config")
            deployment_security = resolve_instance_deployment_security(
                instance_context, runtime_config, qq_channel_profile=qq_channel_profile
            )
            if deployment_security.qq.enabled and deployment_security.qq.onebot_shared_data_root:
                deployment_security = replace(
                    deployment_security,
                    qq=replace(deployment_security.qq, local_data_root=str(runtime_layout.data_root)),
                )
            satellite_service = (
                desktop_satellite_service
                if desktop_satellite_service is not None
                else DesktopSatelliteService(
                    instance_id=instance_context.instance_id, token=deployment_security.satellite.token
                )
            )
            satellite_offer_source = satellite_service.for_bot(
                bot_id=effective_bot_config.bot_id, memory_space_id=effective_bot_config.memory_space_id
            )
            execution_resource_policy = ExecutionResourcePolicy.from_config(
                getattr(runtime_config, "AKANE_EXECUTION_RESOURCE_POLICY", "{}")
            )
            execution_policies = load_execution_policies(getattr(runtime_config, "AKANE_EXECUTION_POLICIES", "[]"))
            conversation_refs = ConversationReferenceAuthority(
                runtime_layout.state_dir / "plugin_conversation_ref.key",
                instance_id=instance_context.instance_id,
            )
            turn_requests = HostTurnRequests(conversation_refs.resolve)
            plugins = build_plugin_services(
                runtime_layout=runtime_layout,
                instance_context=instance_context,
                runtime_config=runtime_config,
                execution_policies=execution_policies,
                turn_requests=turn_requests,
                conversation_refs=conversation_refs,
            )
            engine = AkaneMemoryEngine(
                runtime_layout.engine_dir,
                resource_manifest=resources,
                desktop_pet_character_resources=character_resources,
                instance_context=instance_context,
                runtime_layout=runtime_layout,
                plugin_capability_source=plugins.plugin_capability_source,
                extension_management_service=plugins.extension_management_service,
                stable_system_blocks_provider=plugins.plugin_runtime.stable_system_prompt_blocks,
                qq_channel_config=deployment_security.qq,
                capability_offer_source=satellite_offer_source,
                settings=settings,
                memcore_profiles_store=memcore_profiles_store,
                memcore_context_profiles=memcore_context_profiles,
                collaboration_bot_id=effective_bot_config.bot_id,
                conversation_reference_resolver=conversation_refs.resolve,
            )
            bind_plugin_engine(
                engine=engine,
                plugins=plugins,
                turn_requests=turn_requests,
                runtime_layout=runtime_layout,
                runtime_config=runtime_config,
                execution_resource_policy=execution_resource_policy,
                execution_policies=execution_policies,
            )
            conversations = build_conversation_services(
                engine=engine,
                plugins=plugins,
                turn_requests=turn_requests,
                conversation_refs=conversation_refs,
                runtime_layout=runtime_layout,
                instance_context=instance_context,
                effective_bot_config=effective_bot_config,
                runtime_config=runtime_config,
                deployment_security=deployment_security,
                satellite_service=satellite_service,
            )
            jobs = build_host_job_services(
                engine=engine, plugins=plugins, conversation_refs=conversation_refs, runtime_layout=runtime_layout,
                turn_requests=turn_requests, inbox_store=conversations.session_inbox_store,
            )
            collaboration = getattr(engine, "collaboration", None)
            if collaboration is not None:
                collaboration.bind_runtime(
                    session_work_queue=conversations.session_work_queue,
                    session_inbox_store=conversations.session_inbox_store,
                    host_subagent_jobs=jobs.host_subagent_jobs,
                    job_store=jobs.job_store,
                    conversation_refs=conversation_refs,
                    turn_coordinator=conversations.turn_coordinator,
                    turn_requests=turn_requests,
                )
            # A host-scoped engine always owns a store; boundary doubles may not,
            # and a missing store must leave initiative simply switched off.
            initiative_store = getattr(engine, "store", None)
            initiative_scheduler = (
                InitiativeScheduler(
                    engine=engine,
                    store=initiative_store,
                    service=InitiativeRuleService(store=initiative_store, targets=engine.initiative_targets,
                        goal_service=getattr(engine, "goal_service", None)),
                    turn_requests=turn_requests,
                    conversation_refs=conversation_refs,
                    qq_gateway=conversations.qq_gateway,
                    inbox_store=conversations.session_inbox_store,
                    logger=self.logger,
                    activity_adapter=engine.role_activities.rule_adapter,
                )
                if initiative_store is not None
                else None
            )
            if initiative_scheduler is not None:
                # Turn finalization settles the fired rule through the engine.
                try:
                    engine.initiative_scheduler = initiative_scheduler
                except Exception:
                    self.logger.warning("initiative scheduler could not attach to engine")
            runtime = BotRuntime(
                bot_config=effective_bot_config,
                instance_context=instance_context,
                instance_runtime=instance_runtime,
                deployment_security=deployment_security,
                resources=resources,
                desktop_pet_character_resources=character_resources,
                model_service_config_store=model_store,
                settings_override_store=settings_store,
                desktop_satellite_service=satellite_service,
                plugin_runtime=plugins.plugin_runtime,
                turn_requests=turn_requests,
                conversation_refs=conversation_refs,
                extension_management_service=plugins.extension_management_service,
                plugin_capability_source=plugins.plugin_capability_source,
                engine=engine,
                settings=settings,
                tts_client=None,
                runtime_metrics=RuntimeMetrics(),
                public_guard=PublicThinkGuard(
                    enabled=bool(getattr(runtime_config, "PUBLIC_GUARD_ENABLED", False)),
                    max_concurrent_thinks=int(getattr(runtime_config, "MAX_CONCURRENT_THINKS", 2)),
                    daily_think_limit=int(getattr(runtime_config, "DAILY_THINK_LIMIT", 200)),
                    busy_message=str(getattr(runtime_config, "PUBLIC_BUSY_MESSAGE", "当前体验人数较多，请稍后再试。")),
                    daily_limit_message=str(
                        getattr(runtime_config, "PUBLIC_DAILY_LIMIT_MESSAGE", "今日体验名额已满，明天再来看看吧。")
                    ),
                ),
                turn_coordinator=conversations.turn_coordinator,
                session_inbox_store=conversations.session_inbox_store,
                session_work_queue=conversations.session_work_queue,
                job_store=jobs.job_store,
                collaboration=getattr(engine, "collaboration", None),
                host_tool_jobs=jobs.host_tool_jobs,
                host_subagent_jobs=jobs.host_subagent_jobs,
                host_execution_jobs=jobs.host_execution_jobs,
                host_workflow_jobs=jobs.host_workflow_jobs,
                qq_gateway=conversations.qq_gateway,
                qq_followup_tasks=conversations.qq_followup_tasks,
                initiative_scheduler=initiative_scheduler,
                memcore_profiles_store=memcore_profiles_store,
                memcore_context_profiles=memcore_context_profiles,
                config_module=runtime_config,
                logger=self.logger,
            )
            _bind_voice_runtime(runtime)
            engine.role_activities.job_control = runtime.control_job
            return runtime
        except Exception:
            if engine is not None:
                try:
                    engine.close()
                except Exception:
                    self.logger.warning("Engine cleanup failed during BotRuntime construction")
            if instance_runtime is not None:
                instance_runtime.release()
            raise
