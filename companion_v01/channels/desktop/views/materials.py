"""Project existing material records into desktop panel and attachment cards."""
from __future__ import annotations

import time
from typing import Any
from urllib.parse import quote
from companion_v01.materials.ingest.contracts import AUDIO_MEDIA_SUFFIXES


def is_desktop_workspace_audio_card(card: dict[str, Any]) -> bool:
    kind = str(card.get("kind") or "").strip().lower()
    fmt = str(card.get("format") or card.get("file_ext") or "").strip().lower().lstrip(".")
    if kind == "audio":
        return True
    audio_suffixes = {s.lower().lstrip(".") for s in AUDIO_MEDIA_SUFFIXES}
    return fmt in audio_suffixes


def desktop_workspace_audio_dedupe_key(card: dict[str, Any]) -> str:
    fmt = str(card.get("format") or card.get("file_ext") or "").strip().lower().lstrip(".")
    title = str(card.get("origin_name") or card.get("title") or "").strip().lower()
    if not title:
        return ""
    size = int(card.get("size_bytes") or 0)
    return f"audio:{fmt}:{title}:{size}"


def dedupe_desktop_workspace_audio_attachment_cards(
    cards: list[dict[str, Any]],
    limit: int = 24,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    groups: dict[str, dict[str, Any]] = {}

    for card in cards:
        if not is_desktop_workspace_audio_card(card):
            result.append(card)
            continue

        key = desktop_workspace_audio_dedupe_key(card)
        if not key:
            result.append(card)
            continue

        group = groups.get(key)
        if group is None:
            handle = str(card.get("handle") or "").strip()
            entry = dict(card, duplicate_count=1, duplicate_handles=[handle] if handle else [])
            groups[key] = {"index": len(result), "card": entry}
            result.append(entry)
            continue

        idx = group["index"]
        existing = group["card"]
        existing["duplicate_count"] = (existing.get("duplicate_count") or 1) + 1
        handle = str(card.get("handle") or "").strip()
        existing_handles = existing.get("duplicate_handles") or []
        if handle and len(existing_handles) < 12 and handle not in existing_handles:
            existing_handles.append(handle)
            existing["duplicate_handles"] = existing_handles

        card_ready = str(card.get("status") or "").strip().lower() == "ready"
        existing_ready = str(existing.get("status") or "").strip().lower() == "ready"
        if card_ready and not existing_ready:
            replacement = dict(card, duplicate_count=existing["duplicate_count"], duplicate_handles=existing_handles)
            result[idx] = replacement
            group["card"] = replacement
        elif card_ready == existing_ready:
            card_updated = int(card.get("updated_at") or 0)
            existing_updated = int(existing.get("updated_at") or 0)
            if card_updated > existing_updated:
                replacement = dict(
                    card, duplicate_count=existing["duplicate_count"], duplicate_handles=existing_handles
                )
                result[idx] = replacement
                group["card"] = replacement

    return result[:limit]


def desktop_workspace_attachment_card(item: dict[str, Any]) -> dict[str, Any]:
    detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
    media_info = detail.get("media_info") if isinstance(detail.get("media_info"), dict) else {}
    handle = str(item.get("attachment_handle") or item.get("attachment_id") or "").strip()
    title = clip_desktop_workspace_text(
        item.get("summary_title") or item.get("origin_name") or handle or "手边文件",
        80,
    )
    kind = str(item.get("kind") or "file").strip().lower()
    ext = str(item.get("file_ext") or "").strip().lower().lstrip(".")
    status = str(item.get("status") or "").strip().lower()
    return {
        "item_type": "attachment",
        "attachment_id": str(item.get("attachment_id") or ""),
        "id": handle,
        "handle": handle,
        "title": title,
        "subtitle": desktop_workspace_attachment_subtitle(kind, ext),
        "kind": kind,
        "format": ext,
        "status": status,
        "status_label": desktop_workspace_status_label(status),
        "size_bytes": int(item.get("file_size") or 0),
        "duration_seconds": media_info.get("duration_seconds"),
        "updated_at": int(item.get("updated_at") or item.get("created_at") or 0),
        "can_open": status == "ready",
        "can_clear": status in {"ready", "pending_observation", "failed"},
    }


def desktop_workspace_generated_card(item: dict[str, Any]) -> dict[str, Any]:
    handle = str(item.get("generated_handle") or item.get("generated_id") or "").strip()
    output_format = str(item.get("output_format") or item.get("file_ext") or "").strip().lower().lstrip(".")
    status = str(item.get("status") or "").strip().lower()
    title = clip_desktop_workspace_text(item.get("output_title") or handle or "做好的东西", 80)
    return {
        "item_type": "generated",
        "id": handle,
        "handle": handle,
        "title": title,
        "subtitle": f"{desktop_workspace_format_label(output_format)} · 做好的东西",
        "format": output_format,
        "status": status,
        "status_label": desktop_workspace_status_label(status),
        "size_bytes": int(item.get("file_size") or 0),
        "created_at": int(item.get("created_at") or 0),
        "updated_at": int(item.get("updated_at") or item.get("created_at") or 0),
        "can_open": status == "ready",
        "can_clear": status in {"ready", "failed"},
    }


def desktop_workspace_attachment_subtitle(kind: str, ext: str) -> str:
    kind_label = {
        "image": "图片",
        "audio": "音频",
        "document": "文档",
        "file": "文件",
    }.get(kind, "文件")
    format_label = desktop_workspace_format_label(ext)
    return f"{kind_label} · {format_label}" if format_label else kind_label


def desktop_workspace_format_label(value: str) -> str:
    text = str(value or "").strip().lower().lstrip(".")
    if not text:
        return ""
    labels = {
        "md": "Markdown",
        "txt": "文本",
        "docx": "Word",
        "xlsx": "Excel",
        "pdf": "PDF",
        "json": "JSON",
        "csv": "CSV",
        "html": "HTML",
        "zip": "压缩包",
        "mp3": "MP3",
        "wav": "WAV",
        "flac": "FLAC",
        "m4a": "M4A",
        "aac": "AAC",
        "ogg": "OGG",
        "opus": "OPUS",
    }
    return labels.get(text, text.upper())


def desktop_workspace_status_label(status: str) -> str:
    return {
        "ready": "已放好",
        "pending_observation": "整理中",
        "failed": "失败",
        "queued": "排队中",
        "running": "进行中",
        "waiting_user": "等确认",
        "blocked": "等确认",
        "partial": "部分完成",
        "completed": "已完成",
        "canceled": "已取消",
        "cleaned": "已收起",
    }.get(str(status or "").strip().lower(), str(status or "").strip() or "未知")


def clip_desktop_workspace_text(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").replace("\x00", " ").split()).strip()
    max_len = max(1, int(limit or 1))
    return text[:max_len]



class DesktopMaterialPanelMixin:
    """Project shared material state into the desktop panel payload."""

    def build_desktop_pet_workspace_panel(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        limit: int = 24,
    ) -> dict[str, Any]:
        max_items = max(1, min(60, int(limit or 24)))
        fetch_limit = min(max_items * 3, 180)
        attachment_service = self._get_attachment_inbox_service()
        generated_service = self._get_generated_file_service()

        files: list[dict[str, Any]] = []
        if attachment_service is not None:
            attachments = self.store.list_attachment_inbox_items(
                profile_user_id=profile_user_id,
                session_id=session_id,
                statuses=["ready", "pending_observation", "failed"],
                limit=fetch_limit,
            )
            cards = [desktop_workspace_attachment_card(item) for item in attachments]
            files = dedupe_desktop_workspace_audio_attachment_cards(cards, limit=max_items)

        outputs: list[dict[str, Any]] = []
        if generated_service is not None:
            generated = self.store.list_generated_files(
                profile_user_id=profile_user_id,
                session_id=session_id,
                statuses=["ready", "failed"],
                limit=max_items,
            )
            outputs = [desktop_workspace_generated_card(item) for item in generated]

        return {
            "ok": True,
            "updated_at": int(time.time()),
            "sections": {
                "files": files,
                "outputs": outputs,
            },
            "counts": {
                "files": len(files),
                "outputs": len(outputs),
            },
        }



def build_desktop_audio_attachment_payload(
    item: dict,
    *,
    session_id: str,
    profile_user_id: str,
) -> dict:
    detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
    media_info = detail.get("media_info") if isinstance(detail.get("media_info"), dict) else {}
    handle = str(item.get("attachment_handle") or item.get("attachment_id") or "").strip()
    title = str(item.get("summary_title") or item.get("origin_name") or handle or "未命名音频").strip()
    path_handle = quote(handle, safe="")
    query = (
        f"user_id={quote(str(session_id), safe='')}"
        f"&real_user_id={quote(str(profile_user_id), safe='')}"
    )
    return {
        "attachment_id": str(item.get("attachment_id") or ""),
        "handle": handle,
        "source_id": handle,
        "title": title,
        "origin_name": str(item.get("origin_name") or ""),
        "mime_type": str(item.get("mime_type") or ""),
        "file_ext": str(item.get("file_ext") or ""),
        "size_bytes": int(item.get("file_size") or 0),
        "duration_seconds": media_info.get("duration_seconds"),
        "status": str(item.get("status") or ""),
        "url": f"/desktop-pet/attachments/{path_handle}/content?{query}",
    }
