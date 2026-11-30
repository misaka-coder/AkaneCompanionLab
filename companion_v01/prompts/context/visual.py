"""Present selected scene and character state at the existing prompt stage."""
from __future__ import annotations
from typing import Any
from ...engine_services.visual_state import resolve_current_visual_payload

def build_current_visual_context(
    engine: Any,
    *,
    session_id: str,
    current_visual_payload: Any,
    visual_payload: dict[str, Any] | None = None,
    character_only: bool = False,
    resource_manifest: Any = None,
) -> str:
    manifest_service = resource_manifest or engine.resource_manifest
    if not manifest_service:
        return ""

    effective_visual_payload = visual_payload or resolve_current_visual_payload(
        engine,
        session_id=session_id,
        current_visual_payload=current_visual_payload,
    )
    if not effective_visual_payload:
        return ""
    if character_only:
        # The complete outfit/emotion catalog is already in the stable prompt.
        # This request-scoped tail needs only the selected, normalized state;
        # repeating descriptions here makes the whole catalog uncached again.
        bundle = manifest_service.resolve_visual_bundle(effective_visual_payload)
        normalized = bundle["normalized"]

        def state_label(entry: Any, entry_id: str) -> str:
            name = str(entry.get("name") or "").strip() if isinstance(entry, dict) else ""
            return f"{entry_id} ({name})" if name and name != entry_id else entry_id

        return "；".join(
            (
                f"服装: {state_label(bundle.get('outfit'), normalized['character']['outfit'])}",
                f"表情: {state_label(bundle.get('emotion'), normalized['emotion'])}",
            )
        )
    return manifest_service.describe_visual_state(effective_visual_payload)


class VisualContextMixin:
    """Expose the real visual context implementation on the prompt host."""

    _build_current_visual_context = build_current_visual_context
