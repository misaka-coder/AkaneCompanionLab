"""Project-relative listing, bounded text search, reads, and content fingerprints."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable

import regex as regex_engine

from .contracts import ProjectWorkspaceError, ProjectWorkspaceScope
from .search_candidates import candidate_files

PROJECT_INSPECT_MAX_TEXT_BYTES = 64 * 1024 * 1024

PROJECT_INSPECT_MAX_ENTRIES = 20_000

PROJECT_INSPECT_MAX_FILES = 5_000

PROJECT_INSPECT_MAX_SCAN_BYTES = 64 * 1024 * 1024

PROJECT_INSPECT_MAX_MATCHES = 20_000

PROJECT_INSPECT_SEARCH_PREVIEW_CHARS = 800

PROJECT_INSPECT_SEARCH_TIMEOUT_SECONDS = 8.0

_INSPECTION_SKIPPED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".bzr",
        ".jj",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".next",
        "coverage",
        "dist",
        "build",
        "target",
    }
)


class ProjectInspectionMixin:
    def inspect_list(
        self,
        *,
        scope: ProjectWorkspaceScope | None,
        workspace_id: str = "",
        operation_root: str | Path | None = None,
        path: str = ".",
        pattern: str = "*",
        max_depth: int = 2,
        include_hidden: bool = False,
    ) -> dict[str, Any]:
        """List project-relative entries without creating another filesystem authority."""
        record, root = self._resolve_operation_root(
            scope=scope,
            workspace_id=workspace_id,
            operation_root=operation_root,
        )
        base_relative, base = self._inspection_target(root, path, allow_root=True)
        if not base.is_dir() or base.is_symlink():
            raise ProjectWorkspaceError("not_a_directory", path=base_relative)
        clean_pattern = str(pattern or "*").strip() or "*"
        depth_limit = max(0, min(20, int(max_depth)))
        entries: list[dict[str, Any]] = []
        scan_complete = True
        visited_entries = 0
        pruned_directories = 0
        stack: list[tuple[Path, int]] = [(base, 0)]
        while stack:
            directory, depth = stack.pop()
            try:
                children = sorted(directory.iterdir(), key=lambda item: item.name.casefold(), reverse=True)
            except OSError as exc:
                raise ProjectWorkspaceError("read_failed", path=self._project_relative(root, directory)) from exc
            for child in children:
                visited_entries += 1
                if visited_entries > PROJECT_INSPECT_MAX_ENTRIES:
                    scan_complete = False
                    stack.clear()
                    break
                name = child.name
                if not include_hidden and name.startswith("."):
                    continue
                relative = self._project_relative(root, child)
                is_link = child.is_symlink()
                try:
                    is_dir = child.is_dir() if not is_link else False
                    is_file = child.is_file() if not is_link else False
                    stat = child.stat(follow_symlinks=False)
                except OSError:
                    continue
                kind = "symlink" if is_link else "directory" if is_dir else "file" if is_file else "other"
                if self._inspection_pattern_matches(relative, name, clean_pattern):
                    entries.append(
                        {
                            "path": relative + ("/" if is_dir else ""),
                            "kind": kind,
                            "bytes": int(stat.st_size) if is_file else 0,
                            "modified_ns": int(stat.st_mtime_ns),
                        }
                    )
                if is_dir and depth < depth_limit and name in _INSPECTION_SKIPPED_DIRECTORIES:
                    pruned_directories += 1
                if is_dir and depth < depth_limit and name not in _INSPECTION_SKIPPED_DIRECTORIES:
                    stack.append((child, depth + 1))
        entries.sort(key=lambda item: str(item["path"]).casefold())
        fingerprint = self._inspection_fingerprint(
            {"entries": entries, "scan_complete": scan_complete, "base": base_relative}
        )
        return {
            "workspace_id": str(record["workspace_id"]),
            "effective_cwd": str(root),
            "path": base_relative,
            "pattern": clean_pattern,
            "max_depth": depth_limit,
            "include_hidden": bool(include_hidden),
            "entries": entries,
            "scan_complete": scan_complete,
            "visited_entries": visited_entries,
            "pruned_directories": pruned_directories,
            "fingerprint": fingerprint,
        }

    def inspect_search(
        self,
        *,
        scope: ProjectWorkspaceScope | None,
        workspace_id: str = "",
        operation_root: str | Path | None = None,
        path: str = ".",
        query: str,
        include: str = "*",
        regex: bool = False,
        case_sensitive: bool = True,
        include_hidden: bool = False,
        result_mode: str = "lines",
        context_lines: int = 0,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Search UTF-8 project files and return stable, line-addressable matches."""
        record, root = self._resolve_operation_root(
            scope=scope,
            workspace_id=workspace_id,
            operation_root=operation_root,
        )
        base_relative, base = self._inspection_target(root, path, allow_root=True)
        clean_query = str(query or "")
        if not clean_query:
            raise ProjectWorkspaceError("query_required")
        if result_mode not in {"lines", "files", "count"}:
            raise ProjectWorkspaceError("invalid_search_options")
        if type(context_lines) is not int or not 0 <= context_lines <= 10:
            raise ProjectWorkspaceError("invalid_search_context_lines")
        clean_include = str(include or "*").strip() or "*"
        literal = not regex and case_sensitive
        flags = 0 if case_sensitive else regex_engine.IGNORECASE
        try:
            expression = None if literal else regex_engine.compile(clean_query if regex else regex_engine.escape(clean_query), flags)
        except regex_engine.error as exc:
            raise ProjectWorkspaceError("invalid_regex", detail=str(exc)) from exc

        matches: list[dict[str, Any]] = []
        scanned_files = 0
        visited_files = 0
        scanned_bytes = 0
        skipped_binary = 0
        skipped_too_large = 0
        scan_complete = True
        stop = False
        deadline = time.monotonic() + PROJECT_INSPECT_SEARCH_TIMEOUT_SECONDS
        next_cancel_check = 0.0

        def check_budget(**details: Any) -> None:
            nonlocal next_cancel_check
            now = time.monotonic()
            if cancel_requested is not None and now >= next_cancel_check:
                if cancel_requested():
                    raise ProjectWorkspaceError("search_cancelled")
                # The host callback may read the Jobs store. Do not query it
                # once per entry in a large directory or per source line.
                next_cancel_check = now + 0.05
            if now >= deadline:
                raise ProjectWorkspaceError("search_timeout", **details)

        candidate_diagnostics: dict[str, Any] = {}
        traversal_diagnostics = {"skipped_directory_cycles": 0, "skipped_traversal_errors": 0}
        files = candidate_files(
            self._inspection_files(base, include_hidden=include_hidden, check_budget=check_budget,
                                   diagnostics=traversal_diagnostics),
            root=root, query=clean_query, literal=literal,
            accepts=lambda item: self._inspection_pattern_matches(self._project_relative(root, item), item.name, clean_include),
            max_files=PROJECT_INSPECT_MAX_FILES, max_text_bytes=PROJECT_INSPECT_MAX_TEXT_BYTES,
            remaining_bytes=lambda: PROJECT_INSPECT_MAX_SCAN_BYTES - scanned_bytes,
            deadline=deadline, diagnostics=candidate_diagnostics,
            check_budget=check_budget if cancel_requested is not None else None,
        )
        for file_path, size, needs_read in files:
            check_budget()
            visited_files += 1
            if visited_files > PROJECT_INSPECT_MAX_FILES:
                scan_complete = False
                break
            relative = self._project_relative(root, file_path)
            if not self._inspection_pattern_matches(relative, file_path.name, clean_include):
                continue
            if size is None:
                continue
            if size > PROJECT_INSPECT_MAX_TEXT_BYTES:
                skipped_too_large += 1
                scan_complete = False
                continue
            if scanned_bytes + size > PROJECT_INSPECT_MAX_SCAN_BYTES:
                scan_complete = False
                break
            if not needs_read:
                scanned_files += 1
                scanned_bytes += size
                continue
            try:
                raw = file_path.read_bytes()
                if len(raw) > PROJECT_INSPECT_MAX_TEXT_BYTES or scanned_bytes + len(raw) > PROJECT_INSPECT_MAX_SCAN_BYTES:
                    skipped_too_large += 1
                    scan_complete = False
                    continue
                if self._inspection_bytes_are_binary(raw):
                    skipped_binary += 1
                    continue
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                skipped_binary += 1
                continue
            except OSError:
                scan_complete = False
                continue
            scanned_files += 1
            scanned_bytes += len(raw)
            if literal and clean_query not in text:
                continue
            source_lines = text.splitlines()
            file_count = 0
            for line_number, line in enumerate(source_lines, start=1):
                check_budget(path=relative, line=line_number)
                try:
                    if literal:
                        match_start = line.find(clean_query)
                    else:
                        found = expression.search(line, timeout=0.05)
                        match_start = found.start() if found is not None else -1
                except TimeoutError as exc:
                    raise ProjectWorkspaceError(
                        "search_timeout",
                        path=relative,
                        line=line_number,
                    ) from exc
                if match_start < 0:
                    continue
                file_count += 1
                if result_mode == "files":
                    matches.append({"path": relative})
                    break
                if result_mode == "count":
                    continue
                preview_truncated = len(line) > PROJECT_INSPECT_SEARCH_PREVIEW_CHARS
                preview_start = 0
                if preview_truncated:
                    preview_start = max(0, match_start - PROJECT_INSPECT_SEARCH_PREVIEW_CHARS // 4)
                    preview_start = min(preview_start, len(line) - PROJECT_INSPECT_SEARCH_PREVIEW_CHARS)
                preview_end = min(len(line), preview_start + PROJECT_INSPECT_SEARCH_PREVIEW_CHARS)
                preview = line[preview_start:preview_end]
                matches.append(
                    {
                        "path": relative,
                        "line": line_number,
                        "column": match_start + 1,
                        "text": preview,
                        "preview_truncated": preview_truncated,
                        "preview_start_column": preview_start + 1,
                        "preview_end_column": preview_end,
                        "line_chars": len(line),
                        **({"context": [{"line": index + 1, "text": source_lines[index][:PROJECT_INSPECT_SEARCH_PREVIEW_CHARS],
                            "preview_truncated": len(source_lines[index]) > PROJECT_INSPECT_SEARCH_PREVIEW_CHARS}
                            for index in range(max(0, line_number - 1 - context_lines), min(len(source_lines), line_number + context_lines))
                            if index != line_number - 1]} if context_lines else {}),
                    }
                )
                if len(matches) >= PROJECT_INSPECT_MAX_MATCHES:
                    scan_complete = False
                    stop = True
                    break
            if result_mode == "count" and file_count:
                matches.append({"path": relative, "matching_lines": file_count})
            if stop:
                break
        scan_complete = scan_complete and not any(traversal_diagnostics.values())
        fingerprint = self._inspection_fingerprint(
            {
                "matches": matches,
                "scan_complete": scan_complete,
                "scanned_files": scanned_files,
                "scanned_bytes": scanned_bytes,
                "visited_files": visited_files,
            }
        )
        return {
            "workspace_id": str(record["workspace_id"]),
            "effective_cwd": str(root),
            "path": base_relative,
            "query": clean_query,
            "include": clean_include,
            "regex": bool(regex),
            "case_sensitive": bool(case_sensitive),
            "include_hidden": bool(include_hidden),
            "search_backend": "python_literal" if literal else "python_regex",
            **candidate_diagnostics,
            **traversal_diagnostics,
            "result_mode": result_mode,
            "context_lines": context_lines,
            "respects_ignore_files": False,
            "matches": matches,
            "scan_complete": scan_complete,
            "scanned_files": scanned_files,
            "visited_files": visited_files,
            "scanned_bytes": scanned_bytes,
            "skipped_binary": skipped_binary,
            "skipped_too_large": skipped_too_large,
            "fingerprint": fingerprint,
        }

    def inspect_read(
        self,
        *,
        scope: ProjectWorkspaceScope | None,
        workspace_id: str = "",
        operation_root: str | Path | None = None,
        path: str,
    ) -> dict[str, Any]:
        """Read one UTF-8 source as logical lines and expose a content fingerprint."""
        record, root = self._resolve_operation_root(
            scope=scope,
            workspace_id=workspace_id,
            operation_root=operation_root,
        )
        relative, target = self._inspection_target(root, path, allow_root=False)
        if target.is_symlink() or not target.is_file():
            raise ProjectWorkspaceError("source_missing", path=relative)
        try:
            size = target.stat().st_size
            if size > PROJECT_INSPECT_MAX_TEXT_BYTES:
                raise ProjectWorkspaceError(
                    "file_too_large",
                    path=relative,
                    bytes=size,
                    max_bytes=PROJECT_INSPECT_MAX_TEXT_BYTES,
                )
            raw = target.read_bytes()
            if len(raw) > PROJECT_INSPECT_MAX_TEXT_BYTES:
                raise ProjectWorkspaceError(
                    "file_too_large",
                    path=relative,
                    bytes=len(raw),
                    max_bytes=PROJECT_INSPECT_MAX_TEXT_BYTES,
                )
            if self._inspection_bytes_are_binary(raw):
                raise ProjectWorkspaceError("source_not_text", path=relative)
            text = raw.decode("utf-8")
        except ProjectWorkspaceError:
            raise
        except UnicodeDecodeError as exc:
            raise ProjectWorkspaceError("source_not_utf8", path=relative) from exc
        except OSError as exc:
            raise ProjectWorkspaceError("read_failed", path=relative) from exc
        return {
            "workspace_id": str(record["workspace_id"]),
            "effective_cwd": str(root),
            "path": relative,
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "lines": text.splitlines(),
        }

    @staticmethod
    def _project_relative(root: Path, target: Path) -> str:
        return target.relative_to(root).as_posix()

    @staticmethod
    def _inspection_pattern_matches(relative: str, name: str, pattern: str) -> bool:
        """Match basename globs at any depth, or whole root-relative paths.

        fnmatch is suitable for one segment; across a path its '*' also
        consumes '/', while '**/' incorrectly requires an extra directory.
        Only a whole '**' segment may consume zero or more directories here.
        """
        pattern = pattern.replace("\\", "/")
        if "/" not in pattern:
            return fnmatch.fnmatchcase(name, pattern)
        while pattern.startswith("./"):
            pattern = pattern[2:]
        selectors = pattern.lstrip("/").split("/")
        parts = relative.split("/")

        @lru_cache(maxsize=None)
        def matches(path_index: int, pattern_index: int) -> bool:
            if pattern_index == len(selectors):
                return path_index == len(parts)
            selector = selectors[pattern_index]
            if selector == "**":
                return matches(path_index, pattern_index + 1) or (
                    path_index < len(parts) and matches(path_index + 1, pattern_index)
                )
            return (
                path_index < len(parts)
                and fnmatch.fnmatchcase(parts[path_index], selector)
                and matches(path_index + 1, pattern_index + 1)
            )

        return matches(0, 0)

    def _inspection_files(
        self, base: Path, *, include_hidden: bool, check_budget: Callable[[], None],
        diagnostics: dict[str, int],
    ) -> Iterable[Path]:
        # next(files) may traverse arbitrarily many directories without yielding
        # a file. Keep enumeration inside the caller's search budget too.
        def sort_key(entry: os.DirEntry) -> str:
            check_budget()
            return entry.name.casefold()

        check_budget()
        if base.is_symlink():
            return
        if base.is_file():
            check_budget()
            yield base
            return
        if not base.is_dir():
            return
        # Only prune identities already on this branch. A global visited set
        # would silently lose distinct, legitimate junction aliases to a target.
        stack: list[tuple[Path, frozenset]] = [(base, frozenset())]
        while stack:
            check_budget()
            directory, ancestors = stack.pop()
            try:
                metadata = directory.stat()
                identity = ((metadata.st_dev, metadata.st_ino) if metadata.st_ino
                            else os.path.normcase(str(directory.resolve())))
            except OSError:
                diagnostics["skipped_traversal_errors"] += 1
                continue
            check_budget()
            if identity in ancestors:
                diagnostics["skipped_directory_cycles"] += 1
                continue
            branch = ancestors | {identity}
            try:
                entries = os.scandir(directory)
            except OSError:
                diagnostics["skipped_traversal_errors"] += 1
                continue
            with entries:
                children = []
                while True:
                    check_budget()
                    try:
                        entry = next(entries)
                    except StopIteration:
                        break
                    except OSError:
                        diagnostics["skipped_traversal_errors"] += 1
                        break
                    children.append(entry)
                check_budget()
                children.sort(key=sort_key, reverse=True)
            check_budget()
            directories: list[Path] = []
            for child in children:
                check_budget()
                if not include_hidden and child.name.startswith("."):
                    continue
                try:
                    if child.is_symlink():
                        continue
                    if child.is_file():
                        yield Path(child.path)
                    elif child.is_dir() and child.name not in _INSPECTION_SKIPPED_DIRECTORIES:
                        directories.append(Path(child.path))
                except OSError:
                    diagnostics["skipped_traversal_errors"] += 1
                    continue
            stack.extend((directory, branch) for directory in directories)
        check_budget()

    @staticmethod
    def _inspection_fingerprint(value: Any) -> str:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _inspection_bytes_are_binary(value: bytes) -> bool:
        sample = value[:4096]
        if b"\x00" in sample:
            return True
        if not sample:
            return False
        control = sum(1 for item in sample if item < 9 or 13 < item < 32)
        return control / len(sample) > 0.3
