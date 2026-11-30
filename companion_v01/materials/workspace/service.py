"""Workspace file service; stable entry point for tools and engine services."""

from __future__ import annotations

from pathlib import Path

from ...store import MemoryStore
from ..reading.workspace import WorkspaceReadingMixin
from ..reading.workspace_documents import WorkspaceDocumentReadersMixin
from ..reading.workspace_paging import WorkspaceFilePagingMixin
from ..reading.workspace_source import WorkspacePageSourceMixin
from ..reading.workspace_cache import WorkspaceReadCache
from .focus import WorkspaceFocusMixin
from ..context.workspace import WorkspaceContextMixin
from .paths import WorkspacePathsMixin
from .traversal import WorkspaceTraversalMixin
from .listing import WorkspaceListingMixin
from .listing_paging import WorkspaceListingPagingMixin
from .targets import WorkspaceTargetsMixin


def default_workspace_root() -> Path:
    desktop = Path.home() / "Desktop"
    parent = desktop if desktop.exists() else Path.home()
    return parent / "Akane Workspace"


class WorkspaceFileService(
    WorkspacePathsMixin,
    WorkspaceTraversalMixin,
    WorkspaceListingMixin,
    WorkspaceListingPagingMixin,
    WorkspaceTargetsMixin,
    WorkspaceReadingMixin,
    WorkspaceDocumentReadersMixin,
    WorkspaceFilePagingMixin,
    WorkspacePageSourceMixin,
    WorkspaceFocusMixin,
    WorkspaceContextMixin,
):
    def __init__(
        self,
        *,
        root_dir: str | Path | None,
        store: MemoryStore,
        max_read_bytes: int = 64 * 1024 * 1024,
    ) -> None:
        configured_root = str(root_dir or "").strip()
        root = Path(configured_root).expanduser() if configured_root else default_workspace_root()
        self.root_dir = root.resolve()
        self.uses_default_root = not bool(configured_root)
        self.store = store
        self.max_read_bytes = max(1024, int(max_read_bytes or 0))
        self._read_cache = WorkspaceReadCache()
        self.ensure_layout()
