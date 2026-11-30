"""One reusable HTTP surface for every configured BotRuntime."""

from __future__ import annotations

from typing import Any, Callable

from fastapi import APIRouter, Request

from companion_v01.mcp.transport.dispatch import McpToolDiscoverer
from companion_v01.routes.capabilities import build_capabilities_router
from companion_v01.routes.control_center import build_control_center_router, build_control_center_snapshot_runtime_providers
from companion_v01.routes.execution_rhythm import build_execution_rhythm_router
from companion_v01.routes.memory_settings import build_memory_settings_router
from companion_v01.routes.qq_groups import build_qq_groups_router
from companion_v01.routes.core import build_core_router
from companion_v01.routes.desktop_pet import build_desktop_pet_router
from companion_v01.routes.model_services import build_model_services_router
from companion_v01.routes.petdesk import build_petdesk_router
from companion_v01.routes.plugins import build_plugins_router
from companion_v01.routes.activities import build_role_activity_router
from companion_v01.routes.system import build_system_router
from companion_v01.routes.think import build_think_router
from companion_v01.routes.voice import build_voice_router
from companion_v01.routes.scene import build_scene_router
from companion_v01.scene.composition import compose_room
from companion_v01.channels.desktop.assembly import bind_desktop_channel
from companion_v01.routes.desktop_auth import build_desktop_conversation_auth_router
from companion_v01.routes.workbench import build_workbench_router
from companion_v01.routes.workbench_collaboration import build_workbench_collaboration_router
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender


