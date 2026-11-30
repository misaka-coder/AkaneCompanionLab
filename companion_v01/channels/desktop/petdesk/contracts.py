"""Petdesk protocol constants and resource-handle normalization."""
from __future__ import annotations

import hashlib
import re
from typing import Any


PETDESK_BRIDGE_VERSION = "akane-petdesk-bridge.m32"

PET_DISPLAY_SCHEMA_VERSION = "pet.display.v1"

PETDESK_CHARACTER_PACK_PREFIX = "/petdesk-character-packs"

LEGACY_CHARACTER_PACK_PREFIX = "/desktop-pet-character-packs"

_SAFE_HANDLE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")

_UNSAFE_HANDLE_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _normalize_route_prefix(value: Any) -> str:
    normalized = clean_text(value).strip("/")
    return f"/{normalized}" if normalized else ""


def is_safe_petdesk_handle(value: Any) -> bool:
    text = clean_text(value)
    if not text or "://" in text or "\\" in text or re.match(r"^[A-Za-z]:", text):
        return False
    if text.startswith("/") or text.endswith("/"):
        return False
    return all(_SAFE_HANDLE_SEGMENT_RE.fullmatch(segment) for segment in text.split("/"))


def safe_handle_segment(value: Any, fallback_prefix: str) -> str:
    raw = clean_text(value)
    if _SAFE_HANDLE_SEGMENT_RE.fullmatch(raw):
        return raw[:80]
    digest_source = raw or fallback_prefix
    digest = hashlib.sha1(digest_source.encode("utf-8")).hexdigest()[:12]
    ascii_hint = _UNSAFE_HANDLE_CHARS_RE.sub("-", raw).strip(".-_").lower()
    if ascii_hint and not ascii_hint[0].isalnum():
        ascii_hint = ""
    if ascii_hint:
        candidate = f"{ascii_hint[:48]}-{digest}"
        if _SAFE_HANDLE_SEGMENT_RE.fullmatch(candidate):
            return candidate[:80]
    prefix = _UNSAFE_HANDLE_CHARS_RE.sub("-", clean_text(fallback_prefix).lower()).strip(".-_") or "handle"
    if not prefix[0].isalnum():
        prefix = "handle"
    return f"{prefix[:48]}-{digest}"[:80]


def clean_text(value: Any) -> str:
    return str(value or "").strip()


def lookup_key(value: Any) -> str:
    return clean_text(value).lower().replace("-", "_").replace(" ", "_")


def _looks_like_url(value: str) -> bool:
    return re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value) is not None
