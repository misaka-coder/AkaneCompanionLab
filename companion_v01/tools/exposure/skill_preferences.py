"""Session presentation preferences and full-closure resident projection for Skills.

Skill preferences share the existing ``sessionSelections`` store and CAS revision
under ``toolExposure`` using ``skill:<name>`` typed capability IDs.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from companion_v01.skills.contracts import SKILL_NAME_RE
from ..protocol.names import canonical_tool_name
from .planner import SKILL_PREFIX, TOOL_PREFIX, plan_capability_load
from .preferences import MODES
from .session_preferences import read_session_preferences, update_session_preferences

SKILL_EXPOSURE_PREFIX = SKILL_PREFIX
DEFAULT_SKILL_EXPOSURE_MODE = "on_demand"


def is_skill_exposure_id(raw: Any) -> bool:
    return isinstance(raw, str) and raw.strip().startswith(SKILL_EXPOSURE_PREFIX)


def normalize_skill_capability_id(raw: Any, *, allow_bare: bool = False) -> str:
    """Normalize ``skill:<name>`` (or bare ``<name>`` when allowed) to canonical typed ID."""
    if not isinstance(raw, str):
        raise ValueError("skill_exposure_id_invalid")
    text = raw.strip()
    if not text:
        raise ValueError("skill_exposure_id_invalid")
    if text.startswith(SKILL_EXPOSURE_PREFIX):
        name = text[len(SKILL_EXPOSURE_PREFIX) :].strip()
    elif allow_bare and ":" not in text:
        name = text
    else:
        raise ValueError("skill_exposure_id_invalid")
    if not SKILL_NAME_RE.fullmatch(name):
        raise ValueError("skill_exposure_id_invalid")
    return f"{SKILL_EXPOSURE_PREFIX}{name}"


def extract_skill_name(capability_id: Any) -> str:
    normalized = normalize_skill_capability_id(capability_id, allow_bare=False)
    return normalized[len(SKILL_EXPOSURE_PREFIX) :]


def normalize_capability_preference_id(raw: Any, *, target_kind: str | None = None) -> str:
    """Normalize a tool or skill preference ID into its canonical ``sessionSelections`` key."""
    if target_kind == "skill":
        try:
            return normalize_skill_capability_id(raw, allow_bare=True)
        except ValueError as exc:
            raise ValueError("tool_exposure_session_args_invalid") from exc
    if not isinstance(raw, str):
        raise ValueError("tool_exposure_session_args_invalid")
    text = raw.strip()
    if not text:
        raise ValueError("tool_exposure_session_args_invalid")
    if text.startswith(SKILL_EXPOSURE_PREFIX):
        if target_kind == "tool":
            raise ValueError("tool_exposure_session_args_invalid")
        try:
            return normalize_skill_capability_id(text, allow_bare=False)
        except ValueError as exc:
            raise ValueError("tool_exposure_session_args_invalid") from exc
    if text.startswith(TOOL_PREFIX):
        target = text[len(TOOL_PREFIX) :].strip()
        if not target or ":" in target:
            raise ValueError("tool_exposure_session_args_invalid")
        canonical = canonical_tool_name(target)
        if not canonical:
            raise ValueError("tool_exposure_session_args_invalid")
        return canonical
    if ":" in text:
        raise ValueError("tool_exposure_session_args_invalid")
    canonical = canonical_tool_name(text)
    if not canonical:
        raise ValueError("tool_exposure_session_args_invalid")
    return canonical


def initial_skill_exposure_mode(skill_id: str = "") -> str:
    """All skills start as ``on_demand`` without granting execution or loading."""
    del skill_id
    return DEFAULT_SKILL_EXPOSURE_MODE


def extract_skill_exposure_modes(modes: Mapping[str, Any] | None) -> dict[str, str]:
    """Extract normalized ``skill:<name> -> mode`` overrides from a mixed map."""
    if not isinstance(modes, Mapping):
        return {}
    result: dict[str, str] = {}
    for raw_key, raw_mode in modes.items():
        if not is_skill_exposure_id(raw_key):
            continue
        if not isinstance(raw_mode, str) or raw_mode not in MODES:
            continue
        try:
            normalized_key = normalize_skill_capability_id(raw_key, allow_bare=False)
        except ValueError:
            continue
        result[normalized_key] = raw_mode
    return result


def read_skill_session_preferences(*, base_dir: Any, profile_user_id: str, memory_coordinates: Mapping[str, Any]) -> dict[str, str]:
    """Read only ``skill:<name>`` overrides for this verified session scope."""
    overrides = read_session_preferences(
        base_dir=base_dir,
        profile_user_id=profile_user_id,
        memory_coordinates=memory_coordinates,
    )
    return extract_skill_exposure_modes(overrides)


def update_skill_session_preferences(
    *,
    base_dir: Any,
    profile_user_id: str,
    memory_coordinates: Mapping[str, Any],
    action: str,
    skill_ids: Iterable[str] | None = None,
    mode: str | None = None,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """Update ``skill:<name>`` preferences under the shared ``sessionSelections`` lock & CAS."""
    if skill_ids is not None:
        if not isinstance(skill_ids, (list, tuple)) or not skill_ids:
            return {"ok": False, "status": "rejected", "reason": "tool_exposure_session_args_invalid"}
    return update_session_preferences(
        base_dir=base_dir,
        profile_user_id=profile_user_id,
        memory_coordinates=memory_coordinates,
        action=action,
        capability_ids=list(skill_ids) if skill_ids is not None else None,
        mode=mode,
        expected_revision=expected_revision,
        target_kind="skill",
    )


def project_resident_skills(
    *,
    skill_registry: Any,
    catalog: Any,
    exposure_modes: Mapping[str, Any] | None = None,
    available_tool_names: Iterable[str] | None = None,
    execution_allowlist: frozenset[str] | Iterable[str] | None = None,
    load_max_bytes: int | None = None,
) -> dict[str, Any]:
    """Render full transitive dependency closures for eligible ``resident`` Skills.

    Never emits partial ``SKILL.md`` bodies when ``required_tools`` or transitive
    dependencies are missing/disallowed or when the bundle exceeds ``load_max_bytes``.
    """
    modes = extract_skill_exposure_modes(exposure_modes)
    if skill_registry is None or not modes:
        return {
            "status": "empty",
            "text": "",
            "accepted_ids": [],
            "bundle_bytes": 0,
            "reason": "",
            "missing_capability_ids": [],
            "errors": [],
        }
    discoverable_fn = getattr(skill_registry, "list_discoverable_skills", None)
    if not callable(discoverable_fn):
        return {
            "status": "rejected",
            "text": "",
            "accepted_ids": [],
            "bundle_bytes": 0,
            "reason": "skill_load_failed",
            "missing_capability_ids": [],
            "errors": ["常驻 Skill 闭包投影失败（skill_load_failed）；未加载缺件或超预算正文。"],
        }
    discoverable = discoverable_fn(
        available_tool_names=available_tool_names,
        exposure_modes=modes,
    )
    resident_ids = [
        str(item["capability_id"])
        for item in discoverable
        if isinstance(item, Mapping) and item.get("mode") == "resident"
    ]
    if not resident_ids:
        return {
            "status": "empty",
            "text": "",
            "accepted_ids": [],
            "bundle_bytes": 0,
            "reason": "",
            "missing_capability_ids": [],
            "errors": [],
        }

    planned = plan_capability_load(
        resident_ids,
        catalog=catalog,
        skill_registry=skill_registry,
        execution_allowlist=execution_allowlist,
        load_max_bytes=load_max_bytes,
    )
    if planned.get("status") != "ok":
        reason = str(planned.get("reason") or "skill_load_failed")
        return {
            "status": "rejected",
            "text": "",
            "accepted_ids": [],
            "bundle_bytes": 0,
            "reason": reason,
            "missing_capability_ids": list(planned.get("missing_capability_ids") or ()),
            "errors": [f"常驻 Skill 闭包投影失败（{reason}）；未加载缺件或超预算正文。"],
        }

    documents = list(planned.get("documents") or ())
    bundle_content = str(documents[0].get("content") or "").strip() if documents else ""
    if not bundle_content:
        return {
            "status": "rejected",
            "text": "",
            "accepted_ids": [],
            "bundle_bytes": 0,
            "reason": "skill_load_failed",
            "missing_capability_ids": [],
            "errors": ["常驻 Skill 闭包投影失败（skill_load_failed）；未加载缺件或超预算正文。"],
        }
    return {
        "status": "ok",
        "text": f"【常驻 Skill 完整使用包（非原生工具声明）】\n{bundle_content}",
        "accepted_ids": list(planned.get("accepted_ids") or ()),
        "bundle_bytes": int(planned.get("bundle_bytes") or 0),
        "reason": "",
        "missing_capability_ids": [],
        "errors": [],
    }
