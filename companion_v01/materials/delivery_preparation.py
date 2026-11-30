"""Prepare selected files and truthful delivery receipts."""

from __future__ import annotations

from typing import Any
import uuid
from companion_v01.conversation.private.scope import private_asset_scope


from .references.files import format_generated_file_ambiguity


class FileDeliveryPreparationMixin:
    """Prepare files for channel delivery and record requested/final states."""

    @private_asset_scope
    def begin_delivery_projection(self, *, profile_user_id, session_id, generated_id, channel, delivery_mode):
        token = uuid.uuid4().hex
        saved = self.store.begin_generated_delivery_projection(profile_user_id=profile_user_id,
            session_id=session_id, generated_id=generated_id, token=token, channel=channel, delivery_mode=delivery_mode)
        return token if saved else ""

    @private_asset_scope
    def project_delivery_receipt(self, *, profile_user_id, session_id, generated_id, token, status, leaves):
        # The channel passes explicit safe facts, not its protocol/Jobs structure.
        allowed = {"sent", "failed", "unknown", "partial", "queued", "pending", "processing"}
        normalized = status if status in allowed else "unknown"
        safe_leaves = {key: value if value in allowed else "unknown" for key, value in leaves.items()
                       if key in {"file", "voice"}}
        return self.store.project_generated_delivery(profile_user_id=profile_user_id, session_id=session_id,
            generated_id=generated_id, token=token, status=normalized, leaves=safe_leaves)

    @private_asset_scope
    def mark_delivery_status(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        generated_id: str,
        delivery_status: str,
        timestamp: int | None = None,
    ) -> dict[str, Any] | None:
        return self.store.update_generated_file(
            profile_user_id=profile_user_id,
            session_id=session_id,
            generated_id=generated_id,
            delivery_status=delivery_status,
            updated_at=timestamp,
        )

    @private_asset_scope
    def send_file(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        target: str = "latest",
        targets: list[str] | tuple[str, ...] | None = None,
        timestamp: int | None = None,
    ) -> dict[str, Any]:
        """Prepare a scoped file handoff; channel delivery confirms actual sending."""
        resolved_targets = self._normalize_send_targets(target=target, targets=targets)
        files: list[dict[str, Any]] = []
        unresolved: list[str] = []
        missing_on_disk: list[str] = []
        ambiguous_targets: list[str] = []
        seen_file_ids: set[tuple[str, str]] = set()

        for item in resolved_targets:
            file_ref, error = self._resolve_sendable_file(
                profile_user_id=profile_user_id,
                session_id=session_id,
                target=item,
                timestamp=timestamp,
            )
            if file_ref is None:
                if error == "missing_on_disk":
                    missing_on_disk.append(item)
                elif error == "ambiguous_generated_file":
                    ambiguous_label = format_generated_file_ambiguity(
                        self,
                        profile_user_id=profile_user_id,
                        session_id=session_id,
                        target=item,
                        statuses=["ready"],
                    )
                    ambiguous_targets.append(ambiguous_label or item)
                elif error == "ambiguous_attachment_file":
                    ambiguity = self.attachment_service.format_attachment_ambiguity(
                        profile_user_id=profile_user_id,
                        session_id=session_id,
                        target=item,
                        kind="any",
                        statuses=["ready"],
                    )
                    ambiguous_targets.append(ambiguity or item)
                else:
                    unresolved.append(item)
                continue
            source_type = str(file_ref.get("source_type") or "").strip().lower()
            source_id = str(
                file_ref.get("source_id")
                or file_ref.get("generated_id")
                or file_ref.get("attachment_id")
                or file_ref.get("handle")
                or file_ref.get("absolute_path")
                or ""
            ).strip()
            file_identity = (source_type, source_id)
            if source_id and file_identity in seen_file_ids:
                continue
            if source_id:
                seen_file_ids.add(file_identity)
            # Preparation is not another transport attempt. In particular it
            # must not erase an ACK or an unresolved earlier observation.
            files.append(file_ref)

        if not files:
            return {
                "ok": False,
                "files": [],
                "unresolved": unresolved,
                "missing_on_disk": missing_on_disk,
                "ambiguous_targets": ambiguous_targets,
                "send_to_user": False,
                "error": (
                    "file_target_ambiguous"
                    if ambiguous_targets
                    else "file_not_found"
                    if unresolved
                    else "file_missing_on_disk"
                ),
                "followup_context": self._build_send_file_followup_missing(
                    requested_targets=resolved_targets,
                    unresolved=unresolved,
                    missing_on_disk=missing_on_disk,
                    ambiguous_targets=ambiguous_targets,
                ),
            }

        return {
            "ok": True,
            "files": files,
            "unresolved": unresolved,
            "missing_on_disk": missing_on_disk,
            "ambiguous_targets": ambiguous_targets,
            "send_to_user": True,
            "followup_context": self._build_send_file_followup_batch(
                files=files,
                unresolved=unresolved,
                missing_on_disk=missing_on_disk,
                ambiguous_targets=ambiguous_targets,
            ),
        }

    def _sendable_file_label(self, file_ref: dict[str, Any]) -> str:
        source_type = str(file_ref.get("source_type") or "").strip()
        handle = str(file_ref.get("handle") or "").strip()
        title = str(file_ref.get("title") or file_ref.get("name") or "").strip()
        ext = str(file_ref.get("file_ext") or "").strip()
        type_label = (
            "生成文件" if source_type == "generated" else "工作台材料" if source_type == "attachment" else "文件"
        )
        label = f"{type_label} {handle}" if handle else type_label
        if title:
            label += f"《{title}》"
        if ext:
            label += f"（{ext}）"
        return label

    def _normalize_send_targets(
        self,
        *,
        target: str = "latest",
        targets: list[str] | tuple[str, ...] | None = None,
    ) -> list[str]:
        raw_items: list[Any] = []
        if targets:
            raw_items.extend(list(targets))
        elif target:
            raw_items.append(target)
        else:
            raw_items.append("latest")

        normalized: list[str] = []
        for item in raw_items:
            if isinstance(item, str):
                chunks = item.replace("，", ",").replace("、", ",").split(",")
            else:
                chunks = [str(item or "")]
            for chunk in chunks:
                text = str(chunk or "").strip()
                if not text:
                    continue
                if text not in normalized:
                    normalized.append(text[:120])
        return normalized or ["latest"]
