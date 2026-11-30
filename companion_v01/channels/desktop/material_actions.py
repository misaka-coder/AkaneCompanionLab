"""Adapt desktop material management actions to the shared material service."""
from __future__ import annotations

import time
from typing import Any
from companion_v01.materials.management import clear_workspace_files
from .views.materials import desktop_workspace_attachment_card, desktop_workspace_generated_card


def clear_desktop_workspace_files(
    engine: Any,
    *,
    profile_user_id: str,
    session_id: str,
    character_pack_id: str = "",
    timestamp: int,
) -> dict[str, Any]:
    result = clear_workspace_files(
        engine,
        profile_user_id=profile_user_id,
        session_id=session_id,
        character_pack_id=character_pack_id,
        target="all",
        delete_storage=False,
        reason="用户从桌宠手边物品面板一键清理工作台文件。",
        timestamp=timestamp,
    )
    attachment_result = result.get("attachments") if isinstance(result.get("attachments"), dict) else {}
    generated_result = result.get("generated_files") if isinstance(result.get("generated_files"), dict) else {}
    managed = [
        *[
            desktop_workspace_attachment_card(item)
            for item in list(attachment_result.get("cleared") or [])
            if isinstance(item, dict)
        ],
        *[
            desktop_workspace_generated_card(item)
            for item in list(generated_result.get("managed") or [])
            if isinstance(item, dict)
        ],
    ]

    return {
        "ok": bool(result.get("ok")),
        "status": str(result.get("status") or ""),
        "managed": managed,
        "unresolved": list(result.get("unresolved") or []),
        "failures": list(result.get("failures") or []),
        "action": "clear_files",
        "item_type": "workspace_files",
    }


class DesktopMaterialActionsMixin:
    """Execute the existing panel management commands without owning its state."""

    def manage_desktop_pet_workspace_panel(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        action: str,
        item_type: str = "",
        target: str = "",
    ) -> dict[str, Any]:
        normalized_action = str(action or "").strip().lower()
        normalized_type = str(item_type or "").strip().lower()
        normalized_target = str(target or "").strip()
        now_ts = int(time.time())

        if normalized_action not in {"clear", "hide", "archive", "clear_files", "clear_workspace_files"}:
            return {"ok": False, "error": "unsupported_action", "managed": []}

        if normalized_action in {"clear_files", "clear_workspace_files"}:
            return clear_desktop_workspace_files(
                self,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                timestamp=now_ts,
            )

        if normalized_type in {"attachment", "file", "source"}:
            if not normalized_target:
                return {"ok": False, "error": "missing_target", "managed": []}
            result = clear_workspace_files(
                self,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                target=normalized_target,
                delete_storage=False,
                reason="用户从桌宠手边物品面板收起。",
                timestamp=now_ts,
            )
            attachment_result = result.get("attachments") if isinstance(result.get("attachments"), dict) else {}
            return {
                "ok": bool(result.get("ok")) and bool(attachment_result.get("cleared")),
                "status": str(result.get("status") or ""),
                "managed": [
                    desktop_workspace_attachment_card(item)
                    for item in list(attachment_result.get("cleared") or [])
                    if isinstance(item, dict)
                ],
                "unresolved": list(result.get("unresolved") or []),
                "failures": list(result.get("failures") or []),
                "action": "clear",
                "item_type": "attachment",
            }

        if normalized_type in {"generated", "output"}:
            if not normalized_target:
                return {"ok": False, "error": "missing_target", "managed": []}
            result = clear_workspace_files(
                self,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                target=normalized_target,
                delete_storage=False,
                reason="用户从桌宠手边物品面板收起。",
                timestamp=now_ts,
            )
            generated_result = result.get("generated_files") if isinstance(result.get("generated_files"), dict) else {}
            return {
                "ok": bool(result.get("ok")) and bool(generated_result.get("managed")),
                "status": str(result.get("status") or ""),
                "managed": [
                    desktop_workspace_generated_card(item)
                    for item in list(generated_result.get("managed") or [])
                    if isinstance(item, dict)
                ],
                "unresolved": list(result.get("unresolved") or []),
                "failures": list(result.get("failures") or []),
                "action": "archive",
                "item_type": "generated",
            }

        return {"ok": False, "error": "unsupported_item_type", "managed": []}
