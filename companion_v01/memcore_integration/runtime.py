"""The existing MemcoreManager state and actual memory method composition."""

from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable

from .assembly import MemcoreConstructionMixin
from .compaction.maintenance import _CompactionCooldown
from .compaction.model_route import MemcoreCompactionRouteMixin
from .compaction.requests import MemcoreChatPrefixMixin
from .compaction.scheduling import MemcoreCompactionMixin
from .contracts import MemcoreRuntimeStatus, normalize_memory_backend, normalize_retrieval_mode, normalize_visible_scope
from .lifecycle import MemcoreLifecycleMixin
from .branches import MemcoreBranchStorageMixin
from .projection.catalog import MemcoreCatalogMixin
from .projection.custom_prompts import MemcoreCustomPromptsMixin
from .projection.tool_instructions import MemcoreToolInstructionsMixin
from .projection.renderers import MemcoreRenderersMixin
from .projection.request_observation import MemcoreRequestObservationMixin
from .projection.surfaces import MemcoreProjectionsMixin
from .projection.tool_reasoning import ClosedToolReasoningCache
from .retrieval.service import MemcoreRetrievalMixin
from .subagent_memory import MemcoreSubagentsMixin
from .support import MemcoreSupportMixin
from .writes.inputs import MemcoreInputAssemblyMixin
from .writes.notes import MemcoreExperienceNotesMixin
from .writes.materials import MemcoreMaterialWritesMixin
from .writes.metadata import MemcoreMetadataWritesMixin
from .writes.private_exchange import MemcoreCompletedHistoryMixin
from .writes.standalone import MemcoreStandaloneWritesMixin
from .writes.tools import MemcoreToolWritesMixin
from .writes.turns import MemcoreTurnWritesMixin
from .writes.voice import MemcoreVoiceProjectionMixin

logger = logging.getLogger("akane.memcore")



class MemcoreManager(
    MemcoreBranchStorageMixin,
    MemcoreExperienceNotesMixin,
    MemcoreConstructionMixin,
    MemcoreStandaloneWritesMixin,
    MemcoreToolWritesMixin,
    MemcoreMetadataWritesMixin,
    MemcoreRenderersMixin,
    MemcoreRequestObservationMixin,
    MemcoreCompactionRouteMixin,
    MemcoreChatPrefixMixin,
    MemcoreSubagentsMixin,
    MemcoreLifecycleMixin,
    MemcoreCompactionMixin,
    MemcoreSupportMixin,
    MemcoreInputAssemblyMixin,
    MemcoreTurnWritesMixin,
    MemcoreCompletedHistoryMixin,
    MemcoreVoiceProjectionMixin,
    MemcoreMaterialWritesMixin,
    MemcoreCatalogMixin,
    MemcoreCustomPromptsMixin,
    MemcoreToolInstructionsMixin,
    MemcoreProjectionsMixin,
    MemcoreRetrievalMixin,
):
    def __init__(
        self,
        *,
        backend: str,
        storage_path: Path,
        visible_scope: str,
        enable_flavor: bool,
        shadow_compare: bool,
        llm: Any,
        embedding_provider: Any,
        retrieval_mode: str = "hybrid",
        persona_text_provider: Callable[[str, str], str] | None = None,
        runtime: Any | None = None,
        context_profiles: Any | None = None,
    ) -> None:
        self.backend = normalize_memory_backend(backend)
        self._retrieval_mode = normalize_retrieval_mode(retrieval_mode, backend=self.backend)
        if self._retrieval_mode == "navigation" and embedding_provider is not None:
            raise ValueError("navigation mode does not accept an embedding provider")
        self.storage_path = Path(storage_path)
        self.reference_store = None
        self.note_store = None
        self.visible_scope = normalize_visible_scope(visible_scope)
        self.enable_flavor = bool(enable_flavor)
        self.shadow_compare = bool(shadow_compare)
        self.llm = llm
        self.embedding_provider = embedding_provider
        self._persona_text_provider = persona_text_provider
        self._context_profiles = context_profiles
        self._available = False
        self._reason = ""
        self._degraded_embedding = str(getattr(embedding_provider, "name", "") or "").lower() == "hashed"
        self._memcore_module: Any | None = None
        self._embedding: Any | None = None
        self._token_counter: Any | None = None
        self._memory_config: Any | None = None
        self._work_memory_config: Any | None = None
        self._store: Any | None = None
        self._branch_stores: dict[tuple[str,str,str], Any] = {}
        self._index: Any | None = None
        self._runtime: Any | None = runtime
        self._uses_process_runtime = False
        self._systems: dict[tuple[str, str, str], Any] = {}
        self.closed_tool_reasoning = ClosedToolReasoningCache()
        self._session_llms: dict[tuple[str, str, str], Any] = {}
        self._deleting_namespaces: set[tuple[str, str, str]] = set()
        self._index_warmup_futures: dict[tuple[str, ...], Future[Any]] = {}
        self._compaction_chat_model_overrides: dict[tuple[str, str, str], str] = {}
        self._compaction_turn_model_hints: dict[tuple[str, str, str], str] = {}
        self._warmed_index_keys: set[tuple[str, str, str]] = set()
        self._background_futures: set[Future[Any]] = set()
        self._background_compactions: dict[tuple[str, str, str, str], Future[Any]] = {}
        self._pending_compactions: dict[tuple[str, str, str, str], tuple[Any, str]] = {}
        self._compaction_retry_after: dict[tuple[str, str, str, str], _CompactionCooldown] = {}
        self._compaction_due_port = None
        self._compaction_owner_ref = uuid.uuid4().hex
        self._compaction_maintenance = {}
        self._compaction_failures = {}
        self._compaction_observations = {}
        self._compaction_observation_revision = 0
        self._namespace_epochs = {}
        self._lock = threading.RLock()
        self._jobs_condition = threading.Condition(self._lock)
        self._shutdown_event = threading.Event()
        self._closing = False
        self._closed = False
        self._close_finalizing = False
        self._deferred_close = False
        if self.backend == "legacy":
            logger.warning(
                "MEMORY_BACKEND='legacy' is deprecated and will be retired in a future release. "
                "MemCore is the authoritative memory engine. Set MEMORY_BACKEND='memcore'."
            )
        elif self.backend == "dual":
            logger.info("MEMORY_BACKEND='dual' is active as a transition/comparison mode.")
        if self.enabled:
            self._bootstrap()


    @property
    def enabled(self) -> bool:
        return self.backend != "legacy"

    @property
    def available(self) -> bool:
        return self._available

    @property
    def retrieval_mode(self) -> str:
        return self._retrieval_mode

    def status(self) -> dict[str, Any]:
        return MemcoreRuntimeStatus(
            backend=self.backend,
            enabled=self.enabled,
            available=self.available,
            storage_path=str(self.storage_path),
            visible_scope=self.visible_scope,
            enable_flavor=self.enable_flavor,
            shadow_compare=self.shadow_compare,
            retrieval_mode=self.retrieval_mode,
            degraded_embedding=self._degraded_embedding,
            reason=self._reason,
        ).to_dict()
