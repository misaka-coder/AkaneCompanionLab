"""Bind the original job Store and task runtimes over one engine."""

from __future__ import annotations
from companion_v01.agent.assembly import build_subagent_runtime
from dataclasses import dataclass
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.processes import HostExecutionJobRuntime
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.plugins.host_services.tasks import HostTaskProvider
from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.jobs.workflows.runtime import HostWorkflowJobRuntime
from companion_v01.jobs.workflows.assets import WorkflowJobAssetStore
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.instances.binding import InstanceRuntimeLayout
from companion_v01.capabilities.adapters.comfyui import ComfyUiWorkflowRunner
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.bots.bindings.plugins import PluginServices


# Tools that emit or accept revN references resolve them through the job store.
# A tool that prints revN in its result but is missing here silently degrades to
# raw SHA-256 output and rejects the revN that project_inspect just handed back,
# so new reference-aware tools must be registered in the same change.
REFERENCE_STORE_TOOLS = (
    "open_memory",
    "browse_memory",
    "read_memory_timeline",
    "list_memory_conversations",
    "project_inspect",
    "write_file",
    "edit",
    "apply_patch",
    "manage_goal",
    "manage_question",
    "initiative_rule",
)


@dataclass(frozen=True, slots=True)
class HostJobServices:
    job_store: HostJobStore
    host_tool_jobs: HostToolJobRuntime
    host_subagent_jobs: HostSubagentJobRuntime
    host_execution_jobs: HostExecutionJobRuntime
    host_workflow_jobs: HostWorkflowJobRuntime


def build_host_job_services(
    *,
    engine: AkaneMemoryEngine,
    plugins: PluginServices,
    conversation_refs: ConversationReferenceAuthority,
    runtime_layout: InstanceRuntimeLayout,
    turn_requests: object | None = None,
    inbox_store: object | None = None,
) -> HostJobServices:
    job_store = HostJobStore(engine.store.db_path)
    engine.job_store = job_store
    if engine.memcore_manager is not None:
        engine.memcore_manager.reference_store = job_store
    for name in REFERENCE_STORE_TOOLS:
        handler = engine.tool_handlers.get(name)
        if handler is not None:
            handler.reference_store = job_store
    plugins.plugin_runtime.bind_task_provider(
        HostTaskProvider(job_store, generation_active=plugins.plugin_runtime.generation_active)
    )
    host_tool_jobs = HostToolJobRuntime(
        engine=engine,
        store=job_store,
        background_tasks=engine.background_tasks,
        conversation_ref_issuer=conversation_refs.issue,
    )
    engine.host_tool_jobs = host_tool_jobs
    bind_revocation = getattr(plugins.plugin_runtime, "bind_capability_revocation_listener", None)
    if callable(bind_revocation):
        bind_revocation(host_tool_jobs.revoke_capabilities)
    host_subagent_jobs = build_subagent_runtime(
        engine=engine, store=job_store, background_tasks=engine.background_tasks,
        completion_publisher=host_tool_jobs.publish_completion,
        completion_work=host_tool_jobs.completion_work,
        conversation_ref_issuer=conversation_refs.issue,
        turn_requests=turn_requests,
        inbox_store=inbox_store,
    )
    host_subagent_jobs.goal_continuation = getattr(engine, "goal_continuation", None)
    host_execution_jobs = HostExecutionJobRuntime(
        store=job_store,
        conversation_ref_issuer=conversation_refs.issue,
        completion_publisher=host_tool_jobs.publish_completion,
        completion_work=host_tool_jobs.completion_work,
        turn_coordinator=getattr(engine, "turn_coordinator", None),
        goal_service=getattr(engine, "goal_service", None),
    )
    exec_run_handler = engine.tool_handlers.get("run_command")
    for name in ("run_command", "read_task_output", "cancel_task", "write_command_input"):
        handler = engine.tool_handlers.get(name)
        if handler is not None:
            handler.bind_job_runtime(host_execution_jobs)
    if exec_run_handler is not None:
        host_execution_jobs.bind_provider(exec_run_handler.execution_provider)
    engine.host_execution_jobs = host_execution_jobs
    host_workflow_jobs = HostWorkflowJobRuntime(
        store=job_store,
        asset_store=WorkflowJobAssetStore(runtime_layout.users_data_dir / "_runtime" / "workflow_jobs"),
        workflow_runner=ComfyUiWorkflowRunner(config_base_dir=runtime_layout.users_data_dir),
        background_tasks=engine.background_tasks,
        executor_broker=engine.executor_broker,
    )
    engine.host_workflow_jobs = host_workflow_jobs
    return HostJobServices(
        job_store=job_store,
        host_tool_jobs=host_tool_jobs,
        host_subagent_jobs=host_subagent_jobs,
        host_execution_jobs=host_execution_jobs,
        host_workflow_jobs=host_workflow_jobs,
    )
