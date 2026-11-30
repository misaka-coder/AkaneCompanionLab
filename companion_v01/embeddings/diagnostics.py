"""Resource diagnostics for the host's current embedding provider."""
from __future__ import annotations

from typing import Any


class EmbeddingDiagnosticsMixin:
    """Read the original provider state without running inference."""

    def snapshot_embedding_runtime(self) -> dict[str, Any]:
        provider = getattr(self, "embedding_provider", None)
        snapshot = getattr(provider, "snapshot_runtime", None)
        if callable(snapshot):
            return snapshot()
        if getattr(self, "memory_retrieval_mode", "hybrid") == "navigation":
            return {
                "status": "disabled",
                "reason": "retrieval_disabled",
                "retrieval_mode": "navigation",
                "model_weight_bytes": 0,
                "batch_size": 0,
                "effective_batch_size": 0,
                "active_calls": 0,
                "calls": 0,
                "cached_entries": 0,
                "cache_max_entries": 0,
                "cuda_metrics_available": False,
                "cuda_allocated_bytes": 0,
                "cuda_reserved_bytes": 0,
            }
        return {"status": "unavailable", "reason": "embedding_runtime_metrics_unavailable"}
