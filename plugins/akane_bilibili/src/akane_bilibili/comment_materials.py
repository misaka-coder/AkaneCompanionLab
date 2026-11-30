"""Preserve comment media, links and pinned context alongside the actual text."""

from __future__ import annotations

import re
from urllib.parse import urlsplit


def public_link(value: str) -> str:
    if value.startswith("//"):
        value = "https:" + value
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    return value if parsed.scheme in ("http", "https") and parsed.hostname else ""


def comment_materials(content: dict) -> dict:
    pictures = [{"url": row["img_src"], "width": row.get("img_width"), "height": row.get("img_height")}
                for row in content.get("pictures") or [] if isinstance(row, dict) and public_link(row.get("img_src", ""))]
    links = []
    for label, row in (content.get("jump_url") or {}).items():
        if not isinstance(row, dict):
            continue
        url = public_link(row.get("pc_url") or row.get("url") or label)
        if url:
            links.append({"label": row.get("title") or label, "url": url, "source": "platform_jump_url"})
    for url in re.findall(r"https?://[^\s<>\"“”]+", content["message"]):
        url = url.rstrip("，。；！）)]}")
        if url not in {row["url"] for row in links}:
            links.append({"label": url, "url": url, "source": "comment_text"})
    return {"pictures": pictures, "links": links}


def comment_sections(raw: dict) -> list[tuple[str, dict]]:
    """The list endpoint returns pinned/hot comments outside the regular page."""
    candidates = []
    top = raw.get("top") or {}
    candidates.extend(("pinned", row) for row in top.values() if isinstance(row, dict) and "rpid" in row)
    candidates.extend(("pinned", row) for row in raw.get("top_replies") or [])
    upper = raw.get("upper") or {}
    if isinstance(upper.get("top"), dict):
        candidates.append(("pinned", upper["top"]))
    candidates.extend(("hot", row) for row in raw.get("hots") or [])
    candidates.extend(("page", row) for row in raw.get("replies") or [])
    seen = set()
    result = []
    for section, row in candidates:
        rpid = str(row["rpid"])
        if rpid not in seen:
            result.append((section, row))
            seen.add(rpid)
    return result
