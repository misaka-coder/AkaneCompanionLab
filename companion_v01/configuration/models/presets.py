"""Saved main/vision/subagent combinations, separate from the active service."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from .contracts import ModelServiceSettings
from .editing import MODEL_EDIT_FIELDS, _preserve_unedited_fields
from .parsing import settings_from_mapping
from .views import public_model_service_snapshot


MAIN_MODEL_FIELDS = {
    "providerId": "provider_id",
    "protocol": "protocol",
    "baseUrl": "base_url",
    "chatModel": "chat_model",
    "chatThinkingMode": "chat_thinking_mode",
    "chatReasoningEffort": "chat_reasoning_effort",
    "chatMaxOutputTokens": "chat_max_output_tokens",
    "timeoutSeconds": "timeout_seconds",
}


def main_model_payload(settings: ModelServiceSettings) -> dict[str, Any]:
    return {public: getattr(settings, internal) for public, internal in MAIN_MODEL_FIELDS.items()}


def bundle_model_payload(settings: ModelServiceSettings, *, include_secrets: bool = False) -> dict[str, Any]:
    snapshot = public_model_service_snapshot(settings, source="")
    payload = {field: snapshot[field] for field in MODEL_EDIT_FIELDS}
    payload["subagent"] = {key: value for key, value in snapshot["subagent"].items()
                           if key not in {"hasApiKey", "configured"}}
    if include_secrets:
        payload.update(apiKey=settings.api_key, visionApiKey=settings.vision_api_key)
        payload["subagent"]["apiKey"] = settings.subagent.api_key if settings.subagent.mode == "independent" else ""
    return payload


@dataclass(frozen=True)
class SavedModelPreset:
    id: str
    name: str
    settings: ModelServiceSettings
    scope: str = "bundle"

    def public_snapshot(self) -> dict[str, Any]:
        payload = bundle_model_payload(self.settings) if self.scope == "bundle" else main_model_payload(self.settings)
        if self.scope == "bundle":
            payload["hasVisionApiKey"] = bool(self.settings.vision_api_key)
            payload["subagent"]["hasApiKey"] = self.settings.subagent.mode == "independent" and bool(self.settings.subagent.api_key)
        return {"id": self.id, "name": self.name, "scope": self.scope, **payload,
                "hasApiKey": bool(self.settings.api_key)}

    def matches(self, active: ModelServiceSettings) -> bool:
        if self.scope == "main":
            return main_model_payload(self.settings) == main_model_payload(active) and self.settings.api_key == active.api_key
        return bundle_model_payload(self.settings, include_secrets=True) == bundle_model_payload(active, include_secrets=True)


class ModelServicePresetStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def load(self) -> list[SavedModelPreset]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schemaVersion") not in {1, 2} or not isinstance(data.get("presets"), list):
                raise ValueError("invalid preset catalog")
            presets = []
            for item in data["presets"]:
                if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("name"), str):
                    raise ValueError("invalid preset entry")
                if not item["id"] or not item["name"].strip() or any(p.id == item["id"] for p in presets):
                    raise ValueError("invalid preset identity")
                scope = "main" if data["schemaVersion"] == 1 else item.get("scope")
                if scope not in {"main", "bundle"}:
                    raise ValueError("invalid preset scope")
                # Keep old malformed credentials editable. Applying, saving an
                # edit or probing a target still performs the format check.
                settings = settings_from_mapping(item, validate_api_key_format=False)
                presets.append(SavedModelPreset(item["id"], item["name"], settings, scope))
            return presets
        except (ValueError, TypeError) as exc:
            # Never put JSON source (which contains keys) into a public diagnostic.
            raise ValueError("model_service_presets_invalid") from exc

    def get(self, preset_id: str) -> SavedModelPreset:
        return self._find(self.load(), preset_id)

    def save(self, *, preset_id: str, name: str, settings: ModelServiceSettings) -> SavedModelPreset:
        name = name.strip()
        if not name:
            raise ValueError("model_service_preset_name_missing")
        with self._lock:
            presets = self.load()
            if preset_id:
                self._find(presets, preset_id)
            preset = SavedModelPreset(preset_id or uuid4().hex, name, settings)
            if preset_id:
                presets = [preset if p.id == preset.id else p for p in presets]
            else:
                presets.append(preset)
            self._write(presets)
            return preset

    def delete(self, preset_id: str) -> None:
        with self._lock:
            presets = self.load()
            self._find(presets, preset_id)
            self._write([p for p in presets if p.id != preset_id])

    @staticmethod
    def _find(presets: list[SavedModelPreset], preset_id: str) -> SavedModelPreset:
        for preset in presets:
            if preset.id == preset_id:
                return preset
        raise ValueError("model_service_preset_not_found")

    def _write(self, presets: list[SavedModelPreset]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schemaVersion": 2, "presets": [
            {"id": p.id, "name": p.name, "scope": p.scope,
             **(bundle_model_payload(p.settings, include_secrets=True) if p.scope == "bundle"
                else {**main_model_payload(p.settings), "apiKey": p.settings.api_key})}
            for p in presets
        ]}
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=f".{self.path.name}.", suffix=".tmp", delete=False) as stream:
                temp_path = Path(stream.name)
                stream.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            os.replace(temp_path, self.path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)


def prepare_preset_edit(payload: dict[str, Any], existing: ModelServiceSettings,
                        store: ModelServicePresetStore) -> ModelServiceSettings:
    """Select one edit source for fields and credentials; blank new forms borrow nothing."""
    preset_id = str(payload.get("presetId") or "").strip()
    selected = existing
    if preset_id:
        preset = store.get(preset_id)
        selected = preset.settings if preset.scope == "bundle" else replace(
            existing, **{internal: getattr(preset.settings, internal) for internal in MAIN_MODEL_FIELDS.values()},
            api_key=preset.settings.api_key,
        )
    elif payload.get("presetSource") == "new":
        selected = ModelServiceSettings(provider_id="openai_compatible", protocol="openai",
                                        base_url="", api_key="", chat_model="")
    _preserve_unedited_fields(payload, selected)
    return selected


def public_preset_catalog(store: ModelServicePresetStore, active: ModelServiceSettings) -> dict[str, Any]:
    try:
        presets = store.load()
    except (ValueError, OSError):
        return {"presets": [], "activePresetId": "", "presetsLoadStatus": "invalid_config"}
    # Control center and QQ share this projection, so both list and index by the
    # same name order. The catalog file keeps its save order because writes use
    # store.load() directly; identical names stay in that save order. Match the
    # active preset before sorting so its marker does not move between duplicates.
    active_id = next((p.id for p in presets if p.matches(active)), "")
    ordered = sorted(presets, key=lambda preset: preset.name.casefold())
    return {"presets": [p.public_snapshot() for p in ordered], "activePresetId": active_id,
            "presetsLoadStatus": "ok"}
