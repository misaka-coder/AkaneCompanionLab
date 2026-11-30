"""Normalize cross-source track identity using the existing rules."""
from __future__ import annotations

import re
import unicodedata


_PAREN_RE = re.compile(r"[\(\[（【][^\)\]）】]*[\)\]）】]")

_WHITESPACE_RE = re.compile(r"\s+")


def normalize_title(value: str) -> str:
    """Title normalization for cross-source identity matching.

    Folds case, normalizes width (NFKC), strips bracketed annotations such
    as "(Live)" / "(Remix)" that vary between platforms, and collapses
    whitespace.
    """

    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = _PAREN_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip().lower()
    return text


def normalize_artist(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not text:
        return ""
    # Split on common multi-artist separators, then re-join sorted so that
    # "A & B" and "B / A" hash to the same key.
    parts = [
        _WHITESPACE_RE.sub(" ", part).strip().lower()
        for part in re.split(r"[/,&、,;；]+", text)
        if part.strip()
    ]
    parts = [p for p in parts if p]
    if not parts:
        return ""
    return " & ".join(sorted(parts))


def normalize_album_hint(value: str) -> str | None:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not text:
        return None
    return _WHITESPACE_RE.sub(" ", text).lower()


def strip_artist_suffix(combined_title: str, artist: str) -> str:
    """Undo the frontend's `"<title> - <artist>"` join when re-deriving raw title."""
    title = str(combined_title or "").strip()
    artist = str(artist or "").strip()
    if not title or not artist:
        return title
    suffix = f" - {artist}"
    if title.endswith(suffix):
        return title[: -len(suffix)].strip()
    return title
