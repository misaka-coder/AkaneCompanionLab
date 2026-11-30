"""Host wiring for the unique material, workspace and reference service instances."""

from __future__ import annotations
import config
from typing import Any
from ..materials.ingest import links
from ..materials.inbox.service import AttachmentInboxService
from ..materials.ingest.service import AttachmentIngestService
from ..channels.qq.inbound.attachment_ingest import QQAttachmentIngestService
from ..materials.generated.service import GeneratedFileService
from ..materials.references.images import SessionImageMaterialResolver
from ..materials.workspace.service import WorkspaceFileService


class MaterialServiceFactoryMixin:
    """Reuse cached services; this layer connects domain and channel dependencies."""

    def _get_attachment_inbox_service(self) -> AttachmentInboxService | None:
        service = getattr(self, "attachment_inbox_service", None)
        if service is not None:
            return service
        store = getattr(self, "store", None)
        if store is None:
            return None
        workspace_service = self._get_workspace_file_service()
        base_dir = (
            workspace_service.layer_dir("Inbox")
            if workspace_service is not None
            else self.base_dir / "attachment_inbox_files"
        )
        service = AttachmentInboxService(
            store=store,
            base_dir=base_dir,
            legacy_base_dirs=[self.base_dir / "attachment_inbox_files"],
            workspace_uri_resolver=workspace_service.resolve_file_uri if workspace_service is not None else None,
            material_trace_recorder=self._record_attachment_material_trace,
        )
        self.attachment_inbox_service = service
        return service

    def _get_attachment_ingest_service(self) -> AttachmentIngestService | None:
        service = getattr(self, "attachment_ingest_service", None)
        if service is not None:
            return service
        store = getattr(self, "store", None)
        vision_service = getattr(self, "vision_service", None)
        if store is None:
            return None
        attachment_service = self._get_attachment_inbox_service()
        if attachment_service is None:
            return None
        workspace_service = self._get_workspace_file_service()
        base_dir = (
            workspace_service.layer_dir("Inbox")
            if workspace_service is not None
            else self.base_dir / "attachment_inbox_files"
        )
        service = QQAttachmentIngestService(
            base_dir=base_dir,
            store=store,
            attachment_service=attachment_service,
            vision_service=vision_service,
            background_tasks=getattr(self, "background_tasks", None),
            legacy_base_dirs=[self.base_dir / "attachment_inbox_files"],
            ensure_storage_ready=workspace_service.ensure_layout if workspace_service is not None else None,
            workspace_uri_resolver=workspace_service.resolve_file_uri if workspace_service is not None else None,
            qq_channel_config=getattr(self, "qq_channel_config", None),
        )
        self.attachment_ingest_service = service
        return service

    def _get_workspace_file_service(self) -> WorkspaceFileService | None:
        service = getattr(self, "workspace_file_service", None)
        if service is not None:
            return service
        store = getattr(self, "store", None)
        if store is None:
            return None
        service = WorkspaceFileService(
            root_dir=self.workspace_root,
            store=store,
            max_read_bytes=int(
                getattr(config, "AKANE_WORKSPACE_MAX_READ_BYTES", 64 * 1024 * 1024) or (64 * 1024 * 1024)
            ),
        )
        self.workspace_file_service = service
        return service

    def _get_generated_file_service(self) -> GeneratedFileService | None:
        service = getattr(self, "generated_file_service", None)
        if service is not None:
            return service
        store = getattr(self, "store", None)
        if store is None:
            return None
        attachment_service = self._get_attachment_inbox_service()
        if attachment_service is None:
            return None
        workspace_service = self._get_workspace_file_service()
        base_dir = (
            workspace_service.layer_dir("Outputs")
            if workspace_service is not None
            else self.base_dir / "generated_files"
        )
        service = GeneratedFileService(
            base_dir=base_dir,
            store=store,
            attachment_service=attachment_service,
            legacy_base_dirs=[self.base_dir / "generated_files"],
            ensure_storage_ready=workspace_service.ensure_layout if workspace_service is not None else None,
            work_dir=self.base_dir / "generated_work",
        )
        self.generated_file_service = service
        return service

    def _get_image_material_resolver(self) -> SessionImageMaterialResolver | None:
        resolver = getattr(self, "image_material_resolver", None)
        if resolver is not None:
            return resolver
        attachment_service = self._get_attachment_inbox_service()
        generated_file_service = self._get_generated_file_service()
        if attachment_service is None or generated_file_service is None:
            return None
        resolver = SessionImageMaterialResolver(
            attachment_service=attachment_service,
            generated_file_service=generated_file_service,
        )
        self.image_material_resolver = resolver
        return resolver



class MaterialInputsMixin:
    """Connect media-link intake, settled material reads and real delivery receipts."""

    prefetch_remote_media_links_for_message = links.prefetch_remote_media_links_for_message
    _recent_prefetchable_remote_media_urls = links.recent_prefetchable_remote_media_urls
    _message_requests_remote_media_retry = staticmethod(links.message_requests_remote_media_retry)
    _extract_prefetchable_remote_media_urls = staticmethod(links.extract_prefetchable_remote_media_urls)
    _message_requests_remote_media_fetch = staticmethod(links.message_requests_remote_media_fetch)

    def wait_for_qq_attachments_settled(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        attachment_ids: list[str],
        timeout_seconds: float = 8.0,
    ) -> dict[str, Any]:
        service = self._get_attachment_inbox_service()
        if service is None:
            return {"ok": True, "ready": [], "failed": [], "pending": [], "missing": []}
        return service.wait_for_attachments_settled(
            profile_user_id=profile_user_id,
            session_id=session_id,
            attachment_ids=attachment_ids,
            timeout_seconds=timeout_seconds,
        )

    def mark_generated_file_delivery(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        generated_id: str,
        delivery_status: str,
        timestamp: int | None = None,
    ) -> dict[str, Any] | None:
        service = self._get_generated_file_service()
        if service is None:
            return None
        return service.mark_delivery_status(
            profile_user_id=profile_user_id,
            session_id=session_id,
            generated_id=generated_id,
            delivery_status=delivery_status,
            timestamp=timestamp,
        )
