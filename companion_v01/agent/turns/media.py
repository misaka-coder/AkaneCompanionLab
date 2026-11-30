"""Prepare current input media without changing its dialogue or memory identity."""

from __future__ import annotations

from typing import Any
from dataclasses import dataclass
from ...conversation.queues.contracts import RetryableSessionWorkError
import time

from ...channels.desktop.inbound import attachments as desktop_attachments
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext


class PendingTurnCooldown(RetryableSessionWorkError):
    """Only an unprocessed channel preflight may emit this local signal."""


@dataclass(frozen=True)
class QueuedTurnMedia:
    context: str
    images: list
    target: Any


def gate_pending_turn(engine, payload, *, profile_user_id, session_id, character_pack_id):
    """Only called by original queue owners BEFORE their processing fence.

    Resolve actual media/selection, not a guessed default chat route. The frozen
    in-memory target is consumed once by preparation; it is never persisted as
    an inbox payload or used to authorize replay of an already-started turn.
    """
    from ...model_runtime.cooldown import RouteCooldownCoordinator, pending_route_failure
    from ...model_runtime.contracts import ModelExecutionTarget
    if not isinstance(getattr(getattr(engine, "llm", None), "route_coordinator", None), RouteCooldownCoordinator):
        return
    context, images, target = prepare_turn_media(engine, payload=payload,
        client_context=engine._resolve_client_protocol_context(payload),
        profile_user_id=profile_user_id, session_id=session_id, character_pack_id=character_pack_id,
        chat_model_override=str(payload.get("chat_model_override") or "").strip(), extra_user_context="")
    if isinstance(target, ModelExecutionTarget):
        failure = pending_route_failure(target.bundle)
        if failure:
            raise PendingTurnCooldown("service_cooldown",
                retry_delay_seconds=max(.05, failure.next_attempt_at - time.time()))
    payload["_queued_turn_media"] = QueuedTurnMedia(context, images, target)


def prepare_turn_media(
    engine: Any,
    *,
    payload: dict[str, Any],
    client_context: ClientProtocolContext,
    profile_user_id: str,
    session_id: str,
    character_pack_id: str,
    chat_model_override: str,
    extra_user_context: str,
) -> tuple[str, list[dict[str, Any]], Any]:
    """Resolve attachments and images, then select the matching model target."""
    self = engine
    prepared = payload.pop("_queued_turn_media", None)
    if isinstance(prepared, QueuedTurnMedia):
        return self._merge_extra_user_context(extra_user_context, prepared.context), prepared.images, prepared.target
    turn_character_pack_id = character_pack_id
    turn_extra_user_context = extra_user_context
    if client_context.effective_mode == ClientMode.DESKTOP_PET and "current_attachment_ids" in payload:
        attachments = desktop_attachments.prepare_desktop_turn_attachments(
            self,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=turn_character_pack_id,
            attachment_ids=payload.get("current_attachment_ids"),
            chat_model_override=chat_model_override,
        )
        payload["current_attachment_ids"] = attachments["attachment_ids"]
        payload["native_user_images"] = attachments["images"]
        turn_extra_user_context = self._merge_extra_user_context(
            turn_extra_user_context,
            attachments["context"],
        )
    native_user_images = self._extract_native_user_images(payload)
    if native_user_images:
        turn_extra_user_context = self._merge_extra_user_context(
            turn_extra_user_context,
            self._build_native_user_image_prompt_context(native_user_images),
        )
        # Per-image optimization losses and dropped images are stated once,
        # centrally, so every channel reports the same set the request carries.
        native_media_notice = str(payload.get("native_media_notice") or "").strip()
        if native_media_notice:
            turn_extra_user_context = self._merge_extra_user_context(
                turn_extra_user_context,
                native_media_notice,
            )
    desktop_screen_images = self._extract_desktop_screen_frame_images(payload)
    if desktop_screen_images:
        turn_extra_user_context = self._merge_extra_user_context(
            turn_extra_user_context,
            self._build_desktop_screen_frame_prompt_context(desktop_screen_images),
        )
    turn_user_images = [*native_user_images, *desktop_screen_images][:5]
    overflow = len(native_user_images) + len(desktop_screen_images) - len(turn_user_images)
    if overflow > 0:
        # Truncation must be visible: the model otherwise assumes it saw every
        # picture the user sent.
        turn_extra_user_context = self._merge_extra_user_context(
            turn_extra_user_context,
            (
                f"【图片加载】另有 {overflow} 张图片因单次视觉证据上限未送入模型，"
                "其内容不可推断，不要据此作答。"
            ),
        )
    turn_execution_target = self._resolve_turn_execution_target(
        has_real_images=bool(turn_user_images),
        chat_model_override=chat_model_override,
    )
    return turn_extra_user_context, turn_user_images, turn_execution_target
