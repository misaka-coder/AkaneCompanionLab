"""Optional ripgrep byte prefilter; Python remains the source/line authority.

[关系说明] docs/source_operations.md#search
"""
from __future__ import annotations

from contextlib import ExitStack
from itertools import islice
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
from typing import Callable, Iterable, Iterator

from .contracts import ProjectWorkspaceError


def _ignore_pattern(path: str) -> str:
    return "".join("\\" + char if char in "\\[]{}*? !#" else char for char in path)


def _manifest(names: list[str]) -> str:
    # A short argv avoids expensive Windows CreateProcess calls with thousands
    # of paths. Explicit --ignore-file still applies with --no-ignore; only our
    # chosen files and their ancestors are unignored, never user ignore rules.
    directories = set()
    for name in names:
        parts = name.split("/")
        directories.update("/".join(parts[:index]) for index in range(1, len(parts)))
    return "\n".join(["*", *("!/" + _ignore_pattern(name) + "/" for name in sorted(directories)),
                      *("!/" + _ignore_pattern(name) for name in names)]) + "\n"


def _rg_traversable_directory(directory: Path, known: dict[Path, bool]) -> bool:
    """rg does not follow links/reparse directories below its working root."""
    pending = []
    current = directory
    while current not in known:
        pending.append(current)
        if current.parent == current:
            known[current] = False
            break
        current = current.parent
    traversable = known[current]
    for current in reversed(pending):
        if traversable:
            try:
                metadata = current.lstat()
                traversable = not (stat.S_ISLNK(metadata.st_mode) or
                    getattr(metadata, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
            except OSError:
                traversable = False
        known[current] = traversable
    return traversable


def candidate_files(
    files: Iterable[Path], *, root: Path, query: str, literal: bool,
    accepts: Callable[[Path], bool], max_files: int, max_text_bytes: int,
    remaining_bytes: Callable[[], int], deadline: float, diagnostics: dict,
    check_budget: Callable[[], None] | None = None,
) -> Iterator[tuple[Path, int | None, bool]]:
    """Yield ordered metadata and whether the existing reader must inspect it.

    rg searches *raw bytes*, not decoded text. Besides the literal query, it
    selects every non-ASCII byte and every control byte that could affect our
    binary/splitlines rules. A non-selected file is therefore valid ASCII text
    without a match; its bytes need not be opened or decoded again by Python.
    All other files still pass through the existing UTF-8/binary/line checks.
    """
    executable = shutil.which("rg") if literal else None
    diagnostics.update(candidate_backend="rg" if executable else "python")
    if not executable:
        diagnostics["candidate_fallback_reason"] = "rg_unavailable" if literal else "regex_compatibility"
    pattern = ""
    if executable:
        try:
            pattern = "(?:" + "".join(f"\\x{byte:02x}" for byte in query.encode("utf-8")) + r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\xff])"
        except UnicodeError:
            diagnostics.update(candidate_backend="python", candidate_fallback_reason="rg_query_unsupported")
            executable = None
    iterator = iter(enumerate(islice(files, max_files + 1), start=1))
    # The working root itself is already opened by rg; only descendants need
    # traversal checks. Cache directories once per call, not across searches.
    traversable_directories = {root: True}
    while True:
        batch: list[tuple[Path, int | None]] = []
        eligible: list[str] = []
        budget = remaining_bytes()
        while len(batch) <= max_files:
            if check_budget is not None:
                check_budget()
            if time.monotonic() >= deadline:
                raise ProjectWorkspaceError("search_timeout")
            try:
                ordinal, path = next(iterator)
            except StopIteration:
                break
            try:
                size = path.stat().st_size if ordinal <= max_files and accepts(path) else None
            except OSError:
                size = None
            name = path.relative_to(root).as_posix()
            searchable = size is not None and size <= max_text_bytes and size <= budget
            batch.append((path, size))
            if searchable:
                unsupported_name = "\\" in name or any(ord(char) < 32 for char in name)
                if executable and (unsupported_name or _rg_traversable_directory(path.parent, traversable_directories)):
                    eligible.append(name)
                budget -= size
            # Let the owner apply its exact budget boundary before more I/O.
            if size is not None and size <= max_text_bytes and not searchable:
                break
        if not batch:
            break
        candidates: set[str] | None = None
        if executable and any("\\" in name or any(ord(char) < 32 for char in name) for name in eligible):
            # Gitignore manifests cannot express newline filenames, and a
            # literal POSIX backslash must not become a Windows separator.
            diagnostics.update(candidate_backend="python", candidate_fallback_reason="rg_path_unsupported")
            executable = None
        if executable and eligible:
            process = None
            with ExitStack() as cleanup:
                try:
                    try:
                        temporary = cleanup.enter_context(tempfile.TemporaryDirectory(prefix="akane-search-"))
                        manifest = Path(temporary) / "selected.ignore"
                        manifest.write_text(_manifest(eligible), encoding="utf-8")
                        command = [executable, "--no-config", "--no-ignore", "--hidden", "--text", "--multiline",
                                   "--no-unicode", "--encoding", "none", "--files-with-matches", "--null",
                                   "--path-separator", "/",
                                   "--ignore-file", str(manifest), "--regexp", pattern, "--", "."]
                        process = subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    except (OSError, UnicodeError):
                        diagnostics.update(candidate_backend="python", candidate_fallback_reason="rg_launch_or_output_failed")
                        executable = None
                    if process is not None:
                        while True:
                            # Keep callbacks outside filesystem/process exception
                            # fallbacks: a broken cancellation source is not a miss.
                            if check_budget is not None:
                                check_budget()
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise ProjectWorkspaceError("search_timeout")
                            try:
                                output, _ = process.communicate(timeout=min(0.05, remaining) if check_budget else remaining)
                                break
                            except subprocess.TimeoutExpired as exc:
                                if check_budget is None:
                                    raise ProjectWorkspaceError("search_timeout") from exc
                            except OSError:
                                diagnostics.update(candidate_backend="python", candidate_fallback_reason="rg_launch_or_output_failed")
                                executable = None
                                break
                        if executable:
                            if check_budget is not None:
                                check_budget()
                            if process.returncode not in (0, 1):
                                diagnostics.update(candidate_backend="python", candidate_fallback_reason="rg_failed",
                                                   candidate_exit_code=process.returncode)
                                executable = None
                            else:
                                try:
                                    candidates = {name.removeprefix("./") for name in output.decode("utf-8").split("\0") if name}
                                except UnicodeError:
                                    diagnostics.update(candidate_backend="python", candidate_fallback_reason="rg_launch_or_output_failed")
                                    executable = None
                finally:
                    if process is not None:
                        if process.poll() is None:
                            process.kill()
                        process.communicate()
        eligible_set = set(eligible)
        for path, size in batch:
            name = path.relative_to(root).as_posix()
            yield path, size, candidates is None or name not in eligible_set or name in candidates
