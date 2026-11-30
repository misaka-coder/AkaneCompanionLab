"""One Skill registry owns request-time discovery, caches, mounts and reload state."""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Callable, Iterable

from companion_v01.skills.contracts import (
    SKILL_BUNDLED_MOUNT,
    SKILL_FILE_NAME,
    SKILL_MANAGED_MOUNT,
    ContributedSkillRoot,
    SkillEntry,
    SkillError,
    SkillSnapshot,
)
from companion_v01.skills.packages import _entry_from_dir
from companion_v01.skills.parsing import _ParsedSkillMarkdown

from .catalog import SkillCatalogMixin
from .publishing import SkillPublishingMixin
from .reading import SkillReadingMixin


class SkillRegistry(SkillCatalogMixin, SkillReadingMixin, SkillPublishingMixin):
    """Deterministic request-time discovery with last-good reload semantics."""

    def __init__(
        self,
        *,
        bundled_root: str | Path,
        managed_root: str | Path,
        execution_workspace_root: str | Path,
        contributed_roots_provider: Callable[[], Iterable[ContributedSkillRoot]] | None = None,
    ) -> None:
        self.bundled_root = Path(bundled_root).resolve(strict=False)
        self.managed_root = Path(managed_root).resolve(strict=False)
        self.execution_workspace_root = Path(execution_workspace_root).resolve(strict=False)
        self._contributed_roots_provider = contributed_roots_provider
        self.managed_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._last_good: dict[tuple[str, str], SkillEntry] = {}
        self._markdown_cache: dict[Path, _ParsedSkillMarkdown] = {}

    def mount_paths(self) -> dict[str, Path]:
        paths = {SKILL_MANAGED_MOUNT: self.managed_root}
        if self.bundled_root.is_dir():
            paths[SKILL_BUNDLED_MOUNT] = self.bundled_root
        for contribution in self._contributed_roots():
            paths[contribution.mount_name] = contribution.root
        return paths

    def _contributed_roots(self, *, diagnostics: list[dict[str, str]] | None = None) -> tuple[ContributedSkillRoot, ...]:
        if self._contributed_roots_provider is None:
            return ()
        try:
            roots = tuple(self._contributed_roots_provider())
        except Exception:
            # Keep the failure local to this discovery. Never retain partial or
            # previous contributions, or expose provider exception details.
            if diagnostics is not None:
                diagnostics.append(
                    {
                        "name": "",
                        "source": "plugin",
                        "reason": "skill_contribution_source_failed",
                        "fallback": "ignored",
                    }
                )
            return ()
        return tuple(
            item
            for item in roots
            if isinstance(item, ContributedSkillRoot) and item.source.startswith("plugin:") and item.mount_name
        )

    @staticmethod
    def _child_dirs(root: Path) -> list[Path]:
        if not root.is_dir():
            return []
        try:
            return sorted(
                (item for item in root.iterdir() if item.is_dir() and not item.name.startswith(".")),
                key=lambda item: item.name.casefold(),
            )
        except OSError:
            return []

    def snapshot(self) -> SkillSnapshot:
        with self._lock:
            discovered: dict[tuple[str, str], SkillEntry] = {}
            diagnostics: list[dict[str, str]] = []
            seen_markdown_paths: set[Path] = set()
            for source, root in (("bundled", self.bundled_root), ("managed", self.managed_root)):
                for child in self._child_dirs(root):
                    key = (source, child.name)
                    seen_markdown_paths.add(child / SKILL_FILE_NAME)
                    try:
                        entry = _entry_from_dir(child, source=source, markdown_cache=self._markdown_cache)
                    except SkillError as exc:
                        previous = self._last_good.get(key)
                        if previous is not None:
                            discovered[key] = previous
                        diagnostics.append(
                            {
                                "name": child.name,
                                "source": source,
                                "reason": exc.reason,
                                "fallback": "last_good" if previous is not None else "ignored",
                            }
                        )
                        continue
                    discovered[key] = entry
            for contribution in self._contributed_roots(diagnostics=diagnostics):
                key = (contribution.source, contribution.root.name)
                seen_markdown_paths.add(contribution.root / SKILL_FILE_NAME)
                try:
                    entry = _entry_from_dir(
                        contribution.root,
                        source=contribution.source,
                        mount_name=contribution.mount_name,
                        execution_prefix="",
                        markdown_cache=self._markdown_cache,
                    )
                except SkillError as exc:
                    previous = self._last_good.get(key)
                    if previous is not None:
                        discovered[key] = previous
                    diagnostics.append(
                        {
                            "name": contribution.root.name,
                            "source": contribution.source,
                            "reason": exc.reason,
                            "fallback": "last_good" if previous is not None else "ignored",
                        }
                    )
                    continue
                discovered[key] = entry
            self._last_good = discovered
            # Reuse parsing only: paths, permissions and package contents are
            # checked on every discovery, including when the bytes are unchanged.
            self._markdown_cache = {
                path: parsed for path, parsed in self._markdown_cache.items() if path in seen_markdown_paths
            }
            merged: dict[str, SkillEntry] = {}
            bundled_names = {entry.name for key, entry in discovered.items() if key[0] == "bundled"}
            for key, entry in discovered.items():
                if key[0] == "bundled":
                    merged[entry.name] = entry
            for key, entry in discovered.items():
                if key[0].startswith("plugin:"):
                    merged[entry.name] = entry
            for key, entry in discovered.items():
                if key[0] == "managed":
                    if entry.name in bundled_names:
                        diagnostics.append(
                            {
                                "name": entry.name,
                                "source": "managed",
                                "reason": "bundled_skill_name_reserved",
                                "fallback": "ignored",
                            }
                        )
                        continue
                    merged[entry.name] = entry
            entries = tuple(sorted(merged.values(), key=lambda item: item.name.casefold()))
            catalog_material = json.dumps(
                [(entry.name, entry.description, entry.source, entry.required_tools) for entry in entries],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            revision = hashlib.sha256(catalog_material.encode("utf-8")).hexdigest()[:16]
            return SkillSnapshot(entries=entries, catalog_revision=revision, diagnostics=tuple(diagnostics))
