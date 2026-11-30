from __future__ import annotations

import tracemalloc
from typing import Any

from fastapi import APIRouter
from fastapi.responses import Response


def build_system_router(
    *,
    engine: Any,
    runtime_metrics: Any,
    public_guard: Any,
) -> APIRouter:
    router = APIRouter()

    @router.get("/metrics")
    async def metrics() -> Response:
        current_bytes, peak_bytes = tracemalloc.get_traced_memory()
        llm_metrics = engine.llm.snapshot_metrics()
        counters = runtime_metrics.snapshot()
        guard_metrics = public_guard.snapshot()

        lines = [
            "# TYPE akane_runtime gauge",
            f"akane_tracemalloc_current_bytes {int(current_bytes)}",
            f"akane_tracemalloc_peak_bytes {int(peak_bytes)}",
            f"akane_public_guard_enabled {1 if guard_metrics.get('enabled') else 0}",
            f"akane_public_guard_max_concurrent_thinks {int(guard_metrics.get('max_concurrent_thinks') or 0)}",
            f"akane_public_guard_daily_think_limit {int(guard_metrics.get('daily_think_limit') or 0)}",
            f"akane_public_guard_active_thinks {int(guard_metrics.get('active_thinks') or 0)}",
            f"akane_public_guard_used_today {int(guard_metrics.get('used_today') or 0)}",
        ]
        for key, value in sorted(counters.items()):
            lines.append(f"akane_{key} {value}")
        for key, value in sorted(llm_metrics.items()):
            lines.append(f"akane_llm_{key} {int(value)}")
        embedding_snapshot = getattr(engine, "snapshot_embedding_runtime", None)
        if callable(embedding_snapshot):
            embedding = embedding_snapshot()
            lines.append(f"akane_embedding_model_ready {int(embedding.get('status') in {'ready', 'busy'})}")
            lines.append(f"akane_embedding_precision_bits {dict(float32=32, float16=16, bfloat16=16).get(embedding.get('precision'), 0)}")
            for key in (
                "model_weight_bytes", "batch_size", "effective_batch_size", "active_calls", "calls",
                "failed_calls", "oom_retries", "cached_entries", "cache_max_entries", "cache_cleanup_count",
                "cuda_metrics_available", "cuda_allocated_bytes", "cuda_reserved_bytes",
                "cuda_peak_allocated_bytes", "cuda_peak_reserved_bytes",
            ):
                value = embedding.get(key)
                if isinstance(value, (bool, int)):
                    lines.append(f"akane_embedding_{key} {int(value)}")
        return Response(content="\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")

    return router
