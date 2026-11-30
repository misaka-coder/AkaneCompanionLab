"""Skill metadata, immutable results, errors and existing limits."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

SKILL_FILE_NAME = "SKILL.md"


SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


SKILL_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9._-]{0,127}$")


SKILL_MAX_DESCRIPTION_CHARS = 512


SKILL_MAX_INSTRUCTION_BYTES = 256 * 1024


SKILL_MAX_RESOURCE_BYTES = 256 * 1024


SKILL_MAX_PACKAGE_BYTES = 8 * 1024 * 1024


SKILL_MAX_PACKAGE_FILES = 256


SKILL_MAX_PROMPT_ITEMS = 100


SKILL_MAX_PROMPT_CHARS = 16_000


SKILL_MAX_LISTED_FILES = 80


SKILL_DRAFT_ROOT = "skill_drafts"


SKILL_MANAGED_MOUNT = "skills"


SKILL_BUNDLED_MOUNT = "bundled_skills"


class SkillError(ValueError):
    """Structured skill validation/discovery failure."""

    def __init__(self, reason: str, *, detail: str = "") -> None:
        self.reason = str(reason or "skill_error")
        self.detail = str(detail or "")
        super().__init__(self.reason if not self.detail else f"{self.reason}:{self.detail}")


@dataclass(frozen=True)
class SkillEntry:
    name: str
    description: str
    source: str
    root: Path
    instructions: str
    instruction_sha256: str
    files: tuple[str, ...]
    required_tools: tuple[str, ...] = ()
    mount_name: str = ""
    execution_prefix: str = ""

    @property
    def revision(self) -> str:
        return self.instruction_sha256[:16]

    @property
    def execution_cwd(self) -> str:
        if self.mount_name:
            return f"alias:{self.mount_name}"
        return f"alias:{SKILL_MANAGED_MOUNT if self.source == 'managed' else SKILL_BUNDLED_MOUNT}"

    def execution_path(self, resource: str) -> str:
        relative = str(resource or "").strip().replace("\\", "/")
        return f"{self.execution_prefix}/{relative}" if self.execution_prefix else relative


@dataclass(frozen=True)
class ContributedSkillRoot:
    """One validated, generation-scoped Skill package supplied by PluginHost."""

    source: str
    root: Path
    mount_name: str


@dataclass(frozen=True)
class SkillSnapshot:
    entries: tuple[SkillEntry, ...]
    catalog_revision: str
    diagnostics: tuple[dict[str, str], ...] = ()

    def by_name(self) -> dict[str, SkillEntry]:
        return {entry.name: entry for entry in self.entries}


@dataclass(frozen=True)
class SkillReadResult:
    status: str
    name: str = ""
    revision: str = ""
    source: str = ""
    resource: str = ""
    content: str = ""
    execution_cwd: str = ""
    execution_path: str = ""
    files: tuple[str, ...] = ()
    reason: str = ""
    available: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillPublishResult:
    status: str
    name: str = ""
    revision: str = ""
    replaced: bool = False
    reason: str = ""
    catalog_revision: str = ""
