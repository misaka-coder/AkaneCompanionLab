from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from ...store import MemoryStore

from .storage import AttachmentStorageMixin
from ..reading.attachment_sections import AttachmentSectionsMixin
from ..reading.attachment_text import AttachmentTextReadingMixin
from ..reading.attachment_documents import AttachmentDocumentReadingMixin
from ..reading.section_selection import AttachmentSectionSelectionMixin
from ..reading.attachment_paging import AttachmentSectionPagingMixin
from ..reading.attachment_cache import AttachmentSectionCache
from ..context.attachments import AttachmentContextMixin
from ..context.focus import AttachmentFocusRenderingMixin
from ..context.attachment_cards import AttachmentCardRenderingMixin
from ..context.attachment_followups import AttachmentFollowupsMixin
from ..context.labels import AttachmentLabelsMixin
from .lifecycle import AttachmentLifecycleMixin
from .inspection import AttachmentWorkspaceMixin
from .cleanup import AttachmentCleanupMixin
from .selection import AttachmentMatchingMixin
from .targets import AttachmentTargetSelectionMixin
from ..references.attachment_images import AttachmentImagesMixin


class AttachmentInboxService(
    AttachmentSectionPagingMixin,
    AttachmentStorageMixin,
    AttachmentSectionsMixin,
    AttachmentTextReadingMixin,
    AttachmentDocumentReadingMixin,
    AttachmentSectionSelectionMixin,
    AttachmentContextMixin,
    AttachmentFocusRenderingMixin,
    AttachmentCardRenderingMixin,
    AttachmentFollowupsMixin,
    AttachmentLabelsMixin,
    AttachmentLifecycleMixin,
    AttachmentWorkspaceMixin,
    AttachmentCleanupMixin,
    AttachmentMatchingMixin,
    AttachmentTargetSelectionMixin,
    AttachmentImagesMixin,
):
    """Session-scoped material workspace for user-provided files.

    Items here are short-lived source materials from clients such as QQ,
    desktop pet drag/drop, or URL imports. They are not gifts, character
    resources, generated outputs, or long-term memory.
    """

    def __init__(
        self,
        *,
        store: MemoryStore,
        base_dir: Path | None = None,
        legacy_base_dirs: list[Path] | tuple[Path, ...] | None = None,
        workspace_uri_resolver: Callable[[str], Path | None] | None = None,
        material_trace_recorder: Callable[..., Any] | None = None,
    ) -> None:
        self.store = store
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self.legacy_base_dirs = [
            Path(item) for item in list(legacy_base_dirs or []) if self.base_dir is None or Path(item) != self.base_dir
        ]
        self.workspace_uri_resolver = workspace_uri_resolver
        self.material_trace_recorder = material_trace_recorder
        self._material_timeline_healthy = callable(material_trace_recorder)
        self._section_cache = AttachmentSectionCache()