def build_bot_runtime_routers(
    *,
    runtime: Any,
    route_prefix: str,
    resolve_identity_from_query: Callable[[Request], tuple[str, str]],
    resolve_identity_from_payload: Callable[[dict], tuple[str, str]],
    log_event: Callable[..., None],
) -> tuple[APIRouter, ...]:
    """Build the same route set for any runtime; configuration supplies differences."""

    engine = runtime.engine
    config_module = runtime.config_module
    runtime_metrics = runtime.runtime_metrics
    layout = runtime.runtime_layout
    desktop = bind_desktop_channel(runtime=runtime, route_prefix=route_prefix)
    agent_event_router = getattr(runtime, "turn_requests", None)
    workflow_job_runtime = getattr(runtime, "host_workflow_jobs", None)
    workbench = DesktopWorkbench(engine=engine, queue=runtime.session_work_queue,
        references=runtime.conversation_refs, turn_requests=runtime.turn_requests,
        desktop_event_delivery=desktop.deliver, desktop_event_available=desktop.available)
    engine.desktop_workbench = workbench
    engine.agent_reply_senders.register("desktop_workbench", build_workbench_reply_sender(workbench))
    engine.agent_reply_senders.register("desktop_pet", build_workbench_reply_sender(workbench))

    return (
        build_role_activity_router(service=getattr(engine, "role_activities", None), admin_auth=runtime.admin_write_auth),
        build_desktop_conversation_auth_router(desktop.auth),
        build_workbench_router(service=workbench, auth=desktop.auth),
        build_workbench_collaboration_router(
            service=workbench, collaboration=getattr(runtime, "collaboration", None), auth=desktop.auth,
        ),
        build_scene_router(service=compose_room(runtime, route_prefix), admin_auth=runtime.admin_write_auth),
        build_core_router(
            engine=engine,
            config_module=config_module,
            instance_runtime=runtime.instance_runtime,
            resolve_identity_from_query=resolve_identity_from_query,
            runtime_metrics=runtime_metrics,
            public_guard=runtime.public_guard,
            route_prefix=route_prefix,
        ),
        build_system_router(
            engine=engine,
            runtime_metrics=runtime_metrics,
            public_guard=runtime.public_guard,
        ),
        build_think_router(
            engine=engine,
            admin_auth=desktop.auth,
            public_guard=runtime.public_guard,
            runtime_metrics=runtime_metrics,
            log_event=log_event,
            turn_coordinator=runtime.turn_coordinator,
            session_work_queue=runtime.session_work_queue,
            plugin_event_broker_provider=lambda runtime=runtime: runtime.plugin_event_broker,
            plugin_agent_event_handler_registrar=(
                agent_event_router.register_channel
                if desktop.deliver is not None
                and callable(getattr(agent_event_router, "register_channel", None))
                else None
            ),
            plugin_turn_router=agent_event_router,
            plugin_conversation_ref_issuer=runtime.conversation_refs.issue_desktop,
            desktop_agent_frame_delivery=desktop.deliver,
            desktop_agent_event_delivery=desktop.deliver,
            desktop_agent_event_available=desktop.available,
            desktop_workbench=workbench,
        ),
        build_desktop_pet_router(
            engine=engine,
            config_module=config_module,
            runtime_metrics=runtime_metrics,
            log_event=log_event,
            resolve_identity_from_query=resolve_identity_from_query,
            resolve_identity_from_payload=resolve_identity_from_payload,
            admin_auth=desktop.auth,
        ),
        build_petdesk_router(
            engine=engine,
            config_module=config_module,
            tts_client=runtime.tts_client,
            settings=runtime.settings,
            character_resources=runtime.desktop_pet_character_resources,
            runtime_metrics=runtime_metrics,
            public_guard=runtime.public_guard,
            log_event=log_event,
            capability_config_base_dir=layout.users_data_dir,
            route_prefix=route_prefix,
            admin_auth=desktop.auth,
        ),
        build_voice_router(
            engine=engine,
            admin_auth=desktop.auth,
            config_module=config_module,
            tts_client=runtime.tts_client,
            settings=runtime.settings,
            runtime_metrics=runtime_metrics,
            log_event=log_event,
            capability_config_base_dir=layout.users_data_dir,
            realtime_asr_coordinator_factory=(
                runtime.voice_runtime_service.create_coordinator
                if getattr(runtime, "voice_runtime_service", None) is not None
                else None
            ),
            realtime_asr_call_factory=(
                getattr(runtime.voice_runtime_service, "open_call", None)
                if getattr(runtime, "voice_runtime_service", None) is not None
                else None
            ),
        ),
        build_memory_settings_router(runtime=runtime),
        build_qq_groups_router(runtime=runtime),
        build_execution_rhythm_router(runtime=runtime),
        build_control_center_router(
            runtime_metrics=runtime_metrics,
            log_event=log_event,
            resolve_identity_from_query=resolve_identity_from_query,
            snapshot_runtime_providers=build_control_center_snapshot_runtime_providers(
                engine=engine,
                config_module=config_module,
                runtime_metrics=runtime_metrics,
                public_guard=runtime.public_guard,
            ),
            settings_override_store=runtime.settings_override_store,
            config_module=config_module,
            admin_auth=runtime.admin_write_auth,
        ),
        build_model_services_router(
            store=runtime.model_service_config_store,
            config_module=config_module,
            engine=engine,
            reload_model_services=runtime.reload_model_services,
            runtime_metrics=runtime_metrics,
            log_event=log_event,
            admin_auth=runtime.admin_write_auth,
        ),
        build_capabilities_router(
            engine=engine,
            config_module=config_module,
            tts_client=runtime.tts_client,
            settings=runtime.settings,
            runtime_metrics=runtime_metrics,
            log_event=log_event,
            resolve_identity_from_query=resolve_identity_from_query,
            background_tasks=getattr(engine, "background_tasks", None),
            workflow_job_runtime=workflow_job_runtime,
            mcp_tool_discoverer=McpToolDiscoverer(),
            capability_config_base_dir=layout.users_data_dir,
            workflow_runner=getattr(workflow_job_runtime, "workflow_runner", None),
        ),
        build_plugins_router(
            extension_management_service=runtime.extension_management_service,
            admin_auth=runtime.admin_write_auth,
            job_store=getattr(runtime, "job_store", None),
            job_control=getattr(runtime, "control_job", None),
            engine=engine,
            resolve_identity_from_query=resolve_identity_from_query,
        ),
    )


__all__ = ["build_bot_runtime_routers"]
