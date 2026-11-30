"""Bind child execution to the existing host, tools and durable Job store."""
from __future__ import annotations
from .subagents.providers import InProcessSubagentProvider, SubagentProviderRegistry
from .subagents.driver import EngineSubagentDriver
from .subagents.jobs import HostSubagentJobRuntime
from ..conversation.agent_messages import AgentMessageService, AgentReplySenders
from ..tools.handlers.agent_messages import AgentMessageToolHandler
from ..tools.handlers.subagent import SpawnSubagentToolHandler, ManageSubagentsToolHandler
from .completions.dispatch import publish_subagent_progress
from ..jobs.due import HostLoopDuePort
from .subagents.model_route import resolve_subagent_route


def build_subagent_runtime(*, engine, store, background_tasks, completion_publisher,
                           completion_work, conversation_ref_issuer,
                           turn_requests=None, inbox_store=None):
    """Create and bind the real child runtime; all supplied services are reused."""
    subagent_providers = SubagentProviderRegistry()
    subagent_driver = EngineSubagentDriver(engine)
    subagent_providers.register(InProcessSubagentProvider(subagent_driver))
    engine.host_due_port = HostLoopDuePort()
    if engine.memcore_manager is not None:
        engine.memcore_manager.bind_due_port(engine.host_due_port)
    host_subagent_jobs = HostSubagentJobRuntime(
        store=store,
        providers=subagent_providers,
        provider_name="in_process",
        background_tasks=background_tasks,
        completion_publisher=completion_publisher,
        task_controller=subagent_driver.control,
        completion_work=completion_work,
        memory_deleter=getattr(getattr(engine, "memcore_manager", None), "forget_subagent", None),
        due_port=engine.host_due_port,
        recovery_route_resolver=lambda job: resolve_subagent_route(engine,
            model_override=store.get_agent_model_preference(owner=job.owner,
                character_pack_id=job.character_pack_id, channel=job.channel,
                agent_id=job.payload["child_session_id"])["model_override"]),
    )
    engine.host_subagent_jobs = host_subagent_jobs
    # One communication entry for both sides. It routes and records only; the
    # channel, the parent queue and the child mailbox stay their own owners.
    agent_messages = AgentMessageService(
        engine=engine,
        subagent_jobs=host_subagent_jobs,
        turn_requests=turn_requests,
        inbox_store=inbox_store,
        conversation_ref_issuer=conversation_ref_issuer,
        p2p_index=engine.collaboration.p2p if getattr(engine, "collaboration", None) is not None else None,
    )
    engine.agent_messages = agent_messages
    engine.agent_reply_senders = AgentReplySenders()
    engine.publish_subagent_progress = lambda **kwargs: publish_subagent_progress(engine, **kwargs)
    engine.tool_handlers["spawn_subagent"] = SpawnSubagentToolHandler(
        engine=engine, runtime=host_subagent_jobs, conversation_ref_issuer=conversation_ref_issuer
    )
    engine.tool_handlers["manage_subagents"] = ManageSubagentsToolHandler(runtime=host_subagent_jobs, engine=engine)
    engine.tool_handlers["agent_message"] = AgentMessageToolHandler(service=agent_messages)
    from ..activities.service import RoleActivityService
    engine.role_activities = RoleActivityService(engine=engine, caller=engine.program_capabilities,
                                                 store=store, runtime=host_subagent_jobs,
                                                 reference_issuer=conversation_ref_issuer)
    engine.initiative_targets = engine.role_activities.targets
    if "initiative_rule" in engine.tool_handlers:
        engine.tool_handlers["initiative_rule"].bind_activities(engine=engine, activities=engine.role_activities)
    return host_subagent_jobs
