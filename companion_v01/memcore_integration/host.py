"""Compose memory methods on the existing engine, without allocating another runtime."""

from __future__ import annotations

import logging
from typing import Any

import config

from .assembly import MemoryHostAssemblyMixin
from .compaction.scheduling import MemoryCompactionHostMixin, MemorySummaryHostMixin
from .projection.request_observation import MemoryRequestObserverHostMixin
from .writes.guards import MemoryTurnGuardMixin
from .writes.inputs import InputRecordHostMixin
from .writes.materials import MaterialTraceHostMixin
from .writes.metadata import MemoryAnnotationHostMixin
from .writes.standalone import PassiveMemoryRecordsMixin, StandaloneMemoryHostMixin
from .writes.turns import MemoryTurnHostMixin

logger = logging.getLogger("akane.engine")

class MemoryHostAccessMixin:
    def _memcore_manager_if_enabled(self):
        manager = getattr(self, "memcore_manager", None)
        if manager is None or not getattr(manager, "enabled", False):
            return None
        return manager

    def _memcore_owns_compaction(self) -> bool:
        backend = str(getattr(config, "MEMORY_BACKEND", "memcore") or "memcore").strip().lower()
        if backend != "memcore":
            return False
        manager = self._memcore_manager_if_enabled()
        return manager is not None and bool(getattr(manager, "available", False))

    def _load_turn_visible_memory(
        self,
        *,
        session_id: str,
        profile_user_id: str,
        character_pack_id: str,
        user_record: dict[str, Any],
        include_transient_user_record: bool,
    ) -> list[dict[str, Any]]:
        return [dict(user_record)] if user_record else []

    def _chat_provider_protocol_for_memcore(
        self,
        *,
        chat_model_override: str = "",
        execution_target: Any = None,
    ) -> str:
        if execution_target is not None:
            protocol = str(getattr(execution_target, "protocol", "") or "").strip()
            if protocol:
                return protocol
        runtime = getattr(self, "llm", None)
        protocol_getter = getattr(runtime, "chat_provider_protocol", None)
        if not callable(protocol_getter):
            return ""
        try:
            return str(protocol_getter(chat_model_override=chat_model_override) or "").strip()
        except Exception as exc:
            logger.debug("memcore provider protocol resolution failed: %s", exc)
            return ""



class MemoryVisibleSourcesHostMixin:
    @staticmethod
    def _collect_visible_context_source_ids(
        *,
        recent_raw: list[dict[str, Any]],
        recent_episodic_summaries: list[dict[str, Any]],
        recent_semantic_summaries: list[dict[str, Any]],
        extra_source_ids: list[str] | None = None,
    ) -> list[str]:
        from .projection.sources import collect_visible_context_source_ids as _fn

        return _fn(
            recent_raw=recent_raw,
            recent_episodic_summaries=recent_episodic_summaries,
            recent_semantic_summaries=recent_semantic_summaries,
            extra_source_ids=extra_source_ids,
        )



class MemoryHostMixin(
    InputRecordHostMixin, PassiveMemoryRecordsMixin, MemorySummaryHostMixin,
    MemoryHostAccessMixin, MemoryVisibleSourcesHostMixin, MemoryHostAssemblyMixin,
    MemoryTurnGuardMixin, MemoryTurnHostMixin, StandaloneMemoryHostMixin,
    MemoryAnnotationHostMixin, MaterialTraceHostMixin, MemoryCompactionHostMixin,
    MemoryRequestObserverHostMixin,
):
    """Compose actual memory host methods on the existing engine instance."""
