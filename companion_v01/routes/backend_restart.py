"""Graceful preparation only. The trusted desktop launcher owns process restart."""
import asyncio
import os
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse


RESTART_DRAIN_TIMEOUT_SECONDS = 45.0


def _runtime_drain_detail(registry) -> list[dict[str, object]]:
    """Name the writers that failed to drain, for the launcher's failure text."""

    detail: list[dict[str, object]] = []
    for runtime in registry.values():
        reader = getattr(getattr(runtime, "engine", None), "close_status", None)
        if not callable(reader):
            continue
        try:
            engine_status = reader() or {}
        except Exception:
            engine_status = {}
        status = str(engine_status.get("status") or "")
        if status in {"", "stopped"}:
            continue
        failures = [str(item)[:64] for item in list(engine_status.get("failures") or [])][:8]
        detail.append(
            {
                "botId": str(getattr(runtime, "bot_id", "") or "")[:64],
                "engine": status[:32],
                "failures": failures,
                "retryable": bool(engine_status.get("retryable")),
            }
        )
    return detail


def build_backend_restart_router(*, registry, admin_auth):
    router = APIRouter()
    state = {"status": "idle", "reason": "", "detail": []}

    @router.post("/control-center/backend-restart/prepare")
    async def prepare(request: Request):
        authorization = admin_auth.authorize(request)
        if not authorization.ok:
            return JSONResponse({"ok": False, "reason": authorization.reason}, status_code=authorization.status_code)
        def result(ok, status, reason="", detail=None):
            payload = {"ok": ok, "status": status, "reason": reason, "processId": os.getpid()}
            if detail:
                payload["detail"] = list(detail)
            return JSONResponse(payload, headers={"Cache-Control": "no-store"})
        if state["status"] in {"ready", "preparing"}:
            return result(state["status"] == "ready", state["status"], state["reason"], state.get("detail"))
        if state["status"] == "idle":
            paused = []
            for runtime in registry.values():
                coordinator = getattr(runtime.engine, "turn_coordinator", None)
                queue = getattr(runtime, "session_work_queue", None)
                if ((queue is not None and not queue.is_idle_for_restart())
                        or coordinator is None or not coordinator.pause_if_idle_for_restart()):
                    for previous in paused:
                        previous.resume_after_restart_check()
                    return result(False, "busy", "conversation_in_progress")
                paused.append(coordinator)
        state.update(status="preparing", reason="", detail=[])
        try:
            deadline = time.monotonic() + RESTART_DRAIN_TIMEOUT_SECONDS
            while True:
                stopped = await registry.stop_all(timeout_seconds=max(0.1, deadline - time.monotonic()))
                drained = stopped.get("status") == "stopped"
                detail = [] if drained else _runtime_drain_detail(registry)
                # A five-second component join is not the Host's full drain
                # deadline. Continue observing pending writers within that budget.
                if (drained or not detail or not all(item["retryable"] for item in detail)
                        or time.monotonic() >= deadline):
                    break
                await asyncio.sleep(min(0.1, deadline - time.monotonic()))
            if drained:
                status, reason = "ready", ""
            elif detail and all(item["retryable"] for item in detail):
                status, reason = "draining", "writer_shutdown_in_progress"
            else:
                status, reason = "failed", "backend_restart_drain_failed"
            state.update(status=status, reason=reason, detail=detail)
        except asyncio.CancelledError:
            # A cancelled HTTP request must not strand the public state at
            # preparing forever. The registry still owns any pending cleanup;
            # the next request resumes observation without reopening admission.
            state.update(status="draining", reason="restart_preparation_interrupted", detail=[])
            raise
        except Exception:
            state.update(status="failed", reason="backend_restart_drain_failed", detail=[])
        # Keep the existing wire contract used by both native UI and launcher.
        # Internally draining is resumable, unlike a currently executing POST.
        status = "preparing" if state["status"] == "draining" else state["status"]
        return result(state["status"] == "ready", status, state["reason"], state.get("detail"))

    return router
