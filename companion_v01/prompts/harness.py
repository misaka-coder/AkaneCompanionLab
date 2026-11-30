"""Editable experimental guidance, selected once for the existing request scope."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tomllib
from typing import Any


PRESET_DIRECTORY = Path(__file__).with_name("harness")


@dataclass(frozen=True)
class Guidance:
    path: str
    text: str
    requires: tuple[tuple[str, ...], ...] = ()
    modes: tuple[str, ...] = ()
    async_required: bool = False

    def applies(self, *, tools: frozenset[str], mode: str, async_available: bool) -> bool:
        return (all(any(tool in tools for tool in clause) for clause in self.requires)
                and (not self.modes or mode in self.modes)
                and (not self.async_required or async_available))


@dataclass(frozen=True)
class HarnessPrompt:
    current_request: str
    reply: str
    tool_execution: str
    guidance: tuple[Guidance, ...]

    def render(self, *, tools: frozenset[str], mode: str, async_available: bool,
               identity: str = "", current: tuple[Guidance, ...] = (),
               reply: tuple[Guidance, ...] = (), execution: tuple[Guidance, ...] = ()) -> str:
        selected = tuple(item for item in self.guidance
                         if item.applies(tools=tools, mode=mode, async_available=async_available))
        parts = ["[IDENTITY & PERSONA]" + (f"\n\n{identity.strip()}" if identity.strip() else "")]
        for branch, core, extra in (("CURRENT REQUEST", self.current_request, current),
                                   ("REPLY", self.reply, reply),
                                   ("TOOL EXECUTION", self.tool_execution, execution)):
            if core:
                parts.append(core)
            seen: set[tuple[str, str]] = set()
            for item in (*selected, *extra):
                if item.path.split(" / ", 1)[0] != branch or not item.text.strip():
                    continue
                key = (item.path, item.text.strip())
                if key in seen:
                    continue
                seen.add(key)
                parts.append(f"[{item.path}]\n\n{item.text.strip()}")
        return "\n\n".join(parts)


def load_harness_prompt(directory: Path | None = None) -> HarnessPrompt | None:
    """Read repository-owned text only; unknown selections fail rather than blend presets."""
    directory = (directory or PRESET_DIRECTORY).resolve()
    data = tomllib.loads((directory / "preset.toml").read_text(encoding="utf-8"))
    variant = data["variant"]
    if variant == "legacy":
        return None
    if variant != "v0.2":
        raise ValueError("unknown_harness_prompt_variant")

    def text(name: str) -> str:
        path = (directory / name).resolve()
        if not path.is_relative_to(directory):
            raise ValueError("harness_prompt_path_outside_preset")
        content = path.read_text(encoding="utf-8").strip()
        if not content:
            raise ValueError("empty_harness_prompt_text")
        return content

    guidance = []
    paths: set[str] = set()
    for item in data.get("guidance", []):
        path = item["path"]
        if (not isinstance(path, str) or "\n" in path or "]" in path
                or path.split(" / ", 1)[0] not in {"CURRENT REQUEST", "REPLY", "TOOL EXECUTION"}
                or " / " not in path or path in paths):
            raise ValueError("invalid_harness_guidance_path")
        paths.add(path)
        if "tools" in item or "any_of" in item:
            raise ValueError("legacy_harness_guidance_condition")
        requires, modes = item.get("requires", []), item.get("modes", [])
        if ("requires" in item and not requires) or (
                not isinstance(requires, list) or not isinstance(modes, list)
                or any(not isinstance(clause, list) or not clause for clause in requires)
                or any(not isinstance(value, str) or not value
                       for clause in requires for value in clause)
                or any(not isinstance(value, str) or not value for value in modes)
                or type(item.get("async_required", False)) is not bool):
            raise ValueError("invalid_harness_guidance_condition")
        guidance.append(Guidance(path, text(item["file"]),
                                 tuple(tuple(clause) for clause in requires), tuple(modes),
                                 item.get("async_required", False)))
    return HarnessPrompt(text("current_request.md"), text("reply.md"),
                         text("tool_execution.md"), tuple(guidance))


def request_harness_prompt(state: dict[str, Any] | None) -> HarnessPrompt | None:
    """Freeze even the legacy selection for one PreparedTurn; no persistent second state."""
    if state is None:
        return load_harness_prompt()
    key = "_harness_prompt"
    if key not in state:
        state[key] = load_harness_prompt()
    return state[key]


def visible_tool_names(selection: Any) -> frozenset[str]:
    """Tools the model can actually see this turn, still inside the host ceiling.

    ``catalog_only`` entries are neither declared nor listed, so guidance that
    requires them would describe something absent from the model's view. The
    executable ceiling is kept as an upper bound: a subagent narrowed to three
    tools must not inherit browser guidance from the wider session.
    """
    if selection is None:
        return frozenset()
    names = frozenset(selection.tool_names)
    if selection.execution_allowlist is not None:
        names = names.intersection(selection.execution_allowlist)
    modes = getattr(selection, "exposure_modes", None) or {}
    return frozenset(name for name in names if modes.get(name, "resident") != "catalog_only")
