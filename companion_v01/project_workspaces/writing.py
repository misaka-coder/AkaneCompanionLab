"""Hash-guarded source writes and transactional multi-file patches with rollback."""
from __future__ import annotations

import hashlib
import difflib
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any, Mapping

from .contracts import ProjectWorkspaceError, ProjectWorkspaceScope
from ..jobs.observations import current_observer, observe

PROJECT_WRITE_MAX_CHARS = 256 * 1024

PROJECT_PATCH_MAX_CHARS = 256 * 1024


def file_change_ranges(original: bytes, updated: bytes) -> dict[str, Any]:
    """Report mechanical line ranges; large/binary sources stay explicit."""
    if max(len(original), len(updated)) > 1024 * 1024:
        return {"change_ranges_complete": False, "change_ranges_reason": "source_too_large"}
    try:
        before, after = original.decode("utf-8").splitlines(), updated.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return {"change_ranges_complete": False, "change_ranges_reason": "source_not_utf8"}
    if max(len(before), len(after)) > 20_000:
        return {"change_ranges_complete": False, "change_ranges_reason": "too_many_lines"}
    ranges = [{"operation": kind, "old_start_line": i + 1, "old_line_count": j - i,
               "new_start_line": k + 1, "new_line_count": m - k}
              for kind, i, j, k, m in difflib.SequenceMatcher(None, before, after).get_opcodes() if kind != "equal"]
    return {"changed_ranges": ranges[:100], "change_ranges_complete": len(ranges) <= 100,
            "byte_content_changed": original != updated,
            "line_terminators_changed": original != updated and before == after}


def _observe_file_change(*, path, original, updated, operation, source_path=""):
    """Publish a committed write from its existing before/after bytes, never reread disk."""
    if current_observer() is None:
        return
    try:
        data = {"path": path, "operation": operation, "source_path": source_path}
        if any(Path(name).name.lower().startswith(".env") for name in (path, source_path) if name):
            observe("file_change", {**data, "preview_unavailable": "sensitive_configuration"})
            return
        if max(len(original), len(updated)) > 1024 * 1024:
            observe("file_change", {**data, "preview_unavailable": "source_too_large"})
            return
        try:
            before, after = original.decode("utf-8"), updated.decode("utf-8")
        except UnicodeDecodeError:
            observe("file_change", {**data, "preview_unavailable": "source_not_utf8"})
            return
        lines, length, truncated = [], 0, False
        added = removed = 0
        diff = difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                fromfile="/dev/null" if operation == "create" else "a/" + (source_path or path),
                tofile="/dev/null" if operation == "delete" else "b/" + path)
        for index, line in enumerate(diff):
            if index >= 2:  # Only the first two records are file headers.
                added += line.startswith("+")
                removed += line.startswith("-")
            if truncated:
                continue
            # difflib preserves unterminated source lines; unified diff needs a marker.
            line = line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
            if length + len(line) > 128 * 1024:
                truncated = True
                continue
            lines.append(line)
            length += len(line)
        content = "".join(lines)
        observe("file_change", {**data, "text": content[:2500], "truncated": truncated,
                                "added_lines": added, "removed_lines": removed}, content)
    except Exception:
        # Display projection must never turn a successful write into a retry.
        logging.getLogger("akane.observations").exception("committed file observation could not be projected")


class _EditMatchError(Exception):
    """Internal signal: a literal edit could not be located, or was ambiguous."""

    def __init__(self, reason: str, occurrence_count: int = 0) -> None:
        super().__init__(reason)
        self.reason = reason
        self.occurrence_count = occurrence_count


