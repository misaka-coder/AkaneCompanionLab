"""Validate Skill packages, resource paths and contributed roots."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Iterable

from companion_v01.skills.contracts import (
    SKILL_FILE_NAME,
    SKILL_MAX_INSTRUCTION_BYTES,
    SKILL_MAX_PACKAGE_BYTES,
    SKILL_MAX_PACKAGE_FILES,
    SkillEntry,
    SkillError,
)
from companion_v01.skills.parsing import _parse_skill_markdown, _ParsedSkillMarkdown


def _safe_relative_file(root: Path, relative: str) -> Path:
    raw = str(relative or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or ".." in Path(raw).parts:
        raise SkillError("skill_resource_path_invalid")
    candidate = (root / raw).resolve(strict=False)
    resolved_root = root.resolve(strict=True)
    try:
        candidate.relative_to(resolved_root)
    except ValueError as exc:
        raise SkillError("skill_resource_path_escape") from exc
    if candidate.is_symlink():
        raise SkillError("skill_resource_symlink_not_allowed")
    if not candidate.is_file():
        raise SkillError("skill_resource_not_found")
    return candidate


def _iter_package_files(root: Path) -> Iterable[tuple[Path, str]]:
    count = 0
    total = 0
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix().casefold()):
        try:
            file_stat = path.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise SkillError("skill_package_stat_failed") from exc
        if stat.S_ISLNK(file_stat.st_mode):
            raise SkillError("skill_package_symlink_not_allowed")
        if not stat.S_ISREG(file_stat.st_mode):
            continue
        count += 1
        if count > SKILL_MAX_PACKAGE_FILES:
            raise SkillError("skill_package_too_many_files")
        total += file_stat.st_size
        if total > SKILL_MAX_PACKAGE_BYTES:
            raise SkillError("skill_package_too_large")
        yield path, path.relative_to(root).as_posix()


def _entry_from_dir(
    root: Path,
    *,
    source: str,
    enforce_directory_name: bool = True,
    mount_name: str = "",
    execution_prefix: str | None = None,
    markdown_cache: dict[Path, _ParsedSkillMarkdown] | None = None,
) -> SkillEntry:
    if root.is_symlink() or not root.is_dir():
        raise SkillError("skill_directory_invalid")
    skill_path = root / SKILL_FILE_NAME
    if not skill_path.is_file() or skill_path.is_symlink():
        raise SkillError("skill_file_missing")
    try:
        raw_bytes = skill_path.read_bytes()
    except OSError as exc:
        raise SkillError("skill_read_failed", detail=type(exc).__name__) from exc
    if len(raw_bytes) > SKILL_MAX_INSTRUCTION_BYTES:
        raise SkillError("skill_instructions_too_large")
    parsed = markdown_cache.get(skill_path) if markdown_cache is not None else None
    if parsed is None or parsed.raw_bytes != raw_bytes:
        parsed = _parse_skill_markdown(raw_bytes)
    name = parsed.name
    if enforce_directory_name and name != root.name:
        raise SkillError("skill_name_directory_mismatch", detail=f"{root.name}!={name}")
    files = tuple(
        relative
        for _path, relative in _iter_package_files(root)
        if relative not in {SKILL_FILE_NAME, ".akane-skill.json"}
    )
    entry = SkillEntry(
        name=name,
        description=parsed.description,
        source=source,
        root=root.resolve(strict=True),
        instructions=parsed.instructions,
        instruction_sha256=parsed.sha256,
        files=files,
        required_tools=parsed.required_tools,
        mount_name=mount_name,
        execution_prefix=root.name if execution_prefix is None else execution_prefix,
    )
    if markdown_cache is not None:
        markdown_cache[skill_path] = parsed
    return entry


def validate_contributed_skill_root(root: str | Path) -> SkillEntry:
    """Validate one plugin-shipped Skill without publishing its physical path."""

    return _entry_from_dir(Path(root), source="plugin")
