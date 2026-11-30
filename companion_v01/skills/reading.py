"""Read Skill instructions and scoped resources on demand."""

from __future__ import annotations

import hashlib

from companion_v01.skills.contracts import (
    SKILL_FILE_NAME,
    SKILL_MAX_LISTED_FILES,
    SKILL_MAX_RESOURCE_BYTES,
    SkillError,
    SkillReadResult,
)
from companion_v01.skills.packages import _safe_relative_file


class SkillReadingMixin:
    """Read Skill instructions and scoped resources on demand."""

    def load(self, name: str, *, resource: str = "") -> SkillReadResult:
        snapshot = self.snapshot()
        clean_name = str(name or "").strip()
        entry = snapshot.by_name().get(clean_name)
        if entry is None:
            return SkillReadResult(
                status="not_found",
                name=clean_name,
                reason="skill_not_found",
                available=tuple(item.name for item in snapshot.entries),
            )
        relative = str(resource or "").strip().replace("\\", "/")
        if relative:
            try:
                path = _safe_relative_file(entry.root, relative)
                raw = path.read_bytes()
            except SkillError as exc:
                return SkillReadResult(status="error", name=entry.name, reason=exc.reason)
            except OSError:
                return SkillReadResult(status="error", name=entry.name, reason="skill_resource_read_failed")
            if len(raw) > SKILL_MAX_RESOURCE_BYTES:
                return SkillReadResult(status="error", name=entry.name, reason="skill_resource_too_large")
            try:
                content = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            except UnicodeDecodeError:
                return SkillReadResult(status="error", name=entry.name, reason="skill_resource_not_utf8")
            resource_revision = hashlib.sha256(raw).hexdigest()[:16]
            return SkillReadResult(
                status="loaded",
                name=entry.name,
                revision=resource_revision,
                source=entry.source,
                resource=relative,
                content=content,
                execution_cwd=entry.execution_cwd,
                execution_path=entry.execution_path(relative),
                files=entry.files[:SKILL_MAX_LISTED_FILES],
            )
        return SkillReadResult(
            status="loaded",
            name=entry.name,
            revision=entry.revision,
            source=entry.source,
            resource=SKILL_FILE_NAME,
            content=entry.instructions,
            execution_cwd=entry.execution_cwd,
            execution_path=entry.execution_path(SKILL_FILE_NAME),
            files=entry.files[:SKILL_MAX_LISTED_FILES],
        )
