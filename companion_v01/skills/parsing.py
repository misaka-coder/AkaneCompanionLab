"""Parse Skill frontmatter and cache the original Markdown result."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

import yaml

from companion_v01.skills.contracts import (
    SKILL_MAX_DESCRIPTION_CHARS,
    SKILL_MAX_INSTRUCTION_BYTES,
    SKILL_NAME_RE,
    SKILL_TOOL_NAME_RE,
    SkillError,
)


def _clean_description(value: Any) -> str:
    text = str(value or "").replace("`", " ")
    text = "".join(" " if ord(char) < 32 else char for char in text)
    text = " ".join(text.split())
    if not text:
        raise SkillError("skill_description_required")
    if len(text) > SKILL_MAX_DESCRIPTION_CHARS:
        raise SkillError("skill_description_too_long")
    return text


def _parse_required_tools(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise SkillError("skill_required_tools_list_required")
    tools: list[str] = []
    seen: set[str] = set()
    for raw in value:
        if not isinstance(raw, str):
            raise SkillError("skill_required_tool_invalid")
        tool_name = raw.strip()
        if not SKILL_TOOL_NAME_RE.fullmatch(tool_name):
            raise SkillError("skill_required_tool_invalid", detail=tool_name[:80])
        if tool_name not in seen:
            seen.add(tool_name)
            tools.append(tool_name)
    return tuple(tools)


@dataclass(frozen=True)
class _ParsedSkillMarkdown:
    raw_bytes: bytes
    name: str
    description: str
    instructions: str
    required_tools: tuple[str, ...]
    sha256: str


def _parse_skill_markdown(raw_bytes: bytes) -> _ParsedSkillMarkdown:
    if len(raw_bytes) > SKILL_MAX_INSTRUCTION_BYTES:
        raise SkillError("skill_instructions_too_large")
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillError("skill_instructions_not_utf8") from exc
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillError("skill_frontmatter_required")
    end = next((index for index in range(1, len(lines)) if lines[index].strip() == "---"), None)
    if end is None:
        raise SkillError("skill_frontmatter_unclosed")
    try:
        metadata = yaml.safe_load("\n".join(lines[1:end])) or {}
    except yaml.YAMLError as exc:
        raise SkillError("skill_frontmatter_invalid") from exc
    if not isinstance(metadata, dict):
        raise SkillError("skill_frontmatter_object_required")
    name = str(metadata.get("name") or "").strip()
    if not SKILL_NAME_RE.fullmatch(name):
        raise SkillError("skill_name_invalid")
    description = _clean_description(metadata.get("description"))
    skill_metadata = metadata.get("metadata")
    if skill_metadata is None:
        skill_metadata = {}
    if not isinstance(skill_metadata, dict):
        raise SkillError("skill_metadata_object_required")
    required_tools = _parse_required_tools(skill_metadata.get("required_tools"))
    body = "\n".join(lines[end + 1 :]).strip()
    if not body:
        raise SkillError("skill_instructions_required")
    return _ParsedSkillMarkdown(
        raw_bytes=raw_bytes,
        name=name,
        description=description,
        instructions=body,
        required_tools=required_tools,
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
    )
