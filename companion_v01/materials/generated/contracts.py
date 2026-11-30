"""Registered artifact formats; storage and wire values are unchanged."""

from __future__ import annotations
import re

DOCUMENT_ARTIFACT_FORMATS = {"txt", "md", "docx", "xlsx", "pdf", "json", "csv", "html"}
MEDIA_OUTPUT_FORMATS = {"mp3", "wav", "flac", "m4a", "aac", "ogg", "opus"}
TRANSCRIPT_OUTPUT_FORMATS = {"md", "txt", "srt", "vtt", "json"}
REGISTERED_ARTIFACT_FORMATS = (
    DOCUMENT_ARTIFACT_FORMATS | MEDIA_OUTPUT_FORMATS | TRANSCRIPT_OUTPUT_FORMATS | {"png", "zip"}
)
_GENERIC_ARTIFACT_FORMAT_RE = re.compile(r"^[a-z0-9][a-z0-9_+-]{0,15}$")
TEXT_INSPECT_FORMATS = {"txt", "md", "json", "csv", "html", "srt", "lrc", "vtt", "xml", "log", "yaml", "yml"}
