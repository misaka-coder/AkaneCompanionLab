"""Single-Bot service container and public turn/lifecycle entrypoints."""

from __future__ import annotations
from .prompts.assembly import ModelContextMixin
from .replies.normalization import ReplyOutputMixin
from .memcore_integration.writes.metadata import MemoryMetadataMixin
from .engine_services.vision import VisionEngineMixin
from .engine_services.visual_state import VisualStateMixin
from .agent.generation.failures import GenerationInputFailureMixin
from .agent.generation.request import GenerationEvidenceMixin

import logging
import threading
import time
from contextvars import copy_context
from pathlib import Path
from typing import Any, Callable, Generator

import config

from .materials.references.transfer import ArtifactBroker
from .background_tasks import BackgroundTaskRunner
from companion_v01.tools.exposure.registry import CapabilityRegistry
from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.tools.exposure.offers import ServerLocalOfferIndex
from companion_v01.instances.profiles import InstanceContext, build_local_default_instance_context
from companion_v01.instances.binding import InstanceRuntimeLayout, require_instance_owned_path
from .model_runtime.runtime import LLMRuntime
from .model_runtime.requests.cancellation import ModelRequestCancelled
from companion_v01.channels.protocol import (
    DESKTOP_PET_DEFAULT_CAPABILITIES,
)
from companion_v01.care.runtime import CareModulePort
from companion_v01.music.feature import MusicFeature
from companion_v01.host.security.deployment import QQChannelRuntimeConfig
from companion_v01.channels.modes import ModeProfileRegistry
from .replies.client_projection import OutputAdapterRegistry
from companion_v01.characters.profiles import PERSONA
from .agent.runtime import run_turn
from .embeddings.assembly import EmbeddingFactoryMixin
from .embeddings.diagnostics import EmbeddingDiagnosticsMixin
from .engine_services.service_factories import (
    ServiceFactoryMixin,
)
from .care.feature import CareFeature
from .conversation.private.scope import current_private_scope, desktop_care_scope
from .agent.turns.context import coerce_bool
from .engine_services.materials import MaterialServiceFactoryMixin, MaterialInputsMixin
from companion_v01.channels.desktop.inbound.attachments import DesktopAttachmentIngressMixin
from companion_v01.channels.desktop.delivery.material_files import DesktopMaterialFilesMixin
from companion_v01.channels.desktop.views.materials import DesktopMaterialPanelMixin
from .channels.desktop.material_actions import DesktopMaterialActionsMixin
from .channels.qq.inbound.attachment_ingest import QQAttachmentIngressMixin
from .memcore_integration.writes.guards import _MEMCORE_OPEN_TURN_GUARD
from .memcore_integration.host import MemoryHostMixin
from .engine_services.tool_execution import (
    ToolExecutionMixin,
)
from .agent.generation.runtime import ModelGenerationMixin
from companion_v01.characters.persona_cards import PersonaCardService
from .agent.execution_rhythm import ExecutionRhythmService
from .prompts.builder import PromptBuilder
from .prompts.profiles import PromptProfileRegistry
from charpack_core.resource_manifest import ResourceManifest
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.characters.stickers import StickerAssetService

from .engine_services import visual_state
from companion_v01.vision.service import VisionObservationService
from .store import MemoryStore
from .collaboration.service import CollaborationService
from .goals.service import GoalService
from .questions import QuestionService
from .engine_services.vision import VisionObservationRouter


