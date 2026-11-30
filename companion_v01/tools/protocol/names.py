"""Explicit migration of retired builtin names at ingress and persisted reads."""
from __future__ import annotations

from typing import Any, Mapping

LEGACY_TOOL_NAMES = {
    "list_workspace": "list_material_directory",
    "read_workspace": "read_material_files",
    "register_workspace_items": "register_material_files",
    "load_material": "load_images",
    "workspace_write": "write_file",
    "edit_file": "edit",
    "workspace_edit": "edit",
    "apply_file_patch": "apply_patch",
    "workspace_patch": "apply_patch",
    "exec_run": "run_command",
    "exec_status": "read_task_output",
    "exec_cancel": "cancel_task",
    "exec_input": "write_command_input",
}


def canonical_tool_name(name: str) -> str:
    return LEGACY_TOOL_NAMES.get(name, name)


def canonical_tool_keys(values: Mapping[str, Any]) -> dict[str, Any]:
    """A saved explicit new key takes precedence over its retired spelling."""
    result = {canonical_tool_name(key): value for key, value in values.items() if key not in LEGACY_TOOL_NAMES}
    for key, value in values.items():
        result.setdefault(canonical_tool_name(key), value)
    return result


def canonical_legacy_call(value: dict[str, Any]) -> dict[str, Any]:
    original = str(value.get("type") or "").strip()
    name = canonical_tool_name(original)
    if name == original:
        return value
    # Preserve the real provider call for replay; only business routing changes.
    return {**value, "type": name,
            "_tool_model_name": value.get("_tool_model_name") or original,
            "_tool_model_arguments": value.get("_tool_model_arguments") if "_tool_model_arguments" in value else {
                key: item for key, item in value.items() if key != "type" and not key.startswith("_")}}
