"""Apply completed image evidence to the existing material inbox and trace recorder."""
from __future__ import annotations
import logging
import time
from typing import Any
from ...store import MemoryStore
from ...vision.contracts import VisionTarget
from ...vision.observations import observation_status

logger = logging.getLogger("akane.vision_router")

def apply_attachment_image_observation(*, store: MemoryStore, inbox: Any | None, target: VisionTarget, observation: dict[str, Any]) -> None:
    profile_user_id = str(getattr(target, "owner_profile_user_id", "") or "").strip()
    session_id = str(getattr(target, "owner_session_id", "") or "").strip()
    attachment_id = str(getattr(target, "target_id", "") or "").strip()
    if not profile_user_id or not session_id or not attachment_id:
        logger.warning("Attachment image observation is missing owner ids: target=%s", target)
        return

    status = observation_status(observation)
    if status != "ready":
        timestamp = int(time.time())
        updated = store.update_attachment_inbox_item(
            profile_user_id=profile_user_id,
            session_id=session_id,
            attachment_id=attachment_id,
            status="failed",
            error_message=str(observation.get("error_message") or "视觉观察失败。")[:500],
            updated_at=timestamp,
        )
        attachment_service = inbox
        recorder = getattr(attachment_service, "record_material_status", None)
        if callable(recorder):
            recorder(
                updated,
                event_type="reference",
                timestamp=timestamp,
                reason=str(observation.get("error_message") or "视觉观察失败。"),
            )
        return

    card = observation.get("observation") if isinstance(observation.get("observation"), dict) else {}
    existing = store.get_attachment_inbox_item(
        profile_user_id=profile_user_id,
        session_id=session_id,
        attachment_id=attachment_id,
    )
    existing_detail = (existing or {}).get("detail") if isinstance((existing or {}).get("detail"), dict) else {}
    if existing_detail:
        merged_card = dict(existing_detail)
        merged_card.update(card)
        card = merged_card
    summary = str(card.get("summary") or observation.get("summary") or "").strip()
    summary_title = (
        str(card.get("summary_title") or "").strip()
        or str(getattr(target, "title", "") or "").strip()
        or "图片附件"
    )
    timestamp = int(time.time())
    attachment_service = inbox
    if attachment_service is not None and hasattr(attachment_service, "mark_ready"):
        attachment_service.mark_ready(
            profile_user_id=profile_user_id,
            session_id=session_id,
            attachment_id=attachment_id,
            summary_title=summary_title,
            short_hint=summary,
            detail=card,
            timestamp=timestamp,
        )
        return

    updated = store.update_attachment_inbox_item(
        profile_user_id=profile_user_id,
        session_id=session_id,
        attachment_id=attachment_id,
        status="ready",
        summary_title=summary_title,
        short_hint=summary,
        detail=card,
        updated_at=timestamp,
    )
    recorder = getattr(attachment_service, "record_material_status", None)
    if callable(recorder):
        recorder(updated, event_type="reference", timestamp=timestamp)
