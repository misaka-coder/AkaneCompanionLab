"""Compose material storage, registration, reading and delivery preparation."""

from __future__ import annotations
from pathlib import Path
from typing import Any, Callable
from companion_v01.store import MemoryStore
from companion_v01.materials.inbox.service import AttachmentInboxService
from companion_v01.materials.generated.registration import GeneratedFileRegistrationMixin
from companion_v01.materials.generated.storage import GeneratedFileStorageMixin
from companion_v01.materials.references.files import GeneratedFileReferenceMixin
from companion_v01.materials.reading.generated import GeneratedFileReadingMixin
from companion_v01.materials.generated.management import GeneratedFileManagementMixin
from companion_v01.materials.delivery_preparation import FileDeliveryPreparationMixin
from companion_v01.materials.context.generated import GeneratedFileContextMixin
from companion_v01.materials.media_inspection import MediaInspectionMixin


class GeneratedFileService(
    GeneratedFileRegistrationMixin,
    GeneratedFileStorageMixin,
    GeneratedFileReferenceMixin,
    GeneratedFileReadingMixin,
    GeneratedFileManagementMixin,
    FileDeliveryPreparationMixin,
    GeneratedFileContextMixin,
    MediaInspectionMixin,
):
    """Manage existing output files for all channels, tools and plugins."""

    def __init__(
        self,
        *,
        base_dir: Path,
        store: MemoryStore,
        attachment_service: AttachmentInboxService,
        legacy_base_dirs: list[Path] | tuple[Path, ...] | None = None,
        ensure_storage_ready: Callable[[], Any] | None = None,
        work_dir: Path | None = None,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.work_dir = Path(work_dir) if work_dir is not None else self.base_dir
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.legacy_base_dirs = [Path(item) for item in list(legacy_base_dirs or []) if Path(item) != self.base_dir]
        self.ensure_storage_ready = ensure_storage_ready
        self.store = store
        self.attachment_service = attachment_service
