"""Add existing desktop content URLs to client material views."""
from __future__ import annotations

from urllib.parse import quote


def decorate_desktop_workspace_urls(
    payload: dict,
    *,
    session_id: str,
    profile_user_id: str,
) -> None:
    if not isinstance(payload, dict):
        return
    sections = payload.get("sections") if isinstance(payload.get("sections"), dict) else {}
    decorate_desktop_workspace_attachment_urls(
        list(sections.get("files") or []),
        session_id=session_id,
        profile_user_id=profile_user_id,
    )
    decorate_desktop_workspace_generated_urls(
        list(sections.get("outputs") or []),
        session_id=session_id,
        profile_user_id=profile_user_id,
    )


def decorate_desktop_workspace_attachment_urls(
    items: list,
    *,
    session_id: str,
    profile_user_id: str,
) -> None:
    query = (
        f"user_id={quote(str(session_id), safe='')}"
        f"&real_user_id={quote(str(profile_user_id), safe='')}"
    )
    for item in list(items or []):
        if not isinstance(item, dict) or not item.get("can_open"):
            continue
        handle = str(item.get("handle") or item.get("id") or "").strip()
        if handle:
            item["url"] = f"/desktop-pet/workspace/attachments/{quote(handle, safe='')}/content?{query}"


def decorate_desktop_workspace_generated_urls(
    items: list,
    *,
    session_id: str,
    profile_user_id: str,
) -> None:
    query = (
        f"user_id={quote(str(session_id), safe='')}"
        f"&real_user_id={quote(str(profile_user_id), safe='')}"
    )
    for item in list(items or []):
        if not isinstance(item, dict) or not item.get("can_open"):
            continue
        handle = str(item.get("handle") or item.get("id") or "").strip()
        if handle:
            item["url"] = f"/desktop-pet/workspace/generated/{quote(handle, safe='')}/content?{query}"
