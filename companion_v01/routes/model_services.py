from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..configuration.models.candidates import (
    apply_probe_runtime_defaults,
    prepare_model_probe_settings,
    resolve_subagent_candidate_settings,
    resolve_vision_candidate_settings,
)
from ..configuration.models.contracts import ModelServiceSettings
from ..configuration.models.editing import reusable_main_secret, reusable_vision_secret
from ..configuration.models.parsing import settings_from_mapping
from ..configuration.models.presets import (
    ModelServicePresetStore,
    prepare_preset_edit,
    public_preset_catalog,
)
from ..configuration.models.service import ModelServiceConfiguration
from ..configuration.models.probes import (
    probe_model_ids,
    test_model_service,
    test_vision_model_service,
)
from ..configuration.models.storage import (
    ModelServiceConfigStore,
    _load_existing_settings,
)
from ..configuration.models.views import (
    public_model_service_snapshot,
    redact_provider_error,
)
from companion_v01.host.security.deployment import AdminWriteAuth


def build_model_services_router(
    *,
    store: ModelServiceConfigStore,
    config_module: Any,
    engine: Any,
    reload_model_services: Callable[[ModelServiceSettings], dict[str, Any]] | None = None,
    runtime_metrics: Any = None,
    log_event: Callable[..., Any] | None = None,
    model_probe: Callable[..., list[str]] = probe_model_ids,
    connection_tester: Callable[..., str] = test_model_service,
    vision_tester: Callable[..., str] = test_vision_model_service,
    admin_auth: AdminWriteAuth | None = None,
) -> APIRouter:
    router = APIRouter()
    write_auth = admin_auth or AdminWriteAuth.local_compatibility()
    service = ModelServiceConfiguration(store=store, config_module=config_module,
        reload_model_services=reload_model_services or (lambda settings: engine.reload_model_services()))
    presets = service.presets

    def snapshot(settings: ModelServiceSettings, *, source: str, load_status: str = "ok") -> dict[str, Any]:
        return {
            **public_model_service_snapshot(settings, source=source, load_status=load_status),
            **public_preset_catalog(presets, settings),
        }

    @router.get("/control-center/model-service")
    async def read_model_service() -> JSONResponse:
        started_at = time.perf_counter()
        result = service.snapshot()
        _observe(runtime_metrics, "model_service.read", started_at, True)
        return _json(result)

    @router.post("/control-center/model-service")
    async def save_model_service(request: Request) -> JSONResponse:
        started_at = time.perf_counter()
        authorization = write_auth.authorize(request)
        if not authorization.ok:
            _observe(runtime_metrics, "model_service.save", started_at, False)
            return _json(
                {"ok": False, "status": "forbidden", "reason": authorization.reason},
                authorization.status_code,
            )
        payload = await _request_mapping(request)
        existing_settings = _load_existing_settings(store, config_module)
        settings = None
        try:
            settings = service.prepare(payload)
            reload_result = service.apply(settings)
        except Exception as exc:
            _observe(runtime_metrics, "model_service.save", started_at, False)
            _log(log_event, "model_service_save", status="failed", reason=exc.__class__.__name__)
            return _json(
                {
                    "ok": False,
                    "status": "invalid_config",
                    "reason": redact_provider_error(exc, api_key=_edit_secrets(payload, settings or existing_settings)),
                }
            )

        _observe(runtime_metrics, "model_service.save", started_at, True)
        _log(
            log_event,
            "model_service_save",
            status="saved",
            provider_id=settings.provider_id,
            protocol=settings.protocol,
            chat_model=settings.chat_model,
        )
        return _json(
            {
                **snapshot(settings, source="local_file"),
                "refresh": True,
                "runtime": reload_result,
            }
        )

    @router.post("/control-center/model-service/presets-save")
    async def save_preset(request: Request) -> JSONResponse:
        authorization = write_auth.authorize(request)
        if not authorization.ok:
            return _json({"ok": False, "status": "forbidden", "reason": authorization.reason}, authorization.status_code)
        payload = await _request_mapping(request)
        active = _load_existing_settings(store, config_module)
        selected = active
        try:
            selected = prepare_preset_edit(payload, active, presets)
            settings = settings_from_mapping(payload,
                existing_api_key=reusable_main_secret(payload, selected),
                existing_vision_api_key=reusable_vision_secret(payload, selected),
                existing_subagent=selected.subagent)
            if settings.use_for_vision and settings.uses_standalone_vision:
                resolve_vision_candidate_settings(settings)
            resolve_subagent_candidate_settings(settings)
            preset = presets.save(preset_id=str(payload.get("presetId") or "").strip(),
                                  name=str(payload.get("presetName") or ""), settings=settings)
        except OSError:
            return _json({"ok": False, "status": "failed", "reason": "model_service_presets_write_failed"})
        except ValueError as exc:
            return _json({"ok": False, "status": "invalid_config",
                          "reason": redact_provider_error(exc, api_key=_edit_secrets(payload, selected))})
        return _json({"ok": True, "status": "saved", "presetId": preset.id,
                      "message": "预设已保存；应用配置后才切换当前模型。", **public_preset_catalog(presets, active)})

    @router.post("/control-center/model-service/presets-delete")
    async def delete_preset(request: Request) -> JSONResponse:
        authorization = write_auth.authorize(request)
        if not authorization.ok:
            return _json({"ok": False, "status": "forbidden", "reason": authorization.reason}, authorization.status_code)
        payload = await _request_mapping(request)
        try:
            presets.delete(str(payload.get("presetId") or "").strip())
        except OSError:
            return _json({"ok": False, "status": "failed", "reason": "model_service_presets_write_failed"})
        except ValueError as exc:
            return _json({"ok": False, "status": "invalid_config", "reason": str(exc)})
        return _json({"ok": True, "status": "deleted", "message": "预设已删除；当前运行配置保持。",
                      **public_preset_catalog(presets, _load_existing_settings(store, config_module))})

    @router.post("/control-center/model-service/models")
    async def list_models(request: Request) -> JSONResponse:
        return await _run_candidate_action(
            request=request,
            action_name="model_service.models",
            store=store,
            presets=presets,
            config_module=config_module,
            runtime_metrics=runtime_metrics,
            log_event=log_event,
            runner=model_probe,
            require_model=False,
            result_builder=lambda result: {
                "ok": True,
                "status": "available",
                "models": list(result or []),
                "count": len(list(result or [])),
            },
            admin_auth=write_auth,
        )

    @router.post("/control-center/model-service/test")
    async def test_connection(request: Request) -> JSONResponse:
        return await _run_candidate_action(
            request=request,
            action_name="model_service.test",
            store=store,
            presets=presets,
            config_module=config_module,
            runtime_metrics=runtime_metrics,
            log_event=log_event,
            runner=connection_tester,
            vision_runner=vision_tester,
            require_model=True,
            result_builder=lambda result: {
                "ok": True,
                "status": "connected",
                "message": str(result or "OK")[:120],
            },
            admin_auth=write_auth,
        )

    return router


