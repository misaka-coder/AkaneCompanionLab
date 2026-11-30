"""Record applied steering inputs and settle their existing turn receipts."""
from __future__ import annotations

import logging
import time
from typing import Any

from ...text_utils import extract_semantic_tags

logger = logging.getLogger("akane.engine")

class TurnSteeringMemoryMixin:
    def _record_turn_steering_inputs(
        self,
        *,
        steers: list[Any],
        turn_id: str,
        recent_raw_for_turn: list[dict[str, Any]],
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        prepared_attachments: dict[str, Any] | None = None,
    ) -> tuple[list[str], list[str]]:
        applied_source_ids: list[str] = []
        failed_source_ids: list[str] = []
        from ...conversation.private.scope import current_private_scope
        private_scope = current_private_scope(self)
        for steer in steers:
            source_id = str(getattr(steer, "source_id", "") or "").strip()
            content = str(getattr(steer, "content", "") or "").strip()
            timestamp = int(getattr(steer, "timestamp", 0) or time.time())
            if not source_id or not content:
                continue
            item_id = str(getattr(steer, "receipt_item_id", "") or "").strip()
            claim_token = str(getattr(steer, "receipt_claim_token", "") or "").strip()
            if item_id or claim_token:
                # Lease loss/recovery must fence the memory/model handoff too,
                # not merely reject its eventual commit after consumption.
                inbox = self.session_inbox_store
                item = inbox.get(item_id)
                if (item is None or not claim_token or item.claim_token != claim_token
                        or not inbox.begin_processing([item]).get("ok")):
                    failed_source_ids.append(source_id)
                    continue
            attachments = (prepared_attachments or {}).get(source_id) or {}
            if attachments.get("context"):
                content = self._merge_extra_user_context(content, attachments["context"])
            steer_record = self.store.add_message(
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                role="user",
                content=content,
                timestamp=timestamp,
                semantic_tags=extract_semantic_tags(content),
                index_in_vector=False,
                source_id=source_id,
                memory_metadata={
                    **({"current_attachment_ids": attachments["attachment_ids"]} if attachments else {}),
                    **({"channel": private_scope.channel} if private_scope and private_scope.channel else {}),
                    **({"owner_private_shared": True} if private_scope and private_scope.shared else {}),
                } or None,
            )
            recent_raw_for_turn.append(steer_record)
            append_result = self._append_memcore_turn_user_input(
                turn_id=turn_id,
                user_record=steer_record,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                actor_stable_id=str(getattr(steer, "actor_id", "") or ""),
                actor_display_name=str(getattr(steer, "actor_display_name", "") or ""),
            )
            if append_result.get("ok"):
                applied_source_ids.append(source_id)
            else:
                failed_source_ids.append(source_id)
        return applied_source_ids, failed_source_ids

    def _settle_turn_steering_receipts(
        self,
        *,
        steers: list[Any],
        applied_source_ids: list[str],
        failed_source_ids: list[str],
    ) -> dict[str, int]:
        """Finish durable inbox claims only after the turn accepted each steer."""

        observer = getattr(self, "plugin_steering_observer", None)
        if callable(observer):
            try:
                observer(applied_source_ids=applied_source_ids, failed_source_ids=failed_source_ids)
            except Exception as exc:
                logger.warning("plugin steering receipt update failed: %s", exc.__class__.__name__)
        inbox_store = getattr(self, "session_inbox_store", None)
        if inbox_store is None:
            return {"committed": 0, "failed": 0, "settlement_failed": 0}
        applied = set(applied_source_ids)
        failed = set(failed_source_ids)
        counts = {"committed": 0, "failed": 0, "settlement_failed": 0}
        for steer in steers:
            source_id = str(getattr(steer, "source_id", "") or "").strip()
            item_id = str(getattr(steer, "receipt_item_id", "") or "").strip()
            claim_token = str(getattr(steer, "receipt_claim_token", "") or "").strip()
            if not item_id or not claim_token:
                continue
            try:
                if source_id in applied:
                    result = inbox_store.commit(item_id, claim_token=claim_token)
                    outcome = "committed"
                elif source_id in failed:
                    result = inbox_store.fail(
                        item_id,
                        claim_token=claim_token,
                        error="memcore_turn_user_input_append_failed",
                        retryable=False,
                    )
                    outcome = "failed"
                else:
                    continue
            except Exception as exc:
                counts["settlement_failed"] += 1
                logger.warning(
                    "turn steer inbox settlement raised: item=%s source=%s reason=%s",
                    item_id,
                    source_id,
                    exc.__class__.__name__,
                )
                continue
            if isinstance(result, dict) and result.get("ok"):
                counts[outcome] += 1
            else:
                counts["settlement_failed"] += 1
                logger.warning(
                    "turn steer inbox settlement failed: item=%s source=%s status=%s",
                    item_id,
                    source_id,
                    str(result.get("status") if isinstance(result, dict) else "invalid_result"),
                )
        return counts
