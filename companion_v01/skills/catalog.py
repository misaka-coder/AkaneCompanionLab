"""Render the progressively disclosed catalog from one registry snapshot."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from companion_v01.skills.contracts import SKILL_MAX_PROMPT_CHARS, SKILL_MAX_PROMPT_ITEMS, SkillSnapshot
from companion_v01.tools.exposure.skill_preferences import (
    DEFAULT_SKILL_EXPOSURE_MODE,
    SKILL_EXPOSURE_PREFIX,
    extract_skill_exposure_modes,
)
from companion_v01.tools.protocol.names import canonical_tool_name


def _normalize_available_tools(available_tool_names: Iterable[str] | None) -> set[str] | None:
    if available_tool_names is None:
        return None
    normalized: set[str] = set()
    for item in available_tool_names:
        text = str(item or "").strip()
        if text:
            normalized.add(canonical_tool_name(text))
    return normalized


class SkillCatalogMixin:
    """Render the progressively disclosed catalog from one registry snapshot."""

    def list_discoverable_skills(
        self,
        *,
        available_tool_names: Iterable[str] | None = None,
        exposure_modes: Mapping[str, str] | None = None,
    ) -> tuple[dict[str, Any], ...]:
        """Return all tool-eligible skills (including ``catalog_only``) from one snapshot."""
        snapshot = self.snapshot()
        available = _normalize_available_tools(available_tool_names)
        skill_modes = extract_skill_exposure_modes(exposure_modes)
        items: list[dict[str, Any]] = []
        for entry in snapshot.entries:
            req_tools = tuple(canonical_tool_name(str(tool).strip()) for tool in entry.required_tools)
            if available is not None and not set(req_tools).issubset(available):
                continue
            capability_id = f"{SKILL_EXPOSURE_PREFIX}{entry.name}"
            mode = skill_modes.get(capability_id, DEFAULT_SKILL_EXPOSURE_MODE)
            items.append(
                {
                    "capability_id": capability_id,
                    "name": entry.name,
                    "display_name": entry.name,
                    "description": entry.description,
                    "source": entry.source,
                    "revision": entry.revision,
                    "required_tools": list(entry.required_tools),
                    "mode": mode,
                }
            )
        return tuple(items)

    def prompt_catalog(
        self,
        *,
        available_tool_names: Iterable[str] | None = None,
        exposure_modes: Mapping[str, str] | None = None,
    ) -> str:
        return self.prompt_catalog_projection(
            available_tool_names=available_tool_names,
            exposure_modes=exposure_modes,
        )["text"]

    def prompt_catalog_projection(
        self,
        *,
        available_tool_names: Iterable[str] | None = None,
        exposure_modes: Mapping[str, str] | None = None,
        snapshot: SkillSnapshot | None = None,
    ) -> dict[str, Any]:
        """Render and compare the same confirmed snapshot, without private locators."""
        if snapshot is None:
            snapshot = self.snapshot()
        available = _normalize_available_tools(available_tool_names)
        skill_modes = extract_skill_exposure_modes(exposure_modes) if exposure_modes is not None else None
        visible_with_modes = []
        for entry in snapshot.entries:
            req_tools = tuple(canonical_tool_name(str(tool).strip()) for tool in entry.required_tools)
            if available is not None and not set(req_tools).issubset(available):
                continue
            mode = (
                skill_modes.get(f"{SKILL_EXPOSURE_PREFIX}{entry.name}", DEFAULT_SKILL_EXPOSURE_MODE)
                if skill_modes is not None
                else DEFAULT_SKILL_EXPOSURE_MODE
            )
            visible_with_modes.append((entry, mode))

        short_entries = tuple(entry for entry, mode in visible_with_modes if mode == "on_demand")
        lines = [
            f"【可按需加载的 Skills（目录版本 {snapshot.catalog_revision}）】",
            '按需用 capability_load(capability_ids=["skill:<name>"]) 加载完整 Skill 使用包（兼容 load_skill(name)）；Skill 不增加权限或自动执行代码。',
        ]
        used = len("\n".join(lines))
        included = 0
        for entry in short_entries:
            line = f"- {SKILL_EXPOSURE_PREFIX}{entry.name}：{entry.description}"
            if included >= SKILL_MAX_PROMPT_ITEMS or used + len(line) + 1 > SKILL_MAX_PROMPT_CHARS:
                break
            lines.append(line)
            used += len(line) + 1
            included += 1
        if not snapshot.entries:
            lines.append("- 当前没有已安装的 Skill。")
        elif not visible_with_modes:
            lines.append("- 当前工具集合没有可加载的 Skill。")
        elif not short_entries:
            lines.append(
                '- 当前没有按需展示的 Skill。常驻 Skill 已在初始上下文提供，隐藏项仍可通过 capability_load(capability_ids=["skill:<name>"]) 或 load_skill 访问。'
            )
        elif included < len(short_entries):
            lines.append(
                f"- 目录已截到 {included}/{len(short_entries)} 项；可用 capability_load 按已知 skill:<name> 打开（兼容 load_skill）。"
            )

        source_failed = any(item.get("reason") == "skill_contribution_source_failed" for item in snapshot.diagnostics)
        package_diagnostics = tuple(
            item for item in snapshot.diagnostics if item.get("reason") != "skill_contribution_source_failed"
        )
        if source_failed:
            lines.append("- Skill 贡献来源暂不可用，相关贡献未加载。")
        if package_diagnostics:
            fallback_count = sum(item.get("fallback") == "last_good" for item in package_diagnostics)
            ignored_count = len(package_diagnostics) - fallback_count
            lines.append(
                f"- 热重载诊断：{fallback_count} 项继续使用上一有效版本，{ignored_count} 项无效更新暂未加载；可用 manage_skill(validate) 检查草稿。"
            )

        entries_payload: dict[str, dict[str, Any]] = {}
        for entry, mode in visible_with_modes:
            if exposure_modes is not None and mode == "catalog_only":
                entries_payload[entry.name] = {"mode": "catalog_only"}
                continue
            item_payload: dict[str, Any] = {
                "description": entry.description,
                "revision": entry.revision,
                "required_tools": list(entry.required_tools),
            }
            if exposure_modes is not None:
                item_payload["mode"] = mode
            entries_payload[entry.name] = item_payload

        return {
            "text": "\n".join(lines),
            "entries": entries_payload,
        }
