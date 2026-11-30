"""Runtime error presentation: shared credential masking and a local length cap."""

from __future__ import annotations

from companion_v01.credential_redaction import redact_credentials

#: Same bound the runtime diagnostics have always used for one error message.
DEFAULT_MAX_CHARS = 1000


def sanitize_error_text(message: str, *, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Redact secrets and cap one error message before it leaves the runtime."""

    text = redact_credentials(str(message or ""))
    if max_chars > 0 and len(text) > max_chars:
        text = text[: max_chars - 3].rstrip() + "..."
    return text
