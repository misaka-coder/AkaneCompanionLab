"""Plugin generation services and bindings to the existing engine."""

from __future__ import annotations

from dataclasses import dataclass
import importlib.metadata
from pathlib import Path
from typing import Any

from companion_v01.engine import AkaneMemoryEngine
from companion_v01.plugins.management.service import ExtensionManagementService
from companion_v01.plugins.management.contracts import PLUGIN_SELECTION_STATE_FILENAME
from companion_v01.plugins.management.selections import PluginSelectionStore
from companion_v01.plugins.host_services.artifacts import GeneratedFileManagedArtifactSink
from companion_v01.plugins.host_services.resources import GeneratedFileResourceProvider
from companion_v01.plugins.host_services.capabilities import EnginePluginCapabilityProvider
from companion_v01.plugins.host_services.connections import ModelServicePluginConnectionProvider
from companion_v01.plugins.management.connections import PluginConnectionSettings
from companion_v01.execution.policies.limits import ExecutionResourcePolicy
from companion_v01.execution.policies.pipeline import ExecutionPolicyPipeline
from companion_v01.execution.policies.contracts import PolicySelection
from companion_v01.instances.profiles import InstanceContext, PluginSelection
from companion_v01.instances.binding import InstanceRuntimeLayout
from companion_v01.conversation.requests import HostTurnRequests
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.plugins.generations.candidate import PluginGenerationCandidateBuilder
from companion_v01.plugins.runtime import PluginGenerationRuntime
from companion_v01.plugins.installation.store import ManagedPluginArtifactStore
from companion_v01.plugins.management.market import StaticPluginMarket
from companion_v01.tools.handlers.plugins import PluginCapabilityToolBridge


def default_plugin_selections(selections: tuple[PluginSelection, ...]) -> tuple[PluginSelection, ...]:
    """Installed bundled provider opts in once; instance and saved overrides win."""
    plugin_id = "akane.lyrics.syncedlyrics"
    if any(item.plugin_id == plugin_id for item in selections):
        return selections
    try:
        distribution = importlib.metadata.distribution("akane-lyrics-syncedlyrics")
    except importlib.metadata.PackageNotFoundError:
        return selections
    if any(ep.group == "akane.plugins.v1" and ep.name == plugin_id for ep in distribution.entry_points):
        return (*selections, PluginSelection(plugin_id, True))
    return selections


@dataclass(frozen=True, slots=True)
class PluginServices:
    plugin_runtime: PluginGenerationRuntime
    extension_management_service: ExtensionManagementService
    plugin_capability_source: PluginCapabilityToolBridge


def build_plugin_services(
    *,
    runtime_layout: InstanceRuntimeLayout,
    instance_context: InstanceContext,
    runtime_config: Any,
    execution_policies: tuple[PolicySelection, ...],
    turn_requests: HostTurnRequests,
    conversation_refs: ConversationReferenceAuthority,
) -> PluginServices:
    plugin_selection_store = PluginSelectionStore(
        runtime_layout.config_dir / PLUGIN_SELECTION_STATE_FILENAME,
        defaults=default_plugin_selections(instance_context.plugins),
        instance_id=instance_context.instance_id,
    )
    plugin_artifact_store = ManagedPluginArtifactStore(
        runtime_layout.data_root / "extensions" / "plugins",
        instance_id=instance_context.instance_id,
        dependency_wheelhouse=(
            Path(str(getattr(runtime_config, "AKANE_PLUGIN_DEPENDENCY_WHEELHOUSE", "") or "").strip())
            if str(getattr(runtime_config, "AKANE_PLUGIN_DEPENDENCY_WHEELHOUSE", "") or "").strip()
            else None
        ),
        dependency_index_url=str(getattr(runtime_config, "AKANE_PLUGIN_DEPENDENCY_INDEX_URL", "") or "").strip(),
    )
    plugin_candidate_builder = PluginGenerationCandidateBuilder(
        source_resolver=plugin_artifact_store,
        service_bindings_provider=plugin_selection_store.load_service_bindings,
        bootstrap_services=tuple(item.dependency for item in execution_policies),
        project_root=Path(__file__).resolve().parents[3],
        work_root=runtime_layout.run_dir / "plugin-generations",
        plugin_storage_data_root=runtime_layout.data_root,
        plugin_storage_instance_id=instance_context.instance_id,
    )
    plugin_runtime = PluginGenerationRuntime(
        plugin_selection_store.load(),
        candidate_builder=plugin_candidate_builder,
    )
    plugin_runtime.bind_turn_router(turn_requests)
    extension_management_service = ExtensionManagementService(
        plugin_runtime=plugin_runtime,
        selection_store=plugin_selection_store,
        artifact_store=plugin_artifact_store,
        connection_settings=PluginConnectionSettings(runtime_layout.users_data_dir),
        market=StaticPluginMarket(
            str(getattr(runtime_config, "AKANE_PLUGIN_MARKET_INDEX", "") or "").strip()
            or Path(__file__).resolve().parents[3] / ".plugin-market" / "index.json"
        ),
    )
    plugin_capability_source = PluginCapabilityToolBridge(
        plugin_runtime,
        config_base_dir=runtime_layout.users_data_dir,
        conversation_ref_issuer=conversation_refs.issue,
        result_preview_chars=int(getattr(runtime_config, "AKANE_PLUGIN_RESULT_PREVIEW_CHARS", 16_000)),
    )
    return PluginServices(
        plugin_runtime=plugin_runtime,
        extension_management_service=extension_management_service,
        plugin_capability_source=plugin_capability_source,
    )


def bind_plugin_engine(
    *,
    engine: AkaneMemoryEngine,
    plugins: PluginServices,
    turn_requests: HostTurnRequests,
    runtime_layout: InstanceRuntimeLayout,
    runtime_config: Any,
    execution_resource_policy: ExecutionResourcePolicy,
    execution_policies: tuple[PolicySelection, ...],
) -> None:
    engine.plugin_observations_provider = turn_requests.prompt_context
    engine.executor_broker.resource_policy = execution_resource_policy
    engine.executor_broker.execution_policies = ExecutionPolicyPipeline(
        execution_policies, source=plugins.plugin_capability_source
    )
    engine.plugin_steering_observer = turn_requests.steering_results
    engine.plugin_skill_roots_provider = plugins.plugin_runtime.skill_roots
    plugins.plugin_runtime.bind_capability_provider(EnginePluginCapabilityProvider(engine))
    plugins.plugin_capability_source.bind_approval_store(engine._get_approval_store())
    plugins.plugin_runtime.bind_connection_provider(
        ModelServicePluginConnectionProvider(
            engine, runtime_config, connection_settings=plugins.extension_management_service.connection_settings
        )
    )
    generated_file_service = engine._get_generated_file_service()
    if generated_file_service is not None:
        plugins.plugin_capability_source.bind_result_sink(GeneratedFileManagedArtifactSink(generated_file_service))
        plugins.plugin_runtime.bind_managed_artifact_sink(GeneratedFileManagedArtifactSink(generated_file_service))
        plugins.plugin_runtime.bind_resource_provider(
            GeneratedFileResourceProvider(generated_file_service, work_root=runtime_layout.run_dir / "plugin-inputs")
        )