async def _run_candidate_action(
    *,
    request: Request,
    action_name: str,
    store: ModelServiceConfigStore,
    presets: ModelServicePresetStore,
    config_module: Any,
    runtime_metrics: Any,
    log_event: Callable[..., Any] | None,
    runner: Callable[..., Any],
    require_model: bool,
    result_builder: Callable[[Any], dict[str, Any]],
    admin_auth: AdminWriteAuth,
    vision_runner: Callable[..., Any] | None = None,
) -> JSONResponse:
    started_at = time.perf_counter()
    authorization = admin_auth.authorize(request)
    if not authorization.ok:
        _observe(runtime_metrics, action_name, started_at, False)
        return _json(
            {"ok": False, "status": "forbidden", "reason": authorization.reason},
            authorization.status_code,
        )
    payload = await _request_mapping(request)
    existing_settings = _load_existing_settings(store, config_module)
    selected = existing_settings
    existing = ""
    target = str(payload.get("target") or "").strip().lower()

    target_api_key = existing
    try:
        selected = prepare_preset_edit(payload, existing_settings, presets)
        existing = reusable_main_secret(payload, selected)
        target_api_key = existing
        settings, target_settings = prepare_model_probe_settings(
            payload=payload,
            target=target,
            existing_settings=selected,
            existing=existing,
            require_model=require_model,
        )
        target_api_key = target_settings.api_key
        target_settings = apply_probe_runtime_defaults(
            settings=settings,
            target_settings=target_settings,
            target=target,
            config_module=config_module,
        )
        result = await asyncio.to_thread(vision_runner if target == "vision" and vision_runner else runner, target_settings)
    except Exception as exc:
        _observe(runtime_metrics, action_name, started_at, False)
        _log(log_event, action_name.replace(".", "_"), status="failed", reason=exc.__class__.__name__)
        return _json(
            {
                "ok": False,
                "status": "request_failed",
                "reason": redact_provider_error(exc, api_key=[target_api_key, existing, *_edit_secrets(payload, selected)]),
            }
        )

    _observe(runtime_metrics, action_name, started_at, True)
    _log(
        log_event,
        action_name.replace(".", "_"),
        status="ok",
        provider_id=target_settings.provider_id,
        protocol=target_settings.protocol,
        target=target or "chat",
    )
    return _json(result_builder(result))


def _edit_secrets(payload: dict[str, Any], existing: ModelServiceSettings) -> list[str]:
    subagent = payload.get("subagent")
    return [existing.api_key, existing.vision_api_key, existing.image_generation_api_key,
            existing.subagent.api_key, payload.get("apiKey", ""), payload.get("api_key", ""),
            payload.get("visionApiKey", ""), payload.get("vision_api_key", ""),
            payload.get("imageGenerationApiKey", ""), payload.get("image_generation_api_key", ""),
            subagent.get("apiKey", "") if isinstance(subagent, dict) else "",
            subagent.get("api_key", "") if isinstance(subagent, dict) else ""]


async def _request_mapping(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _observe(runtime_metrics: Any, name: str, started_at: float, ok: bool) -> None:
    if runtime_metrics is None or not hasattr(runtime_metrics, "observe_request"):
        return
    try:
        runtime_metrics.observe_request(
            name,
            duration_ms=(time.perf_counter() - started_at) * 1000,
            ok=ok,
        )
    except Exception:
        pass


def _log(log_event: Callable[..., Any] | None, event: str, **fields: Any) -> None:
    if log_event is None:
        return
    try:
        log_event(event, **fields)
    except Exception:
        pass


def _json(payload: dict[str, Any], status_code: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status_code, headers={"Cache-Control": "no-store"})
