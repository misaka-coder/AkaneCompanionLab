"""Character speech prompt contract helpers.

The static System Prompt always keeps the `<line>` pure-text baseline intact so
toggling voice output never mutates the top prefix or invalidates KV-cache.
Voice dual-text instructions (`<line emotion="..." style="...">...<say>...</say></line>`)
are delivered on demand as a single per-generation tail switch snapshot via
`companion_v01.prompts.context.output_protocol`.
"""

from __future__ import annotations

from companion_v01.prompts.context.output_protocol import (
    OutputProtocolSpec,
    publish_output_protocol_snapshot,
    resolve_output_protocol,
)


def configure_speech_prompt(_engine, _pack_id, _client_context, profile):
    """Keep the top prompt profile static across voice toggles."""
    return profile


__all__ = [
    "OutputProtocolSpec",
    "configure_speech_prompt",
    "publish_output_protocol_snapshot",
    "resolve_output_protocol",
]