class _ContextBoundGenerator:
    """Advance one generator inside the same Context for its whole lifetime.

    Starlette may iterate a synchronous response generator from different
    copied AnyIO contexts. ContextVar tokens cannot be reset from a different
    Context, and turn-scope state would otherwise disappear between yields.
    """

    def __init__(self, generator: Generator[dict[str, Any], None, None]) -> None:
        self._generator = generator
        self._context = copy_context()
        self._closed = False

    def __iter__(self) -> _ContextBoundGenerator:
        return self

    def __next__(self) -> dict[str, Any]:
        if self._closed:
            raise StopIteration
        try:
            return self._context.run(next, self._generator)
        except StopIteration:
            self._closed = True
            raise

    def send(self, value: None) -> dict[str, Any]:
        if self._closed:
            raise StopIteration
        try:
            return self._context.run(self._generator.send, value)
        except StopIteration:
            self._closed = True
            raise

    def throw(self, *args: Any) -> dict[str, Any]:
        if self._closed:
            raise StopIteration
        try:
            return self._context.run(self._generator.throw, *args)
        except StopIteration:
            self._closed = True
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._context.run(self._generator.close)


logger = logging.getLogger("akane.engine")

# Bump only when the stable final-request layout changes incompatibly. Keeping
# the version inside the routing digest prevents a provider cache bucket built
# from an older prefix layout from shadowing a newly stabilized conversation.
PROMPT_CACHE_LAYOUT_VERSION = "responses-unified-timeline-v3"



def resolve_engine_workspace_root(
    *,
    instance_context: InstanceContext,
    runtime_layout: InstanceRuntimeLayout | None,
    configured_root: str,
) -> str | Path:
    configured = str(configured_root or "").strip()
    if runtime_layout is None or instance_context.is_compatibility_default:
        return configured
    if configured:
        return require_instance_owned_path(
            runtime_layout,
            configured,
            reason="workspace_path_outside_instance_root",
        )
    return runtime_layout.workspace_dir


def resolve_engine_memcore_storage_path(
    *,
    instance_context: InstanceContext,
    runtime_layout: InstanceRuntimeLayout | None,
    configured_path: str,
    engine_dir: Path,
) -> Path:
    configured = str(configured_path or "").strip()
    if runtime_layout is not None and not instance_context.is_compatibility_default:
        if configured:
            return require_instance_owned_path(
                runtime_layout,
                configured,
                reason="memcore_path_outside_instance_root",
            )
        return Path(engine_dir) / "memcore_v01.db"
    return Path(configured) if configured else Path(engine_dir) / "memcore_v01.db"


from .agent.controls.input_recording import TurnSteeringMemoryMixin
from .agent.turns.images import AgentImageInputsMixin
from companion_v01.channels.desktop.inbound.screen_frames import DesktopScreenInputsMixin

from .agent.turns.persistence import TurnPersistenceMixin
from .initiative.outcome import InitiativeOutcomeMixin

