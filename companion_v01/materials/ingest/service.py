"""Shared source processing and the existing material-service instance state."""

from __future__ import annotations
import logging
from pathlib import Path
from typing import Any, Callable
import config
from ..inbox.service import AttachmentInboxService
from ...background_tasks import BackgroundTaskRunner
from companion_v01.network.urls import HostResolver
from ...store import MemoryStore
from companion_v01.vision.service import VisionObservationService

from .file_storage import AttachmentFileSupportMixin
from .file_metadata import AttachmentFileCardsMixin
from ..reading.document_previews import AttachmentDocumentCardsMixin
from .media_metadata import AttachmentMediaCardsMixin
from .sources import AttachmentSourcesMixin
from .downloads import AttachmentPublicDownloadMixin
from .remote_sources import AttachmentRemoteDescriptorsMixin
from .remote_downloads import AttachmentRemoteDownloadsMixin
from .ytdlp import AttachmentYtDlpMixin
from .requests import AttachmentIngestCallsMixin
from .processing import AttachmentProcessingMixin
from .retry import AttachmentRetryMixin
from .remote_media import AttachmentRemoteMediaMixin
from .failures import AttachmentFailuresMixin


logger = logging.getLogger("akane.attachment_ingest")


class AttachmentIngestService(
    AttachmentFileSupportMixin,
    AttachmentFileCardsMixin,
    AttachmentDocumentCardsMixin,
    AttachmentMediaCardsMixin,
    AttachmentSourcesMixin,
    AttachmentPublicDownloadMixin,
    AttachmentRemoteDescriptorsMixin,
    AttachmentRemoteDownloadsMixin,
    AttachmentYtDlpMixin,
    AttachmentIngestCallsMixin,
    AttachmentProcessingMixin,
    AttachmentRetryMixin,
    AttachmentRemoteMediaMixin,
    AttachmentFailuresMixin,
):
    def __init__(
        self,
        *,
        base_dir: Path,
        store: MemoryStore,
        attachment_service: AttachmentInboxService,
        vision_service: VisionObservationService | None,
        background_tasks: BackgroundTaskRunner | None = None,
        legacy_base_dirs: list[Path] | tuple[Path, ...] | None = None,
        ensure_storage_ready: Callable[[], Any] | None = None,
        workspace_uri_resolver: Callable[[str], Path | None] | None = None,
        source_fetcher: Callable[..., Path | None] | None = None,
        public_host_resolver: HostResolver | None = None,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.legacy_base_dirs = [Path(item) for item in list(legacy_base_dirs or []) if Path(item) != self.base_dir]
        self.ensure_storage_ready = ensure_storage_ready
        self.workspace_uri_resolver = workspace_uri_resolver
        self.source_fetcher = source_fetcher
        self.public_host_resolver = public_host_resolver
        self.store = store
        self.attachment_service = attachment_service
        self.vision_service = vision_service
        self.background_tasks = background_tasks or BackgroundTaskRunner(
            {"attachment": int(getattr(config, "BACKGROUND_ATTACHMENT_WORKERS", 3) or 3)},
            default_workers=1,
        )
