"""Owner-only settings UI routes for Execution Rhythm rules and live trigger log."""
from __future__ import annotations

import asyncio
import math
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from companion_v01.configuration.memcore_profiles import baseline_memcore_profiles

from companion_v01.agent.execution_rhythm import ExecutionRhythmRevisionConflict


def build_execution_rhythm_router(*, runtime):
    router = APIRouter()
    engine = runtime.engine

    def response(data, status: int = 200):
        return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})

    def authorize(request: Request):
        auth = runtime.admin_write_auth.authorize(request)
        return None if auth.ok else response({"ok": False, "reason": auth.reason}, auth.status_code)

    def runtime_info() -> dict[str, object]:
        cfg_mod = getattr(runtime, "config_module", None)
        profiles = (
            getattr(runtime, "memcore_context_profiles", None)
            or getattr(engine, "memcore_context_profiles", None)
            or baseline_memcore_profiles(cfg_mod)
        )
        work_profile = profiles.work
        char_profile = profiles.effective_character()
        return {
            "botId": getattr(runtime, "bot_id", ""),
            "processId": os.getpid(),
            "toolRoundHardLimit": int(getattr(cfg_mod, "TOOL_ROUND_HARD_LIMIT", 0) or 0),
            "toolCardInputTokenTrigger": work_profile.tool_card_input_token_trigger,
            "historyInputTokenTrigger": math.ceil(
                work_profile.tool_card_input_token_trigger * work_profile.history_compaction_ratio
            ),
            "characterToolCardInputTokenTrigger": char_profile.tool_card_input_token_trigger,
            "characterHistoryInputTokenTrigger": math.ceil(
                char_profile.tool_card_input_token_trigger * char_profile.history_compaction_ratio
            ),
            "characterInheritWork": bool(profiles.character_inherit_work),
        }

    def get_service():
        return getattr(engine, "execution_rhythm_service", None)

    @router.get("/control-center/execution-rhythm")
    async def read(request: Request):
        denied = authorize(request)
        if denied is not None:
            return denied
        service = get_service()
        if service is None:
            return response({"ok": False, "status": "unavailable", "reason": "execution_rhythm_unavailable"}, 503)
        try:
            snap = await asyncio.to_thread(service.snapshot, runtime_info=runtime_info())
        except Exception:
            return response({"ok": False, "status": "unavailable", "reason": "execution_rhythm_read_failed"}, 503)
        return response(snap)

    @router.post("/control-center/execution-rhythm")
    async def update(request: Request):
        denied = authorize(request)
        if denied is not None:
            return denied
        service = get_service()
        if service is None:
            return response({"ok": False, "status": "unavailable", "reason": "execution_rhythm_unavailable"}, 503)
        try:
            payload = await request.json()
        except Exception:
            payload = None
        if not isinstance(payload, dict):
            return response({"ok": False, "reason": "invalid_execution_rhythm_payload"}, 400)

        action = str(payload.get("action") or "save").strip().lower()
        expected_revision = payload.get("revision")
        if expected_revision is not None:
            expected_revision = str(expected_revision).strip()

        if action == "clear_events":
            service.clear_events()
            snap = await asyncio.to_thread(service.snapshot, runtime_info=runtime_info())
            return response({**snap, "status": "applied"})

        if action == "restore_defaults":
            rule_id = payload.get("ruleId")
            rule_id = str(rule_id).strip() if rule_id is not None and str(rule_id).strip() else None
            try:
                await asyncio.to_thread(
                    service.restore_defaults,
                    rule_id=rule_id,
                    expected_revision=expected_revision,
                )
            except ExecutionRhythmRevisionConflict as exc:
                snap = await asyncio.to_thread(service.snapshot, runtime_info=runtime_info())
                return response({**snap, "ok": False, "status": "conflict", "reason": exc.reason}, 409)
            except ValueError as exc:
                return response({"ok": False, "reason": str(exc) or "execution_rhythm_rule_not_found"}, 404)
            except Exception:
                return response({"ok": False, "reason": "execution_rhythm_save_failed"}, 500)
            snap = await asyncio.to_thread(service.snapshot, runtime_info=runtime_info())
            return response({**snap, "status": "applied"})

        if action == "save":
            config_payload = payload.get("config")
            if not isinstance(config_payload, dict):
                if "enabled" in payload or "rules" in payload:
                    config_payload = payload
                else:
                    return response({"ok": False, "reason": "invalid_execution_rhythm_config"}, 400)
            try:
                await asyncio.to_thread(
                    service.save_config,
                    config_payload,
                    expected_revision=expected_revision,
                )
            except ExecutionRhythmRevisionConflict as exc:
                snap = await asyncio.to_thread(service.snapshot, runtime_info=runtime_info())
                return response({**snap, "ok": False, "status": "conflict", "reason": exc.reason}, 409)
            except Exception:
                return response({"ok": False, "reason": "execution_rhythm_save_failed"}, 500)
            snap = await asyncio.to_thread(service.snapshot, runtime_info=runtime_info())
            return response({**snap, "status": "applied"})

        return response({"ok": False, "reason": "unsupported_execution_rhythm_action"}, 400)

    return router


__all__ = ["build_execution_rhythm_router"]
