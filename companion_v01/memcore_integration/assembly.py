"""Construct the memory runtime from the existing engine dependencies."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import config

if TYPE_CHECKING:
    from .runtime import MemcoreManager


logger = logging.getLogger("akane.memcore")

class MemcoreConstructionMixin:
    @classmethod
    def from_engine(cls, engine: Any) -> "MemcoreManager":
        storage_path = Path(
            getattr(engine, "memcore_storage_path", Path(engine.base_dir) / "memcore_v01.db")
        )
        return cls(
            backend=getattr(config, "MEMORY_BACKEND", "memcore"),
            storage_path=storage_path,
            visible_scope=getattr(config, "MEMCORE_VISIBLE_SCOPE", "user"),
            enable_flavor=bool(getattr(config, "MEMCORE_ENABLE_FLAVOR", True)),
            shadow_compare=bool(getattr(config, "MEMCORE_SHADOW_COMPARE", False)),
            llm=engine.llm,
            embedding_provider=engine.embedding_provider,
            retrieval_mode=getattr(engine, "memory_retrieval_mode", getattr(config, "MEMCORE_RETRIEVAL_MODE", "navigation")),
            persona_text_provider=_build_persona_text_provider(engine),
            context_profiles=getattr(engine, "memcore_context_profiles", None),
        )



def _render_prompt_context_snapshot(entry: Any, timezone: str) -> str:
    """Render trusted host context as instructions, without timeline metadata."""

    del timezone
    return str(getattr(entry, "semantic_text", "") or "").strip()

def _build_persona_text_provider(engine: Any) -> Any:
    """Build a persona_text provider that resolves character identity for memcore compaction prompts.

    Returns a callable (profile_user_id, character_pack_id) -> str that extracts the
    character's system_context persona text. Output/tool contracts are not persona
    material and are never copied into compaction prompts as a fallback.
    """
    default_text = ""

    def _resolve(profile_user_id: str, character_pack_id: str) -> str:
        if not profile_user_id:
            return default_text
        try:
            build_context = getattr(engine, "_build_memory_compaction_persona_context", None)
            if not callable(build_context):
                return default_text
            context = build_context(
                profile_user_id=profile_user_id,
                session_id=profile_user_id,
                character_pack_id=character_pack_id or "",
            )
            system_context = str(context.get("system_context") or "").strip() if isinstance(context, dict) else ""
            return system_context or default_text
        except Exception:
            return default_text

    return _resolve


write_logger = logging.getLogger("akane.engine")

class MemoryHostAssemblyMixin:
    def _build_memory_timeline_tool_service(self) -> Any:
        try:
            from .retrieval.navigation import MemcoreTimelineToolService

            return MemcoreTimelineToolService(
                memcore_manager=getattr(self, "memcore_manager", None),
            )
        except Exception as exc:
            write_logger.warning("memcore timeline tool adapter disabled: %s", exc)
            return None
