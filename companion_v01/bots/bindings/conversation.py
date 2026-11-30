"""Bind the original conversation and channel services over one engine."""

from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from companion_v01.async_task_supervisor import AsyncTaskSupervisor
from companion_v01.bots.profiles import BotConfig
from companion_v01.channels.desktop.satellite.service import DesktopSatelliteService
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.instances.profiles import InstanceContext
from companion_v01.instances.binding import InstanceRuntimeLayout
from companion_v01.host.security.deployment import InstanceDeploymentSecurity
from companion_v01.plugins.host_services.notifications import NullNotificationPort
from companion_v01.channels.qq.delivery.plugin_notifications import QQTextNotificationPort
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.channels.qq.delivery.tool_port import QQToolDeliveryPort
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.conversation.requests import HostTurnRequests
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.bots.bindings.plugins import PluginServices


@dataclass(frozen=True, slots=True)
class ConversationServices:
    qq_gateway: NapCatQQGateway | None
    qq_followup_tasks: AsyncTaskSupervisor | None
    turn_coordinator: TurnCoordinator
    session_inbox_store: SessionInboxStore
    session_work_queue: DurableSessionWorkQueue


def build_conversation_services(
    *,
    engine: AkaneMemoryEngine,
    plugins: PluginServices,
    turn_requests: HostTurnRequests,
    conversation_refs: ConversationReferenceAuthority,
    runtime_layout: InstanceRuntimeLayout,
    instance_context: InstanceContext,
    effective_bot_config: BotConfig,
    runtime_config: Any,
    deployment_security: InstanceDeploymentSecurity,
    satellite_service: DesktopSatelliteService,
) -> ConversationServices:
    engine.attachment_ingest_service.media_cache_retention_days = (
        lambda: int(runtime_config.QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS)
    )
    qq_gateway: NapCatQQGateway | None
    qq_followup_tasks: AsyncTaskSupervisor | None
    if deployment_security.qq.enabled:
        qq_gateway = NapCatQQGateway(
            state_path=runtime_layout.state_dir / "qq_gateway_state.json",
            channel_config=deployment_security.qq,
            default_character_pack_id=instance_context.character_pack_id,
            wake_words=effective_bot_config.wake_words,
        )
        engine.bind_qq_delivery_port(QQToolDeliveryPort(qq_gateway))
        qq_followup_tasks = AsyncTaskSupervisor(name=f"qq-followups:{instance_context.instance_id}")
        plugins.plugin_runtime.bind_notification_port(QQTextNotificationPort(qq_gateway))
    else:
        qq_gateway = None
        qq_followup_tasks = None
        plugins.plugin_runtime.bind_notification_port(NullNotificationPort())
    from companion_v01.memcore_integration.retrieval.access import MemoryReadPolicy
    from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy

    master_qq = qq_gateway.master_qq if qq_gateway is not None else str(getattr(runtime_config, "MASTER_QQ", "") or "")
    engine.owner_private_policy = OwnerPrivateSessionPolicy(
        enabled=bool(getattr(runtime_config, "OWNER_PRIVATE_SESSION_SHARED", False)),
        master_qq=master_qq,
        references=conversation_refs,
        manager=engine.memcore_manager,
        store=engine.store,
    )
    engine.memory_read_policy = MemoryReadPolicy(
        store=engine.store,
        bot_id=effective_bot_config.bot_id,
        master_qq=master_qq,
        enabled=lambda config_view=runtime_config: bool(
            getattr(config_view, "MEMORY_CROSS_CONVERSATION_ENABLED", True)
        ),
        resolve_origin=conversation_refs.resolve,
        key_path=runtime_layout.state_dir / "memory_read_cursor.key",
        private_policy=engine.owner_private_policy,
    )
    turn_coordinator = TurnCoordinator()
    for name in ("read_character_shop", "edit_character_shop"):
        handler = engine.tool_handlers.get(name)
        if handler is not None:
            handler.bind_qq_authority(master_qq=master_qq,
                                      resolve_origin=conversation_refs.resolve)
    engine.turn_coordinator = turn_coordinator
    if qq_gateway is not None:
        from companion_v01.conversation.private.mirror import OwnerPrivateGroupMemory

        engine.owner_private_group_memory = OwnerPrivateGroupMemory(
            engine=engine,
            gateway=qq_gateway,
            coordinator=turn_coordinator,
            bot_id=effective_bot_config.bot_id,
            enabled=bool(getattr(runtime_config, "OWNER_PRIVATE_GROUP_MEMORY_MIRROR", False)),
        )
        engine.memcore_manager.owner_private_group_memory = engine.owner_private_group_memory
    from companion_v01.channels.desktop.music_control import LocalMusicControlService

    engine.local_music_control = LocalMusicControlService(satellite_service, effective_bot_config.bot_id)
    session_inbox_store = SessionInboxStore(engine.store.db_path)
    engine.session_inbox_store = session_inbox_store
    session_work_queue = DurableSessionWorkQueue(session_inbox_store)
    turn_requests.bind_runtime(session_work_queue, turn_coordinator)
    from companion_v01.goals.continuation import GoalContinuationService
    continuation = GoalContinuationService(goal_service=engine.goal_service)
    continuation.bind_runtime(coordinator=turn_coordinator, queue=session_work_queue,
                              turn_requests=turn_requests, engine=engine)
    engine.goal_continuation = continuation
    handler = engine.tool_handlers.get("manage_goal")
    if handler is not None:
        handler.continuation = continuation
    return ConversationServices(
        qq_gateway=qq_gateway,
        qq_followup_tasks=qq_followup_tasks,
        turn_coordinator=turn_coordinator,
        session_inbox_store=session_inbox_store,
        session_work_queue=session_work_queue,
    )
