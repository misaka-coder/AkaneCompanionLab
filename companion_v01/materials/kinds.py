"""One alias table and one resolver for caller-supplied material kinds.

Tools, QQ ingestion, workspace management and attachment storage all accept a
kind from outside (a model argument, a OneBot payload or a stored record).  The
alias spelling is a single external contract, so it lives here once instead of
being re-declared next to every handler that happens to need it; each caller
still states which vocabulary it accepts and what an unknown value means.
"""

from __future__ import annotations

from typing import Any, Mapping

MATERIAL_KIND_ALIASES = {
    "photo": "image",
    "picture": "image",
    "pic": "image",
    "img": "image",
    "doc": "document",
    "text": "document",
    "txt": "document",
    "pdf": "document",
    "music": "audio",
    "song": "audio",
    "voice": "audio",
}

# Only the storage boundary historically accepts OneBot record as audio.
STORAGE_KIND_ALIASES = {**MATERIAL_KIND_ALIASES, "record": "audio"}

# What a material tool may ask for, and what can be listed as a workspace file.
MATERIAL_KINDS = frozenset({"any", "image", "file", "document", "audio"})
WORKSPACE_KINDS = frozenset({*MATERIAL_KINDS, "video"})
# Reading one section of a document never addresses image/audio/video material.
DOCUMENT_KINDS = frozenset({"any", "file", "document"})
# The kinds an inbox item or a generated result is actually stored under.
STORAGE_KINDS = frozenset({"image", "file", "document", "audio"})


def normalize_material_kind(
    value: Any, *, allowed: frozenset[str], fallback: str,
    aliases: Mapping[str, str] = MATERIAL_KIND_ALIASES,
) -> str:
    """Resolve one kind alias inside an explicitly stated vocabulary.

    ``fallback`` is also the value used when the caller supplied nothing, so a
    call site never has to spell its own default before calling this.
    """

    text = str(value or "").strip().lower()
    resolved = aliases.get(text, text)
    return resolved if resolved in allowed else fallback