def _edit_exact_candidates(original_text: str, old_text: str, new_text: str):
    """Literal candidates, strictest first; each keeps the file's own bytes."""
    yield old_text, new_text, "exact"
    if "\r\n" in original_text and "\r\n" not in old_text:
        yield (old_text.replace("\n", "\r\n"),
               new_text.replace("\r\n", "\n").replace("\n", "\r\n"), "exact_crlf")
    elif "\r\n" not in original_text and "\r\n" in old_text:
        yield old_text.replace("\r\n", "\n"), new_text.replace("\r\n", "\n"), "exact_lf"
    if "\\n" in old_text or "\\t" in old_text:
        # A model that serialized escapes meant real line breaks and tabs.
        unescaped = old_text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")
        if unescaped != old_text:
            yield (unescaped,
                   new_text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t"),
                   "unescaped")


def _rstrip_line(line: str) -> str:
    return line.rstrip()


def _strip_line(line: str) -> str:
    return line.strip()


def _collapse_whitespace(line: str) -> str:
    return " ".join(line.split())


# Progressive relaxation, used only when no literal candidate matched at all.
# Each entry maps file and target lines into the same comparable shape.
_LINE_MATCH_STRATEGIES = (
    ("line_trimmed", _rstrip_line, False),
    ("line_stripped", _strip_line, True),
    ("whitespace_collapsed", _collapse_whitespace, True),
)


def _find_line_spans(file_lines: list[str], target_lines: list[str], normalize) -> list[int]:
    span = len(target_lines)
    if not span or span > len(file_lines):
        return []
    targets = [normalize(line) for line in target_lines]
    if not any(targets):
        return []
    return [start for start in range(len(file_lines) - span + 1)
            if all(normalize(file_lines[start + offset]) == targets[offset]
                   for offset in range(span))]


def _common_indent(lines: list[str]) -> str:
    prefixes = [re.match(r"[ \t]*", line).group(0) for line in lines if line.strip()]
    return os.path.commonprefix(prefixes) if prefixes else ""


def _indent_delta(file_indent: str, target_lines: list[str]) -> str:
    """How far the matched block moves to sit where the file already had it."""
    common = _common_indent(target_lines)
    if common and file_indent.startswith(common):
        return file_indent[len(common):]
    return file_indent


def _render_line_block(original_text: str, terminated: bool, new_text: str,
                       indent: str = "") -> str:
    """Rebuild a replaced line block under the file's own newline convention."""
    newline = "\r\n" if "\r\n" in original_text else "\n"
    body = new_text.replace("\r\n", "\n")
    trailing = body.endswith("\n")
    lines = body[:-1].split("\n") if trailing else body.split("\n")
    if indent:
        lines = [indent + line if line.strip() else line for line in lines]
    rendered = newline.join(lines)
    if terminated and rendered:
        rendered += newline
    return rendered


def _apply_literal_edit(original_text: str, old_text: str, new_text: str, *,
                        replace_all: bool) -> tuple[str, int, str]:
    """Return the updated text, the replacement count, and how it matched."""
    for candidate_old, candidate_new, matched_by in _edit_exact_candidates(
            original_text, old_text, new_text):
        count = original_text.count(candidate_old)
        if not count:
            continue
        if count > 1 and not replace_all:
            raise _EditMatchError("old_string_not_unique", count)
        if replace_all:
            return original_text.replace(candidate_old, candidate_new), count, matched_by
        return original_text.replace(candidate_old, candidate_new, 1), 1, matched_by
    file_lines = original_text.splitlines(keepends=True)
    target_lines = old_text.replace("\r\n", "\n").splitlines()
    if not target_lines or not any(line.strip() for line in target_lines):
        raise _EditMatchError("old_string_not_found", 0)
    span = len(target_lines)
    for matched_by, normalize, keeps_indent in _LINE_MATCH_STRATEGIES:
        starts = _find_line_spans(file_lines, target_lines, normalize)
        if not starts:
            continue
        if len(starts) > 1 and not replace_all:
            raise _EditMatchError("old_string_not_unique", len(starts))
        updated = original_text
        for start in sorted(starts, reverse=True):
            head = sum(len(line) for line in file_lines[:start])
            tail = head + sum(len(line) for line in file_lines[start:start + span])
            indent = ""
            if keeps_indent:
                indent = _indent_delta(re.match(r"[ \t]*", file_lines[start]).group(0), target_lines)
            block = _render_line_block(original_text, file_lines[start + span - 1].endswith("\n"),
                                       new_text, indent)
            updated = updated[:head] + block + updated[tail:]
        return updated, len(starts), matched_by
    raise _EditMatchError("old_string_not_found", 0)