class AkaneMemoryEngine(
    ModelGenerationMixin,
    ToolExecutionMixin,
    MemoryHostMixin,
    TurnSteeringMemoryMixin,
    TurnPersistenceMixin,
    InitiativeOutcomeMixin,
    AgentImageInputsMixin,
    DesktopScreenInputsMixin,
    QQAttachmentIngressMixin,
    DesktopAttachmentIngressMixin,
    DesktopMaterialFilesMixin,
    DesktopMaterialPanelMixin,
    DesktopMaterialActionsMixin,
    ReplyOutputMixin,
    ModelContextMixin,
    MemoryMetadataMixin,
    VisionEngineMixin,
    VisualStateMixin,
    GenerationInputFailureMixin,
    GenerationEvidenceMixin,
    MaterialInputsMixin,
    MaterialServiceFactoryMixin,
    EmbeddingFactoryMixin,
    EmbeddingDiagnosticsMixin,
    ServiceFactoryMixin,
):
    _coerce_bool = staticmethod(coerce_bool)

    def __init__(
        self,
        base_dir: Path,
        resource_manifest: ResourceManifest | None = None,
        desktop_pet_character_resources: Any = None,
        instance_context: InstanceContext | None = None,
        runtime_layout: InstanceRuntimeLayout | None = None,
        plugin_capability_source: Any = None,
        extension_management_service: Any = None,
        stable_system_blocks_provider: Callable[[], tuple[str, ...]] | None = None,
        qq_channel_config: QQChannelRuntimeConfig | None = None,
        capability_offer_source: Any = None,
        settings: BotSettingsView | None = None,
        memcore_profiles_store: Any = None,
        memcore_context_profiles: Any = None,
        collaboration_bot_id: str = "",
        conversation_reference_resolver: Callable[[str], Any] | None = None,
    ):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.instance_context = instance_context or build_local_default_instance_context()
        self.runtime_layout = runtime_layout
        self.settings = settings or BotSettingsView.from_config(config)
        self.memcore_profiles_store = memcore_profiles_store
        self.memcore_context_profiles = memcore_context_profiles
        artifact_data_root = runtime_layout.data_root if runtime_layout is not None else self.base_dir.resolve().parent
        self.artifact_broker = ArtifactBroker(
            instance_id=self.instance_context.instance_id,
            data_root=artifact_data_root,
        )
        self.capability_config_base_dir = (
            runtime_layout.users_data_dir
            if runtime_layout is not None
            else Path(getattr(config, "DATA_DIR", "users_data") or "users_data")
        )
        self.logs_dir = (
            runtime_layout.logs_dir
            if runtime_layout is not None
            else Path(getattr(config, "LOG_DIR", "logs") or "logs")
        )
        configured_workspace = str(getattr(config, "AKANE_WORKSPACE_ROOT", "") or "").strip()
        self.workspace_root = resolve_engine_workspace_root(
            instance_context=self.instance_context,
            runtime_layout=runtime_layout,
            configured_root=configured_workspace,
        )
        configured_memcore = str(getattr(config, "MEMCORE_STORAGE_PATH", "") or "").strip()
        self.memcore_storage_path = resolve_engine_memcore_storage_path(
            instance_context=self.instance_context,
            runtime_layout=runtime_layout,
            configured_path=configured_memcore,
            engine_dir=self.base_dir,
        )
        self.plugin_capability_source = plugin_capability_source
        self.extension_management_service = extension_management_service
        self.stable_system_blocks_provider = stable_system_blocks_provider
        self.plugin_hook_broker: Any = None
        self.qq_channel_config = qq_channel_config
        self.capability_offer_source = capability_offer_source
        self.resource_manifest = resource_manifest
        self.desktop_pet_character_resources = desktop_pet_character_resources
        self.care_feature = CareFeature(
            resources=desktop_pet_character_resources,
            module=CareModulePort.from_feature(
                enabled=bool(self.instance_context.features.care),
                storage_path=self.base_dir / "care_runtime.json",
                reset_baseline_on_start=not self.instance_context.is_compatibility_default,
                known_conversations=lambda: self.store.list_care_conversation_origins(
                    master_qq=getattr(getattr(self, "owner_private_policy", None), "master_qq", "")),
            ),
        )
        self.store = MemoryStore(self.base_dir)
        self.collaboration = CollaborationService(
            self.store.db_path, bot_id=collaboration_bot_id or self.instance_context.instance_id, engine=self,
            store=self.store.collaboration_store, reference_resolver=conversation_reference_resolver,
        )
        self.goal_service = GoalService(store=self.store)
        self.question_service = QuestionService(store=self.store)
        rhythm_config_dir = runtime_layout.config_dir if runtime_layout is not None else self.base_dir
        self.execution_rhythm_service = ExecutionRhythmService(rhythm_config_dir / "execution_rhythm.json")
        self.embedding_provider = self._build_embedding_provider()
        self.llm = LLMRuntime(
            log_dir=self.logs_dir,
            instance_id=self.instance_context.instance_id,
            settings=self.settings,
            config_module=config,
        )
        self.memcore_manager = self._build_memcore_manager()
        if self.memcore_manager is not None:
            self.memcore_manager.note_store = self.store
            self.memcore_manager.recover_experience_notes()
        self.background_tasks = BackgroundTaskRunner(
            {
                "attachment": int(getattr(config, "BACKGROUND_ATTACHMENT_WORKERS", 3) or 3),
                "timeline": int(getattr(config, "BACKGROUND_TIMELINE_WORKERS", 1) or 1),
                "host-jobs": int(getattr(config, "BACKGROUND_HOST_JOB_WORKERS", 2) or 2),
                "subagents": int(getattr(config, "BACKGROUND_SUBAGENT_WORKERS", 0)),
            },
            default_workers=int(getattr(config, "BACKGROUND_DEFAULT_WORKERS", 1) or 1),
        )
        self.memory_timeline_service = None
        self.workspace_file_service = self._get_workspace_file_service()
        self.attachment_inbox_service = self._get_attachment_inbox_service()
        if self.settings.vision_enabled:
            self.vision_observation_router: VisionObservationRouter | None = VisionObservationRouter(
                store=self.store,
                attachment_service=self.attachment_inbox_service,
            )
        else:
            self.vision_observation_router = None
        self.persona_card_service = PersonaCardService(store=self.store)
        self.local_media_executor = self._create_local_media_executor()
        self.generated_file_service = self._get_generated_file_service()
        sticker_assets_dir = (
            Path(getattr(resource_manifest, "assets_dir"))
            if resource_manifest is not None and getattr(resource_manifest, "assets_dir", None)
            else Path(__file__).resolve().parent.parent / "web" / "assets"
        )
        self.sticker_assets = StickerAssetService(assets_dir=sticker_assets_dir)
        if self.settings.vision_enabled:
            self.vision_service: VisionObservationService | None = VisionObservationService(
                self.base_dir / "vision_cache",
                store=self.store,
                resource_manifest=self.resource_manifest,
                on_observation_ready=(
                    self.vision_observation_router.handle if self.vision_observation_router is not None else None
                ),
                settings=self.settings,
                config_module=config,
            )
        else:
            self.vision_service = None
        self.attachment_ingest_service = self._get_attachment_ingest_service()
        self.prompt_builder = PromptBuilder(
            PERSONA,
            stable_system_blocks_provider=self.stable_system_blocks_provider,
        )
        self.mode_profile_registry = ModeProfileRegistry()
        self.prompt_profile_registry = PromptProfileRegistry()
        self.output_adapters = OutputAdapterRegistry()
        from companion_v01.mcp.runtime import McpHostManager
        from companion_v01.mcp.management import McpManagementService
        from companion_v01.tools.orchestration.workspace import OrchestrationWorkspaceStore

        self.mcp_host_manager = McpHostManager()
        self.mcp_management_service = McpManagementService(
            base_dir=self.capability_config_base_dir,
            manager=self.mcp_host_manager,
        )
        self.orchestration_workspaces = OrchestrationWorkspaceStore()
        self.tool_handlers = self._build_tool_handlers()
        # Server-local offer index for all concrete in-process handlers. Static
        # handlers are always ready; handlers with capability_status() are probed.
        _server_offer_index = ServerLocalOfferIndex()
        _server_offer_index.replace_handlers(self.tool_handlers)
        self.capability_registry = CapabilityRegistry(
            offer_source=capability_offer_source,
            server_offer_index=_server_offer_index,
        )
        self.executor_broker = ExecutorBroker(capability_offer_source)
        from .plugins.host_services.program import ProgramCapabilityCaller
        self.program_capabilities = ProgramCapabilityCaller(
            resolve_handlers=self._resolve_tool_handlers,
            resolve_selection=self._resolve_capability_selection,
            broker=self.executor_broker,
        )
        self.music_feature = MusicFeature(
            store=self.store, materials=self.generated_file_service,
            caller=self.program_capabilities, background_tasks=self.background_tasks,
        )
        self._close_lock = threading.RLock()
        self._closed = False
        self._close_status: dict[str, Any] | None = None

    def get_care_module(self) -> CareModulePort:
        care = getattr(self, "care_feature", None)
        return care.module if care is not None else CareModulePort.disabled("not_configured")

    def care_feature_status(self) -> dict[str, Any]:
        return self.get_care_module().status_payload()

    def care_enabled_for_context(self, *, character_pack_id, client_context) -> bool:
        care = getattr(self, "care_feature", None)
        return care is not None and care.enabled_for_context(
            character_pack_id=character_pack_id, client_context=client_context)

    @desktop_care_scope
    def build_desktop_care_snapshot(self, *, profile_user_id, character_pack_id,
                                   session_id="", legacy_state=None, now_ms=None):
        if getattr(self, "care_feature", None) is None:
            return self.get_care_module().disabled_result()
        return self.care_feature.build_desktop_care_snapshot(
            scope=current_private_scope(self), profile_user_id=profile_user_id,
            character_pack_id=character_pack_id, session_id=session_id,
            legacy_state=legacy_state, now_ms=now_ms)

    @desktop_care_scope
    def manage_desktop_care_action(self, *, profile_user_id, character_pack_id,
                                  action, item_id="", session_id="", request_id="", now_ms=None):
        if getattr(self, "care_feature", None) is None:
            return self.get_care_module().disabled_result()
        return self.care_feature.manage_desktop_care_action(
            scope=current_private_scope(self), profile_user_id=profile_user_id,
            character_pack_id=character_pack_id, action=action, item_id=item_id,
            session_id=session_id, request_id=request_id, now_ms=now_ms)

    def reload_model_services(
        self,
        *,
        settings: BotSettingsView | None = None,
    ) -> dict[str, Any]:
        self.settings = settings or BotSettingsView.from_config(config)
        result: dict[str, Any] = {
            "llm": self.llm.reload_from_config(settings=self.settings),
            "vision": {"status": "disabled"},
        }
        if self.vision_service is not None:
            result["vision"] = self.vision_service.reload_client(settings=self.settings)
        return result

    def build_resource_manifest(
        self,
        *,
        profile_user_id: str = "",
        client_mode: str = "",
        character_pack_id: str = "",
    ) -> dict[str, Any]:
        resource_manifest = self._resolve_resource_manifest_for_client(
            client_mode=client_mode,
            character_pack_id=character_pack_id,
        )
        return visual_state.build_resource_manifest(
            self,
            profile_user_id=profile_user_id,
            resource_manifest=resource_manifest,
        )


    def request_shutdown(self) -> None:
        """Signal cooperative workers before bounded shutdown joins begin."""

        from .model_runtime.cooldown import retire_runtime
        retire_runtime(getattr(self, "llm", None))
        subagents = getattr(self, "host_subagent_jobs", None)
        if subagents is not None:
            subagents.request_shutdown()
        execution_provider = getattr(self, "execution_provider", None)
        request_execution_shutdown = getattr(execution_provider, "request_shutdown", None)
        if callable(request_execution_shutdown):
            try:
                request_execution_shutdown()
            except Exception:
                logger.warning("execution provider shutdown signal failed")
        # MemCore stops accepting writes when signalled. Its close below owns
        # that signal, after attachment and vision workers have finished writing.

    def close(self) -> dict[str, Any]:
        """Stop all known writers before the process can be replaced/migrated."""

        with self._close_lock:
            if self._closed and not (self._close_status or {}).get("retryable"):
                return self.close_status()
            self._closed = True
            self._close_status = None
        self.request_shutdown()

        failures: list[str] = []
        deadline = time.monotonic() + 20.0

        def remaining(*, cap: float | None = None) -> float:
            value = max(0.0, deadline - time.monotonic())
            return min(value, cap) if cap is not None else value

        background_tasks = getattr(self, "background_tasks", None)
        if background_tasks is not None:
            try:
                if not background_tasks.close(timeout=remaining(cap=5.0)):
                    failures.append("background_tasks_timeout")
            except Exception:
                failures.append("background_tasks_close_failed")

        if not failures:
            service = getattr(self, "vision_service", None)
            close = getattr(service, "close", None)
            if callable(close):
                try:
                    if close(timeout=remaining(cap=5.0)) is False:
                        failures.append("vision_service_timeout")
                except Exception:
                    failures.append("vision_service_close_failed")

        if not failures:
            browser_handler = (getattr(self, "tool_handlers", {}) or {}).get("browser_page")
            browser_close = getattr(browser_handler, "close", None)
            if callable(browser_close):
                try:
                    if browser_close(timeout=remaining(cap=5.0)) is False:
                        failures.append("browser_page_close_failed")
                except Exception:
                    failures.append("browser_page_close_failed")

            mcp_host_manager = getattr(self, "mcp_host_manager", None)
            if mcp_host_manager is not None:
                try:
                    if not mcp_host_manager.close(timeout=remaining(cap=5.0)):
                        failures.append("mcp_host_manager_timeout")
                except Exception:
                    failures.append("mcp_host_manager_close_failed")

        memcore_manager = getattr(self, "memcore_manager", None)
        if not failures and memcore_manager is not None:
            try:
                if not memcore_manager.close(timeout=remaining()):
                    failures.append("memcore_close_deferred")
            except Exception:
                failures.append("memcore_close_failed")
        # The shared model belongs to the engine, not any one memory namespace.
        # Keep it alive if a writer or background worker has not drained yet.
        if not failures:
            clients = self.__dict__.get("_subagent_route_clients", {})
            for key, client in list(clients.items()):
                close = getattr(client, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        failures.append("subagent_client_close_failed")
                        continue
                # Failed clients remain reachable for the next close attempt;
                # successful clients must not be closed twice.
                clients.pop(key, None)
            embedding_close = getattr(getattr(self, "embedding_provider", None), "close", None)
            if callable(embedding_close):
                try:
                    if embedding_close(timeout=remaining(cap=3.0)) is False:
                        failures.append("embedding_close_incomplete")
                except Exception:
                    failures.append("embedding_close_failed")
        result = {
            "status": "stopped" if not failures else "degraded",
            "reason": "closed" if not failures else "writer_shutdown_incomplete",
            "failures": failures,
            # Drainable resources retain their state after both timeout and
            # exception. Keep dependent resources open and permit another try.
            # Browser/MCP shutdown currently latch closed before draining:
            # retrying them could report success without proving the drain.
            "retryable": bool(failures) and all(
                failure in {
                    "background_tasks_timeout", "background_tasks_close_failed",
                    "vision_service_timeout", "vision_service_close_failed",
                    "memcore_close_deferred",
                    "memcore_close_failed", "subagent_client_close_failed",
                    "embedding_close_incomplete", "embedding_close_failed",
                }
                for failure in failures
            ),
        }
        if failures:
            # Restart preparation can only report a generic reason; keep the
            # concrete writer names here so a failed drain stays diagnosable.
            logger.warning("engine shutdown incomplete failures=%s", ",".join(failures))
            if "background_tasks_timeout" in failures:
                logger.warning("background shutdown pending lanes=%s", background_tasks.snapshot()["lanes"])
        with self._close_lock:
            self._close_status = dict(result)
        return result

    def close_status(self) -> dict[str, Any]:
        """Return the recorded shutdown result without repeating the close."""

        with self._close_lock:
            if self._closed and self._close_status is None:
                return {
                    "status": "degraded",
                    "reason": "writer_shutdown_in_progress",
                    "failures": ["shutdown_in_progress"],
                    "retryable": True,
                }
            return dict(self._close_status or {})

    def _build_memcore_manager(self):
        try:
            from .memcore_integration import MemcoreManager

            manager = MemcoreManager.from_engine(self)
            status = manager.status()
            if status.get("enabled") and not status.get("available"):
                logger.warning("memcore backend requested but unavailable: %s", status.get("reason") or "unknown")
            return manager
        except Exception as exc:
            logger.warning("memcore manager disabled during setup: %s", exc)
            return None

    def migrate_memcore_legacy_path_projections(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Explicit pre-traffic maintenance for legacy path-damage projections.

        Never runs on the ordinary request path.  Returns per-namespace
        migration reports and aggregate counts without payload text.
        """

        manager = getattr(self, "memcore_manager", None)
        runner = getattr(manager, "run_legacy_path_projection_migration", None)
        if not callable(runner):
            return {
                "ok": False,
                "status": "unavailable",
                "reason": "memcore_migration_unavailable",
                "dry_run": bool(dry_run),
            }
        try:
            return runner(dry_run=bool(dry_run))
        except Exception as exc:
            return {
                "ok": False,
                "status": "failed",
                "reason": f"{type(exc).__name__}",
                "dry_run": bool(dry_run),
            }




    def _runtime_settings_view(self) -> BotSettingsView:
        current = getattr(self, "settings", None)
        if isinstance(current, BotSettingsView):
            return current
        current = BotSettingsView.from_config(config)
        self.settings = current
        return current


    def process_turn(self, payload: dict[str, Any]) -> dict[str, Any]:
        from .conversation.private.scope import private_turn_scope

        with private_turn_scope(self, payload):
            return self._process_turn_scoped(payload)

    def _process_turn_scoped(self, payload: dict[str, Any]) -> dict[str, Any]:
        guard_token = _MEMCORE_OPEN_TURN_GUARD.set({})
        exit_reason = "turn_scope_exited_open"
        try:
            generator = self._run_turn_core(payload, mode="sync")
            while True:
                try:
                    event = next(generator)
                except StopIteration as stop:
                    return stop.value
                generator.close()
                raise RuntimeError("turn_sync_path_emitted_stream_event")
        except ModelRequestCancelled:
            exit_reason = "turn_scope_revoked"
            return self._cancelled_model_turn_output()
        except BaseException:
            exit_reason = "turn_processing_exception"
            raise
        finally:
            self._abort_open_memcore_turn_guard(reason=exit_reason)
            _MEMCORE_OPEN_TURN_GUARD.reset(guard_token)

    @staticmethod
    def _cancelled_model_turn_output() -> dict[str, Any]:
        """Pre-generation cancellation has no completed model/tool output."""
        return {"status": "stopped", "reason": "turn_scope_revoked", "speech": "",
                "speech_segments": [], "tool_events": [], "npc_turns": [],
                "execution_cancellations": []}

    _run_turn_core = run_turn


    def process_voice_turn_stream(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        source_id: str,
        memcore_turn_id: str,
        voice_turn_id: str,
        message: str,
        timestamp: int,
        playback_context: str = "",
        conversation_ref: str = "",
    ) -> Generator[dict[str, Any], None, None]:
        """Run the normal Thinking Agent over an already committed voice turn."""

        normalized_source_id = str(source_id or "").strip()
        normalized_turn_id = str(memcore_turn_id or "").strip()
        normalized_voice_turn_id = str(voice_turn_id or "").strip()
        normalized_message = str(message or "").strip()
        if not normalized_source_id or not normalized_turn_id or not normalized_voice_turn_id or not normalized_message:
            raise ValueError("voice_precommitted_turn_invalid")
        return self.process_turn_stream(
            {
                "message": normalized_message,
                "user_id": str(session_id or ""),
                "real_user_id": str(profile_user_id or ""),
                "character_pack_id": str(character_pack_id or ""),
                "timestamp": int(timestamp or time.time()),
                "client_mode": "desktop_pet",
                "_memory_desktop_ref": conversation_ref,
                "transient_user_message": True,
                "transient_assistant_message": True,
                "client_capabilities": [*DESKTOP_PET_DEFAULT_CAPABILITIES, "speech_units_v1"],
                # The realtime voice loop always speaks its reply; the capability
                # alone would not say so.
                "voice_output_enabled": True,
            },
            _precommitted_memcore_turn={
                "source_id": normalized_source_id,
                "turn_id": normalized_turn_id,
                "voice_turn_id": normalized_voice_turn_id,
            },
            **({"_voice_playback_context": playback_context} if playback_context else {}),
        )

    def process_voice_candidate_stream(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        voice_turn_id: str,
        message: str,
        timestamp: int,
        playback_context: str = "",
        conversation_ref: str = "",
    ) -> Generator[dict[str, Any], None, None]:
        """Generate a non-persistent, tool-free candidate from provisional ASR text."""

        normalized_voice_turn_id = str(voice_turn_id or "").strip()
        normalized_message = str(message or "").strip()
        if not normalized_voice_turn_id or not normalized_message:
            raise ValueError("voice_candidate_turn_invalid")
        return self.process_turn_stream(
            {
                "message": normalized_message,
                "user_id": str(session_id or ""),
                "real_user_id": str(profile_user_id or ""),
                "character_pack_id": str(character_pack_id or ""),
                "timestamp": int(timestamp or time.time()),
                "client_mode": "desktop_pet",
                "_memory_desktop_ref": conversation_ref,
                "transient_user_message": True,
                "transient_assistant_message": True,
                "voice_speculative_candidate": True,
                "client_capabilities": [*DESKTOP_PET_DEFAULT_CAPABILITIES, "speech_units_v1"],
                "voice_output_enabled": True,
            },
            **({"_voice_playback_context": playback_context} if playback_context else {}),
        )

    def process_turn_stream(
        self,
        payload: dict[str, Any],
        *,
        _precommitted_memcore_turn: dict[str, str] | None = None,
        _voice_playback_context: str = "",
    ) -> _ContextBoundGenerator:
        return _ContextBoundGenerator(
            self._process_turn_stream_scoped(
                payload,
                _precommitted_memcore_turn=_precommitted_memcore_turn,
                **({"_voice_playback_context": _voice_playback_context} if _voice_playback_context else {}),
            )
        )

    def _process_turn_stream_scoped(
        self,
        payload: dict[str, Any],
        **kwargs,
    ) -> Generator[dict[str, Any], None, None]:
        from .conversation.private.scope import private_turn_scope

        with private_turn_scope(self, payload):
            yield from self._process_turn_stream_inner(payload, **kwargs)

    def _process_turn_stream_inner(
        self,
        payload: dict[str, Any],
        *,
        _precommitted_memcore_turn: dict[str, str] | None = None,
        _voice_playback_context: str = "",
    ) -> Generator[dict[str, Any], None, None]:
        guard_token = _MEMCORE_OPEN_TURN_GUARD.set({})
        exit_reason = "turn_stream_scope_exited_open"
        try:

            core = self._run_turn_core(
                payload,
                mode="stream",
                _precommitted_memcore_turn=_precommitted_memcore_turn,
                **({"_voice_playback_context": _voice_playback_context} if _voice_playback_context else {}),
            )
            from .conversation.private.scope import current_private_scope
            private = current_private_scope(self)
            try:
                for event in core:
                    if private and private.proactive_guard:
                        private.proactive_guard.before_event(event)
                    yield event
            finally:
                core.close()
        except ModelRequestCancelled:
            exit_reason = "turn_scope_revoked"
            output = self._cancelled_model_turn_output()
            yield {"type": "turn_stopped", "reason": output["reason"], "payload": output}
        except GeneratorExit:
            raise
        except BaseException:
            exit_reason = "turn_stream_processing_exception"
            raise
        finally:
            self._abort_open_memcore_turn_guard(reason=exit_reason)
            _MEMCORE_OPEN_TURN_GUARD.reset(guard_token)
