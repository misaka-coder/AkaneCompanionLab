"""QQ attachment admission, provenance and OneBot material-source binding."""

from __future__ import annotations
import logging
import threading
import time
from typing import Any
import config
from companion_v01.conversation.private.scope import private_asset_scope
from companion_v01.host.security.deployment import QQChannelRuntimeConfig
from companion_v01.channels.qq.onebot.transport import OneBotActionTransport
from companion_v01.materials.ingest.service import AttachmentIngestService
from companion_v01.materials.kinds import STORAGE_KIND_ALIASES, STORAGE_KINDS, normalize_material_kind
from .attachment_sources import QQAttachmentSourcesMixin

logger = logging.getLogger("akane.attachment_ingest")


class QQAttachmentIngestService(QQAttachmentSourcesMixin, AttachmentIngestService):
    """Add QQ source handling to the same shared material-processing instance."""

    def __init__(self, *, qq_channel_config: QQChannelRuntimeConfig | None = None, **kwargs: Any) -> None:
        super().__init__(source_fetcher=self._copy_from_onebot_cache, **kwargs)
        self.qq_channel_config = qq_channel_config
        self.media_cache_retention_days = lambda: int(config.QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS)
        self._media_cache_cleanup_lock = threading.Lock()
        self._next_media_cache_cleanup = 0.0
        transport_config = qq_channel_config or QQChannelRuntimeConfig(
            enabled=bool(getattr(config, "QQ_BRIDGE_ENABLED", False)),
            profile_ref="",
            bot_id=str(getattr(config, "QQ_BOT_QQ", "") or "").strip(),
            onebot_http_url=str(getattr(config, "QQ_ONEBOT_HTTP_URL", "http://127.0.0.1:3001") or "").strip(),
            webhook_secret="",
            onebot_access_token="",
            require_webhook_auth=False,
            require_self_id=False,
        )
        self._onebot_transport = OneBotActionTransport(transport_config)

    @private_asset_scope
    def ingest_qq_attachments(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        attachments: list[dict[str, Any]],
        character_pack_id: str = "",
        timestamp: int | None = None,
        observe_images: bool = True,
    ) -> list[dict[str, Any]]:
        effective_ts = int(timestamp or time.time())
        created_items: list[dict[str, Any]] = []
        for payload in attachments or []:
            if not isinstance(payload, dict):
                continue
            processing_payload = self._sanitize_qq_materialization_payload(payload)
            processing_payload["_observe_image"] = bool(observe_images)
            kind = normalize_material_kind(payload.get("kind"), allowed=STORAGE_KINDS, fallback="file", aliases=STORAGE_KIND_ALIASES)
            if kind not in {"image", "document", "audio", "file"}:
                continue
            item = self.attachment_service.create_pending(
                profile_user_id=profile_user_id,
                session_id=session_id,
                source="qq",
                kind=kind,
                origin_name=self._clean_filename(payload.get("origin_name") or payload.get("name") or ""),
                mime_type=str(payload.get("mime_type") or "").strip(),
                file_ext=str(payload.get("file_ext") or "").strip(),
                file_size=self._safe_int(payload.get("file_size")),
                source_event_id=str(payload.get("source_event_id") or "").strip(),
                source_message_id=str(payload.get("source_message_id") or "").strip(),
                detail=self._with_material_context_detail(
                    self._qq_attachment_context_detail(payload),
                    character_pack_id=character_pack_id or str(payload.get("character_pack_id") or ""),
                ),
                timestamp=effective_ts,
            )
            created_items.append(item)
            private_locator = self._private_qq_source_locator(payload)
            locator_ttl = int(getattr(config, "QQ_ATTACHMENT_SOURCE_LOCATOR_TTL_SECONDS", 7 * 24 * 60 * 60) or 0)
            if private_locator and locator_ttl > 0:
                locator_saved_at = int(time.time())
                source_kind = "+".join(
                    name
                    for name, present in (
                        ("onebot", bool(private_locator.get("file_token"))),
                        ("remote_url", bool(private_locator.get("url"))),
                    )
                    if present
                )
                try:
                    self.store.set_attachment_private_source(
                        profile_user_id=profile_user_id,
                        session_id=session_id,
                        attachment_id=str(item.get("attachment_id") or ""),
                        source_kind=source_kind,
                        locator=private_locator,
                        expires_at=locator_saved_at + locator_ttl,
                        timestamp=locator_saved_at,
                    )
                    processing_payload["_private_source_registered"] = True
                except Exception as exc:
                    logger.warning(
                        "attachment private source registration failed: attachment_id=%s error_type=%s",
                        str(item.get("attachment_id") or ""),
                        type(exc).__name__,
                    )
            self.background_tasks.submit(
                lane="attachment",
                name=f"qq_attachment:{item.get('attachment_handle') or item.get('attachment_id')}",
                fn=self._process_attachment,
                args=(item, processing_payload, effective_ts),
            )
        if any(item.get("kind") in {"image", "audio"} and item.get("detail", {}).get("qq_group_id")
               for item in created_items):
            self._schedule_media_cache_cleanup()
        return created_items

    def _schedule_media_cache_cleanup(self) -> None:
        days = self.media_cache_retention_days()
        if days <= 0:
            return
        with self._media_cache_cleanup_lock:
            now = time.monotonic()
            if now < self._next_media_cache_cleanup:
                return
            self._next_media_cache_cleanup = now + 24 * 60 * 60
            self.background_tasks.submit(
                lane="attachment_maintenance", name="qq_media_cache_cleanup",
                fn=self.cleanup_media_cache, args=(days,),
            )

    def cleanup_media_cache(self, retention_days: int, *, timestamp: int | None = None) -> dict[str, int]:
        """Recycle only old, unfocused group images/voice; retain other materials."""
        if retention_days <= 0:
            return {"cleared": 0, "purged": 0, "absent": 0, "failures": 0}
        now = int(timestamp or time.time())
        items = self.store.clear_stale_qq_media_cache(
            unused_before=now - retention_days * 24 * 60 * 60, timestamp=now,
        )
        purged, failures, absent = self.attachment_service.finish_cleanup(
            items, delete_storage=True, timestamp=now,
            reason=f"群聊图片/语音缓存超过 {retention_days} 天未使用，自动回收。",
        )
        result = {"cleared": len(items), "purged": len(purged), "absent": len(absent), "failures": len(failures)}
        if items:
            logger.log(logging.WARNING if failures else logging.INFO, "QQ media cache cleanup: %s", result)
        return result

    def _qq_attachment_context_detail(self, payload: dict[str, Any]) -> dict[str, Any]:
        sender_label = self._safe_prompt_label(
            payload.get("sender_label") or payload.get("qq_sender_label") or payload.get("source_sender_label")
        )
        detail: dict[str, Any] = {}
        segment_type = str(payload.get("segment_type") or "").strip()
        if segment_type in {"file", "image", "record", "voice", "video"}:
            detail["qq_source_segment_type"] = segment_type
        quoted_message_id = str(payload.get("quoted_message_id") or "").strip()
        if quoted_message_id:
            detail["qq_quoted_message_id"] = quoted_message_id[:200]
        if sender_label:
            detail["qq_sender_label"] = sender_label
        sender_id = str(payload.get("sender_id") or payload.get("user_id") or "").strip()
        if sender_id:
            detail["qq_sender_id"] = sender_id[:40]
        group_id = str(payload.get("group_id") or "").strip()
        if group_id:
            detail["qq_group_id"] = group_id[:40]
        forward_id = str(payload.get("forward_id") or "").strip()
        if forward_id:
            detail["qq_forward_id"] = forward_id[:200]
        forward_node_index = self._safe_int(payload.get("forward_node_index"))
        if forward_node_index > 0:
            detail["qq_forward_node_index"] = forward_node_index
        character_pack_id = str(payload.get("character_pack_id") or "").strip()
        if character_pack_id:
            detail["character_pack_id"] = character_pack_id[:120]
        return detail

    def _sanitize_qq_materialization_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        sanitized = dict(payload)
        for key in ("path", "local_path", "workspace_uri", "storage_relpath", "trusted_local_source"):
            sanitized.pop(key, None)
        return sanitized

    def _private_qq_source_locator(self, payload: dict[str, Any]) -> dict[str, str]:
        """Extract only opaque retrieval capabilities for host-private retry storage."""

        locator: dict[str, str] = {}
        file_token = self._safe_file_token(
            payload.get("file") or payload.get("file_id"),
            allow_path_shape=True,
        )
        if file_token:
            locator["file_token"] = file_token
        url = self._safe_private_source_url(payload.get("url"))
        if url:
            locator["url"] = url
        return locator


class QQAttachmentIngressMixin:
    """Expose QQ attachment admission through the existing host interface."""

    def ingest_qq_attachments(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        attachments: list[dict[str, Any]],
        character_pack_id: str = "",
        timestamp: int | None = None,
        observe_images: bool = True,
    ) -> list[dict[str, Any]]:
        service = self._get_attachment_ingest_service()
        if service is None:
            return []
        return service.ingest_qq_attachments(
            profile_user_id=profile_user_id,
            session_id=session_id,
            attachments=attachments,
            character_pack_id=character_pack_id,
            timestamp=timestamp,
            observe_images=observe_images,
        )


    def prepare_qq_native_image_inputs(self, **kwargs) -> dict[str, Any]:
        """Prepare current QQ images through the shared host image path."""
        return self.prepare_native_image_inputs(**kwargs)
