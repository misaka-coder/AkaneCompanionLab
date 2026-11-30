"""Read and atomically save the original model-service profile."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from .contracts import ModelServiceSettings
from .mapping import apply_model_service_settings, effective_settings_from_config
from .parsing import settings_from_mapping


MODEL_SERVICE_SCHEMA_VERSION = 1


class ModelServiceConfigStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> ModelServiceSettings | None:
        if not self.path.exists():
            return None
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("model_service_config_invalid")
        return settings_from_mapping(data)

    def save(self, settings: ModelServiceSettings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        subagent_dict = asdict(settings.subagent)
        if settings.subagent.mode != "independent":
            subagent_dict["api_key"] = ""
        payload = {
            "schemaVersion": MODEL_SERVICE_SCHEMA_VERSION,
            **asdict(settings),
            "subagent": subagent_dict,
        }
        temp_path = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_path, self.path)


def _load_effective_settings(
    store: ModelServiceConfigStore,
    config_module: Any,
) -> tuple[Any, str, str]:
    try:
        saved = store.load()
    except Exception:
        return (
            effective_settings_from_config(config_module),
            "environment",
            "invalid_config",
        )
    if saved is not None:
        return saved, "local_file", "ok"
    return effective_settings_from_config(config_module), "environment", "ok"


def _load_existing_settings(
    store: ModelServiceConfigStore,
    config_module: Any,
) -> ModelServiceSettings:
    try:
        saved = store.load()
    except Exception:
        saved = None
    return saved or effective_settings_from_config(config_module)


def load_and_apply_saved_model_service(
    *,
    store: ModelServiceConfigStore,
    config_module: Any,
    on_error: Callable[[Exception], None] | None = None,
) -> ModelServiceSettings | None:
    try:
        settings = store.load()
    except Exception as exc:
        if on_error is not None:
            on_error(exc)
        return None
    if settings is not None:
        apply_model_service_settings(config_module, settings)
    return settings
