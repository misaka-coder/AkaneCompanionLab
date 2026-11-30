"""Construct the existing provider from the host's retrieval configuration."""
from __future__ import annotations

import logging

import config

from .base import BaseEmbeddingProvider
from .cache import CachedEmbeddingProvider
from .providers.hashed import HashedEmbeddingProvider
from .providers.huggingface import HuggingFaceEmbeddingProvider
from .providers.jina import (
    DEFAULT_JINA_EMBEDDING_BASE_URL,
    DEFAULT_JINA_EMBEDDING_MODEL,
    JinaEmbeddingProvider,
)
from .providers.remote import RemoteEmbeddingProvider
from ..memcore_integration.contracts import normalize_retrieval_mode

logger = logging.getLogger("akane.engine")


class EmbeddingFactoryMixin:
    """Provider selection, startup verification and existing degraded fallback."""

    def _build_embedding_provider(self) -> BaseEmbeddingProvider | None:
        self.memory_retrieval_mode = normalize_retrieval_mode(
            getattr(config, "MEMCORE_RETRIEVAL_MODE", "navigation"),
            backend=getattr(config, "MEMORY_BACKEND", "memcore"),
        )
        if self.memory_retrieval_mode == "navigation":
            self._embedding_startup_status = {
                "ok": False,
                "status": "disabled",
                "reason": "retrieval_disabled",
                "retrieval_mode": "navigation",
                "provider": "",
                "model": "",
                "dimension": 0,
            }
            return None
        provider_mode = str(getattr(config, "EMBEDDING_PROVIDER", "auto") or "auto").strip().lower() or "auto"
        self._embedding_startup_status = {
            "ok": True,
            "status": "not_checked",
            "provider": provider_mode,
            "model": "",
            "dimension": 0,
            "reason": "",
        }
        base_provider: BaseEmbeddingProvider = HashedEmbeddingProvider()
        if provider_mode in {"remote", "openai-compatible", "openai_compatible"}:
            base_provider = RemoteEmbeddingProvider(
                api_key=str(getattr(config, "EMBEDDING_API_KEY", "") or ""),
                base_url=str(getattr(config, "EMBEDDING_BASE_URL", "") or ""),
                model_name=str(getattr(config, "EMBEDDING_MODEL_NAME", "") or ""),
                dimension=int(getattr(config, "EMBEDDING_DIMENSION", 1024) or 1024),
                timeout=float(getattr(config, "EMBEDDING_TIMEOUT_SECONDS", 30.0) or 30.0),
            )
            self._embedding_startup_status = base_provider.verify_retrieval_space()
            if not self._embedding_startup_status.get("ok"):
                logger.warning(
                    "Remote embedding startup verification failed: %s",
                    self._embedding_startup_status.get("reason") or "unknown",
                )
        elif provider_mode in {"jina", "jina-ai"}:
            configured_model = str(getattr(config, "EMBEDDING_MODEL_NAME", "") or "").strip()
            model_name = (
                DEFAULT_JINA_EMBEDDING_MODEL
                if not configured_model or configured_model == "BAAI/bge-m3"
                else configured_model
            )
            base_provider = JinaEmbeddingProvider(
                api_key=str(getattr(config, "EMBEDDING_API_KEY", "") or ""),
                base_url=(
                    str(getattr(config, "EMBEDDING_BASE_URL", "") or "").strip() or DEFAULT_JINA_EMBEDDING_BASE_URL
                ),
                model_name=model_name,
                dimension=int(getattr(config, "EMBEDDING_DIMENSION", 1024) or 1024),
                timeout=float(getattr(config, "EMBEDDING_TIMEOUT_SECONDS", 30.0) or 30.0),
            )
            self._embedding_startup_status = base_provider.verify_retrieval_space()
            if not self._embedding_startup_status.get("ok"):
                logger.warning(
                    "Jina embedding startup verification failed: %s",
                    self._embedding_startup_status.get("reason") or "unknown",
                )
        elif provider_mode in {"auto", "huggingface", "hf", "sentence-transformer", "sentence-transformers"}:
            try:
                base_provider = HuggingFaceEmbeddingProvider(
                    model_name=str(getattr(config, "EMBEDDING_MODEL_NAME", "") or "BAAI/bge-m3"),
                    device=str(getattr(config, "EMBEDDING_DEVICE", "") or "").strip() or None,
                    local_files_only=bool(getattr(config, "EMBEDDING_LOCAL_FILES_ONLY", True)),
                    cache_folder=str(getattr(config, "EMBEDDING_CACHE_FOLDER", "") or "").strip() or None,
                    precision=str(getattr(config, "EMBEDDING_PRECISION", "float32") or "float32"),
                    batch_size=int(getattr(config, "EMBEDDING_BATCH_SIZE", 8)),
                    idle_seconds=float(getattr(config, "EMBEDDING_IDLE_CACHE_SECONDS", 30.0)),
                )
            except Exception as exc:
                base_provider = HashedEmbeddingProvider()
                self._embedding_startup_status.update(
                    reason="local_embedding_load_failed",
                    error_type=type(exc).__name__,
                )
        if self._embedding_startup_status.get("status") == "not_checked":
            self._embedding_startup_status.update(
                {
                    "provider": base_provider.name,
                    "model": str(getattr(base_provider, "model_name", "") or ""),
                    "dimension": base_provider.dimension,
                    "status": "degraded" if base_provider.name == "hashed" else "ready",
                    "ok": base_provider.name != "hashed",
                    "reason": self._embedding_startup_status.get("reason")
                    or ("hashed_embedding_selected_or_fallback" if base_provider.name == "hashed" else ""),
                }
            )
        if int(getattr(config, "EMBEDDING_CACHE_SIZE", 0) or 0) > 0:
            return CachedEmbeddingProvider(
                base_provider,
                max_entries=int(getattr(config, "EMBEDDING_CACHE_SIZE", 0) or 0),
            )
        return base_provider
