"""Pure-text credential masking with separate error and evidence policies.

Callers supply any known secrets and own their exception formatting and length
limits. This module reads no configuration and does not sanitize structured
payloads, URLs, MCP transports, or other protocol-specific material.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import re


# Each pattern captures only the sensitive value. Explicit labels, auth schemes
# and a recognized key prefix keep ordinary provider diagnostics readable.
_CREDENTIAL_PATTERNS = (
    re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/=-]+)"),
    re.compile(
        r"""(?ix)\b(?:api[_-]?key|authorization|x-api-key)\b["']?\s*[:=]\s*
        (?:(?:bearer|basic)\s+)?
        ("[^"\r\n]*"|'[^'\r\n]*'|[^\s,;"'{}\[\]<>]+)"""
    ),
    re.compile(r"\b(sk-[A-Za-z0-9_-]{8,})\b"),
)


def redact_credentials(
    text: str,
    *,
    known_secrets: str | Iterable[str] = (),
    replacement: str = "[redacted]",
) -> str:
    """Mask known literal secrets and common credential forms without truncation.

    Known secrets have no minimum length. Collect spans from the original text
    before replacing: overlapping keys cannot leave a longer key's suffix, and
    a short key cannot corrupt either a label needed by another rule or the
    replacement marker produced by this call.
    """
    spans = [match.span(1) for pattern in _CREDENTIAL_PATTERNS for match in pattern.finditer(text)]
    secrets = (known_secrets,) if isinstance(known_secrets, str) else known_secrets
    if isinstance(secrets, Iterable):
        for secret in {value for value in secrets if isinstance(value, str) and value}:
            start = 0
            while (start := text.find(secret, start)) != -1:
                spans.append((start, start + len(secret)))
                start += 1
    if not spans:
        return text

    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    parts: list[str] = []
    cursor = 0
    for start, end in merged:
        parts.extend((text[cursor:start], replacement))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def configured_evidence_secrets(configured_values: Mapping[str, object]) -> tuple[str, ...]:
    """Collect deployment credential values once for a batch of evidence."""
    markers = (
        "API_KEY", "ACCESS_TOKEN", "AUTH_TOKEN", "CLIENT_SECRET", "COOKIE",
        "PASSWORD", "REFRESH_TOKEN", "WEBHOOK_SECRET",
    )
    secrets: set[str] = set()
    for name, raw in configured_values.items():
        if not any(marker in str(name or "").upper() for marker in markers):
            continue
        if not isinstance(raw, str):
            continue
        secret = raw.strip()
        if len(secret) >= 8 and secret.lower() not in {"configured", "redacted", "none", "null"}:
            secrets.add(secret)
    return tuple(sorted(secrets, key=len, reverse=True))


def redact_evidence_credentials(text: str, *, configured_values: Mapping[str, object],
                                known_secrets: tuple[str, ...] | None = None) -> str:
    """Mask deployment credentials and Authorization Bearer headers, not assignments in evidence."""
    text = re.sub(
        r"(?i)(\bauthorization\s*:\s*bearer\s+)[^\s,;]+",
        r"\1[redacted]",
        text,
    )
    for secret in configured_evidence_secrets(configured_values) if known_secrets is None else known_secrets:
        text = text.replace(secret, "[redacted]")
    return text
