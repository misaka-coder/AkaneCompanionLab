"""Apply model configuration through the same owner for HTTP and QQ controls."""
from __future__ import annotations

from typing import Any, Callable

from .candidates import resolve_subagent_candidate_settings, resolve_vision_candidate_settings
from .contracts import ModelServiceSettings
from .editing import reusable_main_secret, reusable_vision_secret
from .parsing import settings_from_mapping
from .presets import ModelServicePresetStore, prepare_preset_edit, public_preset_catalog
from .storage import ModelServiceConfigStore, _load_effective_settings, _load_existing_settings
from .views import public_model_service_snapshot


class ModelServiceConfiguration:
    def __init__(self, *, store: ModelServiceConfigStore, config_module: Any,
                 reload_model_services: Callable[[ModelServiceSettings], dict[str, Any]]) -> None:
        self.store = store
        self.config = config_module
        self.reload = reload_model_services
        self.presets = ModelServicePresetStore(store.path.with_name(f"{store.path.stem}_presets.json"))

    def snapshot(self) -> dict[str, Any]:
        settings, source, status = _load_effective_settings(self.store, self.config)
        return {**public_model_service_snapshot(settings, source=source, load_status=status),
                **public_preset_catalog(self.presets, settings)}

    def prepare(self, payload: dict[str, Any]) -> ModelServiceSettings:
        existing = _load_existing_settings(self.store, self.config)
        selected = prepare_preset_edit(payload, existing, self.presets)
        for public, internal in (
            ("useForImageGeneration", "use_for_image_generation"),
            ("imageGenerationBaseUrl", "image_generation_base_url"),
            ("imageGenerationModel", "image_generation_model"),
        ):
            if public not in payload and internal not in payload:
                payload[public] = getattr(existing, internal)
        settings = settings_from_mapping(
            payload, existing_api_key=reusable_main_secret(payload, selected),
            existing_image_generation_api_key=existing.image_generation_api_key,
            existing_vision_api_key=reusable_vision_secret(payload, selected),
            existing_subagent=selected.subagent,
        )
        if settings.use_for_vision and settings.standalone_vision is True:
            resolve_vision_candidate_settings(settings)
        if payload.get("presetId"):
            resolve_subagent_candidate_settings(settings)
        return settings

    def apply(self, settings: ModelServiceSettings) -> dict[str, Any]:
        self.store.save(settings)
        return self.reload(settings)
