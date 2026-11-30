"""Atomic unified capability loading planner for tools and skills.

Resolves explicit ``tool:<id>``, ``skill:<name>``, and legacy unprefixed tool IDs
with full transitive dependency closure (``SkillEntry.required_tools`` and
``handler.required_skills``), cycle handling, deduplication, and strict UTF-8
byte budget enforcement before emitting a single ``capability_bundle`` document.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
import hashlib
import os
from typing import Any

from ...skills.contracts import SKILL_MAX_LISTED_FILES
from ..protocol.names import canonical_tool_name
from ..scheduling.parameters import scheduled_tool_spec
from .typescript_view import render_tool_spec_typescript

DEFAULT_LOAD_MAX_BYTES = 512 * 1024
CAPABILITY_LOAD_MAX_BYTES_ENV = "AKANE_CAPABILITY_LOAD_MAX_BYTES"
MAX_LOAD_IDS = 32
TOOL_PREFIX = "tool:"
SKILL_PREFIX = "skill:"


def resolve_capability_load_max_bytes(load_max_bytes: int | None = None) -> tuple[int | None, str]:
    """Resolve effective UTF-8 bundle byte budget from explicit argument or env config."""
    if load_max_bytes is not None:
        if isinstance(load_max_bytes, bool) or not isinstance(load_max_bytes, int) or load_max_bytes <= 0:
            return None, "capability_load_budget_config_invalid"
        return load_max_bytes, ""
    raw = os.environ.get(CAPABILITY_LOAD_MAX_BYTES_ENV)
    if raw is None or not str(raw).strip():
        return DEFAULT_LOAD_MAX_BYTES, ""
    text = str(raw).strip()
    try:
        parsed = int(text, 10)
    except ValueError:
        return None, "capability_load_budget_config_invalid"
    if parsed <= 0:
        return None, "capability_load_budget_config_invalid"
    return parsed, ""


def parse_capability_target(raw: Any) -> tuple[str | None, str, str]:
    """Parse one requested capability ID into ``(kind, canonical_id, error_reason)``.

    Supported formats:
    - ``tool:<id>`` -> ``("tool", canonical_tool_name(<id>), "")``
    - ``skill:<name>`` -> ``("skill", <name>, "")``
    - ``<id>`` (no ``:``) -> ``("tool", canonical_tool_name(<id>), "")``
    """
    if not isinstance(raw, str):
        return None, "", "capability_ids_required"
    text = raw.strip()
    if not text:
        return None, "", "capability_ids_required"
    if text.startswith(TOOL_PREFIX):
        target = text[len(TOOL_PREFIX) :].strip()
        if not target or ":" in target:
            return None, text, "capability_id_invalid"
        canonical = canonical_tool_name(target)
        if not canonical:
            return None, text, "capability_id_invalid"
        return "tool", canonical, ""
    if text.startswith(SKILL_PREFIX):
        target = text[len(SKILL_PREFIX) :].strip()
        if not target or ":" in target:
            return None, text, "capability_id_invalid"
        return "skill", target, ""
    if ":" in text:
        return None, text, "capability_id_invalid"
    canonical = canonical_tool_name(text)
    if not canonical:
        return None, text, "capability_id_invalid"
    return "tool", canonical, ""


def _extract_required_skills(handler: Any) -> tuple[tuple[str, ...], str]:
    raw = getattr(handler, "required_skills", None)
    if raw is None:
        return (), ""
    if isinstance(raw, (bytes, Mapping)):
        return (), "capability_dependency_invalid"
    items: Iterable[Any]
    if isinstance(raw, str):
        items = (raw,) if raw.strip() else ()
    elif isinstance(raw, Iterable):
        items = raw
    else:
        return (), "capability_dependency_invalid"
    seen: list[str] = []
    seen_set: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            return (), "capability_dependency_invalid"
        text = item.strip()
        if not text:
            return (), "capability_dependency_invalid"
        if text.startswith(SKILL_PREFIX):
            text = text[len(SKILL_PREFIX) :].strip()
        if not text or ":" in text:
            return (), "capability_dependency_invalid"
        if text not in seen_set:
            seen_set.add(text)
            seen.append(text)
    return tuple(seen), ""


def _extract_required_tools(skill_entry: Any) -> tuple[tuple[str, ...], str]:
    raw = getattr(skill_entry, "required_tools", ()) or ()
    if isinstance(raw, (str, bytes, Mapping)) or not isinstance(raw, Iterable):
        return (), "capability_dependency_invalid"
    seen: list[str] = []
    seen_set: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            return (), "capability_dependency_invalid"
        text = item.strip()
        if not text:
            return (), "capability_dependency_invalid"
        if text.startswith(TOOL_PREFIX):
            text = text[len(TOOL_PREFIX) :].strip()
        if not text or ":" in text:
            return (), "capability_dependency_invalid"
        canonical = canonical_tool_name(text)
        if not canonical:
            return (), "capability_dependency_invalid"
        if canonical not in seen_set:
            seen_set.add(canonical)
            seen.append(canonical)
    return tuple(seen), ""


def _render_tool_member(entry: Any) -> dict[str, str]:
    guide_fn = getattr(entry.handler, "usage_guide", None)
    guide_value = guide_fn() if callable(guide_fn) else None
    content = render_tool_spec_typescript(
        scheduled_tool_spec(entry.spec),
        usage_guide=guide_value,
        include_metadata=True,
    ).strip()
    if not content:
        raise ValueError("empty_tool_contract")
    revision = str(getattr(entry, "fingerprint", "") or "").strip()
    if not revision:
        revision = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    return {
        "kind": "tool",
        "id": str(entry.capability_id),
        "revision": revision,
        "content": content,
    }


def _render_skill_member(entry: Any) -> dict[str, str]:
    name = str(getattr(entry, "name", "") or "").strip()
    instructions = str(getattr(entry, "instructions", "") or "").strip()
    if not name or not instructions:
        raise ValueError("skill_instructions_empty")
    revision = str(getattr(entry, "revision", "") or "").strip()
    if not revision:
        sha = str(getattr(entry, "instruction_sha256", "") or "").strip()
        revision = sha[:16] if sha else hashlib.sha256(instructions.encode("utf-8")).hexdigest()[:16]
    source = str(getattr(entry, "source", "") or "").strip() or "unknown"
    exec_cwd = str(getattr(entry, "execution_cwd", "") or "").strip()
    exec_path_fn = getattr(entry, "execution_path", None)
    exec_path = exec_path_fn("SKILL.md") if callable(exec_path_fn) else f"{name}/SKILL.md"
    raw_files = list(getattr(entry, "files", ()) or ())
    bounded_files = [str(item).strip() for item in raw_files[:SKILL_MAX_LISTED_FILES] if str(item).strip()]
    files_line = ", ".join(bounded_files) if bounded_files else "(none)"
    if len(raw_files) > SKILL_MAX_LISTED_FILES:
        files_line += f" (truncated to {SKILL_MAX_LISTED_FILES} of {len(raw_files)})"
    req_tools, _ = _extract_required_tools(entry)
    lines = [
        f"### Skill: {name}",
        f"source: {source}",
        f"revision: {revision}",
        f"execution_cwd: {exec_cwd}",
        f"execution_path: {exec_path}",
        f"required_tools: {', '.join(req_tools) if req_tools else '(none)'}",
        f'resource_entry: load_skill(name="{name}", resource="<relative_path>")',
        f"files: {files_line}",
        "",
        instructions,
    ]
    content = "\n".join(lines).strip()
    return {
        "kind": "skill",
        "id": name,
        "revision": revision,
        "content": content,
    }


def _rejected_load(
    reason: str,
    *,
    missing: list[str] | None = None,
    recovery_hint: str = "",
) -> dict[str, Any]:
    missing_list = list(missing or ())
    if not recovery_hint:
        if reason in {"capability_ids_required", "capability_ids_too_many", "capability_id_invalid"}:
            recovery_hint = (
                "按工具 schema 修正 capability_ids 后重试：工具可用精确 ID 或 tool:<id>，"
                "Skill 必须使用 skill:<name>，每批最多 32 个。"
            )
        elif reason == "capability_load_budget_exceeded":
            recovery_hint = "完整能力包超预算整次拒绝；可调整配置预算或取消本次请求，不得拆分依赖/截断正文。"
        elif reason in {"capability_contract_render_failed", "skill_load_failed", "capability_dependency_invalid"}:
            recovery_hint = "目标能力契约或依赖读取校验失败，整批未加载；请检查目标状态后重试。"
        else:
            recovery_hint = (
                "本次原子预检未通过（包含显式请求或传递依赖中的不可用项），整批未加载；"
                "可用 capability_list 核对当前可见能力与精确 ID 后重试。"
            )
    payload: dict[str, Any] = {
        "status": "rejected",
        "documents": [],
        "accepted_ids": [],
        "accepted_members": [],
        "missing_capability_ids": missing_list,
        "reason": str(reason or "capability_discovery_rejected"),
        "recovery_hint": recovery_hint,
    }
    return payload


def plan_capability_load(
    capability_ids: Any,
    *,
    catalog: Any,
    skill_registry: Any = None,
    execution_allowlist: frozenset[str] | Iterable[str] | None = None,
    native_tool_ids: frozenset[str] | Iterable[str] | None = None,
    discovery_tool_ids: frozenset[str] | Iterable[str] | None = None,
    load_max_bytes: int | None = None,
) -> dict[str, Any]:
    """Plan and render an atomic ``capability_bundle`` load result."""
    resolved_max_bytes, budget_err = resolve_capability_load_max_bytes(load_max_bytes)
    if budget_err or resolved_max_bytes is None:
        return _rejected_load(
            budget_err or "capability_load_budget_config_invalid",
            recovery_hint=(
                f"能力加载预算配置无效（{CAPABILITY_LOAD_MAX_BYTES_ENV} 或显式参数须为大于 0 的整数字节数），"
                "已整次拒绝；不得静默放开预算。"
            ),
        )

    if not isinstance(capability_ids, list) or not capability_ids:
        return _rejected_load("capability_ids_required")
    if len(capability_ids) > MAX_LOAD_IDS:
        return _rejected_load("capability_ids_too_many")

    root_targets: list[tuple[str, str]] = []
    root_seen: set[tuple[str, str]] = set()
    invalid_targets: list[str] = []
    invalid_reason = ""
    for raw_item in capability_ids:
        kind, canonical_id, err = parse_capability_target(raw_item)
        if err == "capability_ids_required":
            return _rejected_load("capability_ids_required")
        if err:
            if not invalid_reason:
                invalid_reason = err
            if canonical_id and canonical_id not in invalid_targets:
                invalid_targets.append(canonical_id)
            continue
        assert kind is not None
        key = (kind, canonical_id)
        if key not in root_seen:
            root_seen.add(key)
            root_targets.append(key)

    if invalid_reason:
        return _rejected_load(invalid_reason, missing=invalid_targets)

    allowlist: frozenset[str] | None = None
    if execution_allowlist is not None:
        allowlist = frozenset(
            canonical_tool_name(str(name or "").strip())
            for name in execution_allowlist
            if str(name or "").strip()
        )

    proven_native: frozenset[str] = frozenset()
    if native_tool_ids is not None:
        proven_native = frozenset(
            canonical_tool_name(str(name or "").strip())
            for name in native_tool_ids
            if str(name or "").strip()
        )
    if allowlist is not None:
        proven_native = proven_native.intersection(allowlist)

    if discovery_tool_ids is not None:
        admitted_discovery = frozenset(
            canonical_tool_name(str(name or "").strip())
            for name in discovery_tool_ids
            if str(name or "").strip()
        )
    else:
        raw_discovery = getattr(catalog, "discovery_tool_ids", frozenset()) if catalog is not None else frozenset()
        admitted_discovery = frozenset(
            canonical_tool_name(str(name or "").strip())
            for name in raw_discovery
            if str(name or "").strip()
        )
    if allowlist is not None:
        admitted_discovery = admitted_discovery.intersection(allowlist)

    snapshot_cache: dict[str, Any] = {"loaded": False, "snapshot": None, "by_name": {}, "error": ""}

    def get_skill_by_name() -> dict[str, Any] | None:
        if snapshot_cache["loaded"]:
            return snapshot_cache["by_name"] if snapshot_cache["snapshot"] is not None else None
        snapshot_cache["loaded"] = True
        registry = skill_registry
        if registry is None and catalog is not None:
            load_skill_handler = catalog.handler("load_skill")
            if load_skill_handler is not None:
                registry = getattr(load_skill_handler, "registry", None)
        if registry is None or not callable(getattr(registry, "snapshot", None)):
            return None
        try:
            snap = registry.snapshot()
            by_name_fn = getattr(snap, "by_name", None)
            if not callable(by_name_fn):
                snapshot_cache["error"] = "skill_load_failed"
                snapshot_cache["snapshot"] = None
                snapshot_cache["by_name"] = {}
                return None
            mapping = by_name_fn()
            if not isinstance(mapping, Mapping):
                snapshot_cache["error"] = "skill_load_failed"
                snapshot_cache["snapshot"] = None
                snapshot_cache["by_name"] = {}
                return None
            snapshot_cache["snapshot"] = snap
            snapshot_cache["by_name"] = dict(mapping)
        except Exception:
            snapshot_cache["error"] = "skill_load_failed"
            snapshot_cache["snapshot"] = None
            snapshot_cache["by_name"] = {}
            return None
        return snapshot_cache["by_name"]

    queue: deque[tuple[str, str]] = deque(root_targets)
    visited: set[tuple[str, str]] = set()
    ordered_nodes: list[tuple[str, str]] = []
    missing_ids: list[str] = []
    missing_seen: set[str] = set()
    failure_reasons: list[str] = []

    def mark_missing(label: str) -> None:
        if label not in missing_seen:
            missing_seen.add(label)
            missing_ids.append(label)

    while queue:
        kind, target_id = queue.popleft()
        key = (kind, target_id)
        if key in visited:
            continue
        visited.add(key)

        if kind == "tool":
            if allowlist is not None and target_id not in allowlist:
                mark_missing(target_id)
                continue
            entry = catalog.entry(target_id) if catalog is not None else None
            if entry is not None:
                ordered_nodes.append(key)
                req_skills, dep_err = _extract_required_skills(entry.handler)
                if dep_err:
                    failure_reasons.append(dep_err)
                    continue
                for skill_name in req_skills:
                    dep_key = ("skill", skill_name)
                    if dep_key not in visited:
                        queue.append(dep_key)
            elif key not in root_seen and target_id in proven_native:
                # Proven natively declared in schema_tool_names for this turn;
                # model already sees the full JSON schema.
                continue
            else:
                discovery_fn = getattr(catalog, "discovery_entry", None) if catalog is not None else None
                d_entry = (
                    discovery_fn(target_id)
                    if key not in root_seen and callable(discovery_fn) and target_id in admitted_discovery
                    else None
                )
                if d_entry is not None:
                    # Enabled discovery tool not proven natively declared:
                    # render its full TypeScript interface into the bundle.
                    ordered_nodes.append(key)
                else:
                    mark_missing(target_id)
        elif kind == "skill":
            if allowlist is not None and "load_skill" not in allowlist:
                mark_missing(f"{SKILL_PREFIX}{target_id}")
                continue
            skill_map = get_skill_by_name()
            if snapshot_cache["error"]:
                failure_reasons.append(snapshot_cache["error"])
                continue
            if skill_map is None:
                mark_missing(f"{SKILL_PREFIX}{target_id}")
                continue
            skill_entry = skill_map.get(target_id)
            if skill_entry is None:
                mark_missing(f"{SKILL_PREFIX}{target_id}")
                continue
            ordered_nodes.append(key)
            req_tools, dep_err = _extract_required_tools(skill_entry)
            if dep_err:
                failure_reasons.append(dep_err)
                continue
            for dep_tool in req_tools:
                dep_key = ("tool", dep_tool)
                if dep_key not in visited:
                    queue.append(dep_key)

    if failure_reasons:
        return _rejected_load(failure_reasons[0], missing=missing_ids)
    if missing_ids:
        return _rejected_load("capability_not_available", missing=missing_ids)
    if not ordered_nodes:
        return _rejected_load("capability_not_available")

    members: list[dict[str, str]] = []
    accepted_ids: list[str] = []
    skill_map = snapshot_cache["by_name"]

    for kind, target_id in ordered_nodes:
        if kind == "tool":
            entry = catalog.entry(target_id) if catalog is not None else None
            if entry is None and callable(getattr(catalog, "discovery_entry", None)):
                entry = catalog.discovery_entry(target_id)
            if entry is None:
                return _rejected_load("capability_not_available", missing=[target_id])
            try:
                member = _render_tool_member(entry)
            except (TypeError, ValueError):
                return _rejected_load("capability_contract_render_failed")
            members.append(member)
            accepted_ids.append(target_id)
        else:
            skill_entry = skill_map.get(target_id)
            if skill_entry is None:
                return _rejected_load("capability_not_available", missing=[f"{SKILL_PREFIX}{target_id}"])
            try:
                member = _render_skill_member(skill_entry)
            except (TypeError, ValueError, OSError):
                return _rejected_load("skill_load_failed")
            members.append(member)
            accepted_ids.append(f"{SKILL_PREFIX}{target_id}")

    header = "[能力使用说明包]\n" + ", ".join(accepted_ids)
    bundle_content = "\n\n".join([header, *(member["content"] for member in members)])
    total_bytes = len(bundle_content.encode("utf-8"))
    if total_bytes > resolved_max_bytes:
        return _rejected_load(
            "capability_load_budget_exceeded",
            recovery_hint=(
                f"完整能力包（{total_bytes} 字节）超出上限（{resolved_max_bytes} 字节），已整次拒绝；"
                f"可调整环境变量 {CAPABILITY_LOAD_MAX_BYTES_ENV} 或取消本次请求，不得拆分依赖/截断正文。"
            ),
        )

    bundle_doc = {
        "kind": "capability_bundle",
        "capability_id": "capability_bundle",
        "members": members,
        "content": bundle_content,
    }
    return {
        "status": "ok",
        "documents": [bundle_doc],
        "accepted_ids": accepted_ids,
        "accepted_members": [
            {"kind": member["kind"], "id": member["id"], "revision": member["revision"]}
            for member in members
        ],
        "bundle_bytes": total_bytes,
        "missing_capability_ids": [],
        "reason": "",
        "recovery_hint": "",
    }


__all__ = [
    "CAPABILITY_LOAD_MAX_BYTES_ENV",
    "DEFAULT_LOAD_MAX_BYTES",
    "MAX_LOAD_IDS",
    "SKILL_PREFIX",
    "TOOL_PREFIX",
    "parse_capability_target",
    "plan_capability_load",
    "resolve_capability_load_max_bytes",
]
