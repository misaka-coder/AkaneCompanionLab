"""Validate drafts and atomically publish through the owning registry lock."""

from __future__ import annotations

import json
import os
import shutil
import uuid
from pathlib import Path

from companion_v01.skills.contracts import SkillError, SkillPublishResult
from companion_v01.skills.packages import _entry_from_dir


class SkillPublishingMixin:
    """Validate drafts and atomically publish through the owning registry lock."""

    def _resolve_draft(self, draft_path: str) -> Path:
        raw = str(draft_path or "").strip().replace("\\", "/")
        parts = Path(raw).parts
        if not raw or Path(raw).is_absolute() or ".." in parts:
            raise SkillError("skill_draft_path_invalid")
        candidate = (self.execution_workspace_root / raw).resolve(strict=False)
        try:
            candidate.relative_to(self.execution_workspace_root)
        except ValueError as exc:
            raise SkillError("skill_draft_path_escape") from exc
        if candidate.is_symlink() or not candidate.is_dir():
            raise SkillError("skill_draft_directory_missing")
        return candidate

    def validate_draft(self, draft_path: str) -> SkillPublishResult:
        with self._lock:
            try:
                draft = self._resolve_draft(draft_path)
                entry = _entry_from_dir(draft, source="managed")
            except SkillError as exc:
                return SkillPublishResult(status="invalid", reason=exc.reason)
            if (self.bundled_root / entry.name).is_dir():
                return SkillPublishResult(
                    status="invalid",
                    name=entry.name,
                    reason="bundled_skill_name_reserved",
                )
            return SkillPublishResult(status="valid", name=entry.name, revision=entry.revision)

    def publish(self, draft_path: str, *, replace: bool = False) -> SkillPublishResult:
        with self._lock:
            try:
                draft = self._resolve_draft(draft_path)
                draft_entry = _entry_from_dir(draft, source="managed")
            except SkillError as exc:
                return SkillPublishResult(status="invalid", reason=exc.reason)
            if (self.bundled_root / draft_entry.name).is_dir():
                return SkillPublishResult(
                    status="conflict",
                    name=draft_entry.name,
                    reason="bundled_skill_name_reserved",
                )
            destination = self.managed_root / draft_entry.name
            existed = destination.exists()
            if existed and not replace:
                return SkillPublishResult(status="conflict", name=draft_entry.name, reason="skill_exists")
            token = uuid.uuid4().hex
            staging = self.managed_root / f".{draft_entry.name}.tmp-{token}"
            backup = self.managed_root / f".{draft_entry.name}.old-{token}"
            try:
                shutil.copytree(draft, staging, symlinks=True)
                staged_entry = _entry_from_dir(staging, source="managed", enforce_directory_name=False)
                marker = {
                    "schema_version": 1,
                    "name": staged_entry.name,
                    "revision": staged_entry.revision,
                }
                (staging / ".akane-skill.json").write_text(
                    json.dumps(marker, ensure_ascii=False, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                if existed:
                    os.replace(destination, backup)
                try:
                    os.replace(staging, destination)
                except Exception:
                    if existed and backup.exists():
                        os.replace(backup, destination)
                    raise
                if backup.exists():
                    shutil.rmtree(backup, ignore_errors=True)
            except (OSError, SkillError) as exc:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                reason = exc.reason if isinstance(exc, SkillError) else "skill_publish_failed"
                return SkillPublishResult(status="error", name=draft_entry.name, reason=reason)
            snapshot = self.snapshot()
            published = snapshot.by_name().get(draft_entry.name)
            if published is None:
                return SkillPublishResult(status="error", name=draft_entry.name, reason="skill_reload_failed")
            return SkillPublishResult(
                status="published",
                name=published.name,
                revision=published.revision,
                replaced=existed,
                catalog_revision=snapshot.catalog_revision,
            )
