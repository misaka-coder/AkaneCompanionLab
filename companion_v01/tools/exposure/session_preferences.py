"""Memory-scope presentation overrides in the existing toolExposure authority.

[关系说明] ../docs/exposure.md#初始模式与会话覆盖
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

from companion_v01.capabilities.configuration.storage import tool_exposure_config
from ..protocol.names import LEGACY_TOOL_NAMES, canonical_tool_name
from .preferences import MODES, retire_profile_display_fields


def _session_key(memory_coordinates):
    if not isinstance(memory_coordinates, Mapping):
        raise ValueError("tool_exposure_session_unbound")
    values = [memory_coordinates.get(key) for key in ("profile_user_id", "session_id", "character_pack_id")]
    if any(not isinstance(value, str) for value in values) or not values[0].strip() or not values[1].strip():
        raise ValueError("tool_exposure_session_unbound")
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _overrides(section, key):
    from companion_v01.skills.contracts import SKILL_NAME_RE

    sessions = section.get("sessionSelections", {})
    if not isinstance(sessions, Mapping):
        raise ValueError("tool_exposure_session_config_invalid")
    modes = sessions.get(key, {})
    if not isinstance(modes, Mapping) or any(
        not isinstance(name, str) or not name.strip() or not isinstance(mode, str) or mode not in MODES for name, mode in modes.items()
    ):
        raise ValueError("tool_exposure_session_config_invalid")
    normalized = {}
    for name, mode in modes.items():
        trimmed = name.strip()
        if trimmed.startswith("skill:") or trimmed in LEGACY_TOOL_NAMES:
            continue
        normalized[trimmed] = mode
    for name, mode in modes.items():
        trimmed = name.strip()
        if trimmed.startswith("skill:"):
            skill_name = trimmed[len("skill:"):]
            if not SKILL_NAME_RE.fullmatch(skill_name):
                raise ValueError("tool_exposure_session_config_invalid")
            normalized[trimmed] = mode
        elif trimmed in LEGACY_TOOL_NAMES:
            normalized.setdefault(canonical_tool_name(trimmed), mode)
    return normalized


def read_session_preferences(*, base_dir, profile_user_id, memory_coordinates):
    """Return only this trusted memory scope's overrides, never profile revision."""
    key = _session_key(memory_coordinates)
    if base_dir is None or not profile_user_id:
        return {}
    return _overrides(tool_exposure_config(base_dir=base_dir, profile_user_id=profile_user_id), key)


def session_revision(modes):
    return hashlib.sha256(json.dumps(modes, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def update_session_preferences(*, base_dir, profile_user_id, memory_coordinates, action,
                               capability_ids=None, mode=None, expected_revision=None,
                               target_kind=None):
    """Set/reset already validated ids atomically; equal choices do not write."""
    from .skill_preferences import is_skill_exposure_id, normalize_capability_preference_id

    try:
        key = _session_key(memory_coordinates)
        if base_dir is None or not profile_user_id:
            raise ValueError("tool_exposure_session_unbound")
        if target_kind not in (None, "all", "tool", "skill"):
            raise ValueError("tool_exposure_session_args_invalid")
        if not isinstance(action, str) or action not in {"set", "reset"} or (action == "set" and (
            not capability_ids or not isinstance(mode, str) or mode not in MODES
        )):
            raise ValueError("tool_exposure_session_args_invalid")
        normalized_ids = None
        if capability_ids is not None:
            if not isinstance(capability_ids, (list, tuple)) or any(
                not isinstance(name, str) or not name.strip() for name in capability_ids
            ):
                raise ValueError("tool_exposure_session_args_invalid")
            normalized_ids = list(
                dict.fromkeys(
                    normalize_capability_preference_id(name, target_kind=target_kind)
                    for name in capability_ids
                )
            )

        def update(section):
            current = _overrides(section, key)
            if expected_revision is not None and expected_revision != session_revision(current):
                return {"ok": False, "status": "conflict", "reason": "tool_exposure_revision_conflict"}
            migrated = retire_profile_display_fields(section)
            if normalized_ids is not None:
                ids = normalized_ids
            elif target_kind == "tool":
                ids = sorted(name for name in current if not is_skill_exposure_id(name))
            elif target_kind == "skill":
                ids = sorted(name for name in current if is_skill_exposure_id(name))
            else:
                ids = sorted(current)
            candidate = dict(current)
            for name in ids:
                if action == "set":
                    candidate[name] = mode
                else:
                    candidate.pop(name, None)
            changed = candidate != current
            if changed:
                sessions = dict(section.get("sessionSelections", {}))
                if candidate:
                    sessions[key] = dict(sorted(candidate.items()))
                else:
                    sessions.pop(key, None)
                if sessions:
                    section["sessionSelections"] = sessions
                else:
                    section.pop("sessionSelections", None)
            return {"ok": True, "status": "updated" if changed else "unchanged", "changed": changed or migrated,
                    "revision": session_revision(candidate),
                    "overrides": {name: candidate.get(name) for name in ids}}

        return tool_exposure_config(base_dir=base_dir, profile_user_id=profile_user_id, update=update)
    except ValueError as exc:
        return {"ok": False, "status": "rejected", "reason": str(exc)}
    except OSError:
        return {"ok": False, "status": "failed", "reason": "tool_exposure_session_save_failed"}


def bind_cabinet_handler(selection, *, base_dir, storage_profile_user_id, memory_coordinates,
                         published_modes=None, publication=None):
    """Bind the stable management entry to host memory, never model coordinates."""
    from dataclasses import replace
    from types import MappingProxyType
    from .discovery import MANAGE_TOOL_EXPOSURE_TOOL_ID, ManageToolExposureHandler
    from .skill_preferences import extract_skill_exposure_modes

    if selection is None or selection.capability_catalog is None:
        return selection
    skill_modes = extract_skill_exposure_modes(published_modes)
    if not skill_modes and base_dir is not None and storage_profile_user_id and memory_coordinates is not None:
        try:
            skill_modes = extract_skill_exposure_modes(
                read_session_preferences(
                    base_dir=base_dir,
                    profile_user_id=storage_profile_user_id,
                    memory_coordinates=memory_coordinates,
                )
            )
        except ValueError:
            skill_modes = {}
    handlers = dict(selection.resolved_handlers)
    handlers[MANAGE_TOOL_EXPOSURE_TOOL_ID] = ManageToolExposureHandler(
        selection.capability_catalog, base_dir=base_dir, storage_profile_user_id=storage_profile_user_id,
        memory_coordinates=memory_coordinates, published_modes=published_modes, publication=publication)
    return replace(
        selection,
        resolved_handlers=MappingProxyType(handlers),
        skill_exposure_modes=MappingProxyType(skill_modes),
    )