class ProjectWritingMixin:
    def write(
        self,
        *,
        scope: ProjectWorkspaceScope | None,
        path: str,
        content: str,
        workspace_id: str = "",
        operation_root: str | Path | None = None,
        expected_sha256: str = "",
        mode: str = "create_or_replace",
    ) -> dict[str, Any]:
        text = str(content)
        if len(text) > PROJECT_WRITE_MAX_CHARS:
            raise ProjectWorkspaceError(
                "content_too_large",
                max_chars=PROJECT_WRITE_MAX_CHARS,
                actual_chars=len(text),
                recommended_action="split_source_file_or_use_smaller_patch",
            )
        clean_mode = str(mode or "create_or_replace").strip()
        if clean_mode not in {"create", "replace", "create_or_replace"}:
            raise ProjectWorkspaceError("invalid_write_mode")
        record, root = self._resolve_operation_root(
            scope=scope,
            workspace_id=workspace_id,
            operation_root=operation_root,
        )
        relative = self._relative_path(path)
        target = self._safe_child(root, relative.as_posix())
        with self._lock:
            exists = target.exists()
            if exists and (target.is_symlink() or not target.is_file()):
                raise ProjectWorkspaceError("path_conflict")
            if clean_mode == "create" and exists:
                raise ProjectWorkspaceError("path_conflict")
            if clean_mode == "replace" and not exists:
                raise ProjectWorkspaceError("source_missing")
            current = target.read_bytes() if exists else b""
            read_location = self._read_location(record=record, root=root)
            self._check_expected_hash(
                current=current,
                expected_sha256=expected_sha256,
                exists=exists,
                path=relative.as_posix(),
                read_location=read_location,
            )
            data = text.encode("utf-8")
            changes = file_change_ranges(current, data)
            self._atomic_write(target, data)
        _observe_file_change(path=relative.as_posix(), original=current, updated=data,
                             operation="update" if exists else "create")
        return {
            "status": "succeeded",
            "workspace_id": str(record["workspace_id"]),
            "effective_cwd": str(root),
            "path": relative.as_posix(),
            "created": not exists,
            "replaced": exists,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            **changes,
        }

    def edit_text(
        self,
        *,
        scope: ProjectWorkspaceScope | None,
        path: str,
        old_string: str,
        new_string: str,
        workspace_id: str = "",
        operation_root: str | Path | None = None,
        replace_all: bool = False,
        expected_sha256: str = "",
    ) -> dict[str, Any]:
        """Apply literal text replacement without requiring a hand-written patch."""
        old_text = str(old_string)
        new_text = str(new_string)
        if not old_text:
            raise ProjectWorkspaceError(
                "old_string_required",
                recommended_action="supply_the_exact_current_text_to_replace",
            )
        if old_text == new_text:
            raise ProjectWorkspaceError(
                "no_change",
                recommended_action="make_new_string_different_from_old_string",
            )
        record, root = self._resolve_operation_root(
            scope=scope,
            workspace_id=workspace_id,
            operation_root=operation_root,
        )
        relative = self._relative_path(path)
        target = self._safe_child(root, relative.as_posix())
        with self._lock:
            if not target.exists() or target.is_symlink() or not target.is_file():
                raise ProjectWorkspaceError("source_missing", path=relative.as_posix())
            current = target.read_bytes()
            self._check_expected_hash(
                current=current,
                expected_sha256=expected_sha256,
                exists=True,
                path=relative.as_posix(),
                read_location=self._read_location(record=record, root=root),
            )
            try:
                original_text = current.decode("utf-8")
            except UnicodeDecodeError:
                raise ProjectWorkspaceError("source_not_utf8", path=relative.as_posix()) from None
            suggested_read = {
                "action": "read",
                "path": relative.as_posix(),
                **self._read_location(record=record, root=root),
            }
            try:
                updated_text, occurrences, matched_by = _apply_literal_edit(
                    original_text, old_text, new_text, replace_all=replace_all)
            except _EditMatchError as exc:
                if exc.reason == "old_string_not_unique":
                    raise ProjectWorkspaceError(
                        "old_string_not_unique",
                        path=relative.as_posix(),
                        occurrence_count=exc.occurrence_count,
                        suggested_read=suggested_read,
                        recommended_action="include_more_surrounding_context_or_set_replace_all_true",
                    ) from None
                raise ProjectWorkspaceError(
                    "old_string_not_found",
                    path=relative.as_posix(),
                    occurrence_count=0,
                    suggested_read=suggested_read,
                    recommended_action="read_the_current_file_and_copy_the_exact_text_to_replace",
                ) from None
            data = updated_text.encode("utf-8")
            changes = file_change_ranges(current, data)
            self._atomic_write(target, data)
        _observe_file_change(path=relative.as_posix(), original=current, updated=data, operation="update")
        return {
            "status": "succeeded",
            "workspace_id": str(record["workspace_id"]),
            "effective_cwd": str(root),
            "path": relative.as_posix(),
            "replacements": occurrences if replace_all else 1,
            **({"matched_by": matched_by} if matched_by != "exact" else {}),
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            **changes,
        }

    def patch(
        self,
        *,
        scope: ProjectWorkspaceScope | None,
        patch_text: str,
        workspace_id: str = "",
        operation_root: str | Path | None = None,
        expected_files: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        text = str(patch_text or "")
        if not text.strip():
            raise ProjectWorkspaceError("patch_required")
        if len(text) > PROJECT_PATCH_MAX_CHARS:
            raise ProjectWorkspaceError(
                "content_too_large",
                max_chars=PROJECT_PATCH_MAX_CHARS,
                actual_chars=len(text),
                recommended_action="split_patch_by_file",
            )
        record, root = self._resolve_operation_root(
            scope=scope,
            workspace_id=workspace_id,
            operation_root=operation_root,
        )
        file_patches = self._parse_model_patch(text)
        with self._lock:
            # Use the same resolved host path identity as mutation preflight:
            # Windows case aliases and alternate separators must not drop CAS.
            expected: dict[Path, str] = {}
            expected_paths: dict[Path, str] = {}
            for key, value in dict(expected_files or {}).items():
                relative = self._relative_path(key)
                target = self._safe_child(root, relative.as_posix())
                digest = str(value or "").strip().lower()
                if target in expected and expected[target] != digest:
                    raise ProjectWorkspaceError(
                        "expected_file_conflict",
                        path=relative.as_posix(),
                        recommended_action="reread_the_file_and_supply_one_revision_or_sha256_per_file",
                    )
                expected[target] = digest
                expected_paths[target] = relative.as_posix()
            prepared, affected = self._prepare_patch(
                root=root,
                file_patches=file_patches,
                expected=expected,
                expected_paths=expected_paths,
                read_location=self._read_location(record=record, root=root),
            )
            for item in prepared:
                item["changes"] = file_change_ranges(affected[item["source_relative"].as_posix()][2], item["updated"])
            self._commit_patch(root=root, prepared=prepared, affected=affected)
        for item in prepared:
            source_path = item["source_relative"].as_posix()
            _observe_file_change(path=item["relative"].as_posix(), original=affected[source_path][2],
                updated=item["updated"], operation=item["operation"],
                source_path=source_path if item["operation"] == "rename" else "")
        return {
            "status": "succeeded",
            "workspace_id": str(record["workspace_id"]),
            "effective_cwd": str(root),
            "files": [
                {
                    "path": item["relative"].as_posix(),
                    "operation": item["operation"],
                    "bytes": len(item["updated"]),
                    "sha256": "" if item["operation"] == "delete" else hashlib.sha256(item["updated"]).hexdigest(),
                    **item["changes"],
                    **({"source_path": item["source_relative"].as_posix()} if item["operation"] == "rename" else {}),
                }
                for item in prepared
            ],
        }

    @staticmethod
    def _read_location(*, record: Mapping[str, Any], root: Path) -> dict[str, str]:
        wid = str(record.get("workspace_id") or "").strip()
        return {"workspace_id": wid} if wid else {"cwd": str(root)}

    @staticmethod
    def _check_expected_hash(
        *,
        current: bytes,
        expected_sha256: str,
        exists: bool,
        path: str = "",
        guard_path: str = "",
        read_location: Mapping[str, str] | None = None,
    ) -> None:
        expected = str(expected_sha256 or "").strip().lower()
        if not expected:
            return
        if not re.fullmatch(r"[a-f0-9]{64}", expected):
            invalid_details: dict[str, Any] = {}
            if path:
                invalid_details["path"] = path
            if guard_path and guard_path != path:
                invalid_details["guard_path"] = guard_path
            raise ProjectWorkspaceError("invalid_expected_sha256", **invalid_details)
        actual = hashlib.sha256(current).hexdigest() if exists else ""
        if actual != expected:
            details: dict[str, Any] = {
                "actual_sha256": actual,
                "recommended_action": "reread_the_file_and_regenerate_the_patch_or_write_with_its_current_revision",
            }
            if path:
                details["path"] = path
                if exists:
                    details["suggested_read"] = {"action": "read", "path": path, **dict(read_location or {})}
            if guard_path and guard_path != path:
                details["guard_path"] = guard_path
            raise ProjectWorkspaceError("base_hash_mismatch", **details)

    @staticmethod
    def _atomic_write(target: Path, data: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.parent.is_symlink():
            raise ProjectWorkspaceError("path_outside_workspace")
        temp = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
        try:
            with temp.open("xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, target)
        except Exception as exc:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            if isinstance(exc, ProjectWorkspaceError):
                raise
            raise ProjectWorkspaceError("write_failed") from exc

    @staticmethod
    def _prune_empty_parents(directory: Path, *, root: Path) -> None:
        current = directory
        while current != root:
            try:
                current.rmdir()
            except OSError:
                return
            current = current.parent

    def _prepare_patch(
        self,
        *,
        root: Path,
        file_patches: list[dict[str, Any]],
        expected: Mapping[Path, str],
        expected_paths: Mapping[Path, str] | None = None,
        read_location: Mapping[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, tuple[Path, bool, bytes]]]:
        prepared: list[dict[str, Any]] = []
        affected: dict[str, tuple[Path, bool, bytes]] = {}
        touched_paths: set[Path] = set()
        for file_index, file_patch in enumerate(file_patches):
            operation = str(file_patch.get("operation") or "update")
            old_relative = self._relative_path(file_patch["old_path"]) if file_patch.get("old_path") else None
            relative = self._relative_path(file_patch["path"])
            source_relative = old_relative or relative
            source = self._safe_child(root, source_relative.as_posix())
            target = self._safe_child(root, relative.as_posix())
            # Compare resolved paths using host path semantics, so spelling,
            # separators, and Windows case aliases cannot target a file twice.
            file_paths = {source, target}
            if touched_paths.intersection(file_paths):
                raise ProjectWorkspaceError("duplicate_patch_target")
            touched_paths.update(file_paths)
            source_exists = source.exists()
            target_exists = target.exists()
            if source_exists and (source.is_symlink() or not source.is_file()):
                raise ProjectWorkspaceError("path_conflict", path=source_relative.as_posix())
            if operation == "create" and target_exists:
                raise ProjectWorkspaceError("path_conflict", path=relative.as_posix())
            if operation in {"update", "delete", "rename"} and not source_exists:
                raise ProjectWorkspaceError("source_missing", path=source_relative.as_posix())
            if operation == "rename" and target_exists:
                raise ProjectWorkspaceError("path_conflict", path=relative.as_posix())
            original = source.read_bytes() if source_exists else b""
            # A rename accepts the source guard or the legacy destination
            # spelling for the original source.  If both are supplied, neither
            # may shadow the other.  Handler revision/path binding stays intact.
            guard_candidates = (source,) if source == target else (source, target)
            for guard_path in guard_candidates:
                if guard_path in expected:
                    self._check_expected_hash(
                        current=original,
                        expected_sha256=expected[guard_path],
                        exists=source_exists,
                        path=source_relative.as_posix(),
                        guard_path=(expected_paths or {}).get(guard_path, ""),
                        read_location=read_location,
                    )
            try:
                original_text = original.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ProjectWorkspaceError("source_not_utf8", path=source_relative.as_posix()) from exc
            if operation == "create":
                updated = str(file_patch.get("content") or "").encode("utf-8")
            elif operation == "delete":
                updated = b""
            else:
                try:
                    updated = self._apply_hunks(
                        original_text,
                        file_patch["hunks"],
                        path=source_relative.as_posix(),
                    ).encode("utf-8")
                except ProjectWorkspaceError as exc:
                    if exc.reason == "hunk_not_applicable":
                        if isinstance(exc.details.get("suggested_read"), dict) and read_location:
                            exc.details["suggested_read"] = {
                                **exc.details["suggested_read"],
                                **dict(read_location),
                            }
                        remaining_files = len(file_patches) - 1 - file_index
                        if remaining_files > 0:
                            exc.details["remaining_files_unchecked"] = remaining_files
                        if remaining_files > 0 or exc.details.get("remaining_hunks_unchecked"):
                            action = str(exc.details.get("recommended_action") or "").strip()
                            suffix = "later_hunks_or_files_were_not_checked_consider_splitting_into_a_smaller_patch"
                            exc.details["recommended_action"] = f"{action}; {suffix}" if action else suffix
                    raise
            for item_path, item_relative in ((source, source_relative), (target, relative)):
                key = item_relative.as_posix()
                if key not in affected:
                    affected[key] = (
                        item_path,
                        item_path.exists(),
                        item_path.read_bytes() if item_path.is_file() else b"",
                    )
            prepared.append(
                {
                    "operation": operation,
                    "source": source,
                    "target": target,
                    "source_relative": source_relative,
                    "relative": relative,
                    "updated": updated,
                }
            )
        unused = expected.keys() - touched_paths
        if unused:
            raise ProjectWorkspaceError(
                "expected_file_not_in_patch",
                paths=sorted(path.relative_to(root).as_posix() for path in unused),
                recommended_action="use_expected_files_keys_for_the_original_paths_in_this_patch",
            )
        return prepared, affected

    def _commit_patch(
        self,
        *,
        root: Path,
        prepared: list[dict[str, Any]],
        affected: dict[str, tuple[Path, bool, bytes]],
    ) -> None:
        mutated: list[str] = []
        try:
            for item in prepared:
                if item["operation"] != "delete":
                    self._atomic_write(item["target"], item["updated"])
                    mutated.append(item["relative"].as_posix())
                if item["operation"] in {"delete", "rename"}:
                    item["source"].unlink()
                    mutated.append(item["source_relative"].as_posix())
        except Exception as exc:
            rollback_failed: list[str] = []
            for key in reversed(tuple(dict.fromkeys(mutated))):
                path, existed, original = affected[key]
                try:
                    if existed:
                        self._atomic_write(path, original)
                    elif path.exists() or path.is_symlink():
                        path.unlink()
                        self._prune_empty_parents(path.parent, root=root)
                except Exception:
                    rollback_failed.append(key)
            if rollback_failed:
                original_reason = exc.reason if isinstance(exc, ProjectWorkspaceError) else "write_failed"
                raise ProjectWorkspaceError(
                    "rollback_failed",
                    original_reason=original_reason,
                    failed_paths=rollback_failed,
                ) from exc
            if isinstance(exc, ProjectWorkspaceError):
                raise
            raise ProjectWorkspaceError("write_failed") from exc
