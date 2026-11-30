"""Associate model requests with the stable provider cache routing identity."""
from __future__ import annotations

import hashlib
import json
import sys
from typing import Any

from ...prompts.blocks import CURRENT_ASSISTANT_STATE_MARKER
from .constants import PROMPT_CACHE_LAYOUT_VERSION


class GenerationCacheMixin:
    @staticmethod
    def _generation_cache_key(generation_context: dict[str, Any]) -> str:
        """Bucket prompts only by stable routing identity.

        Persona reference/state text may change within one character as the
        current message selects context-library material. Keep those volatile
        suffixes out of the routing key. Tool readiness, selected schemas and
        capability disclosures are also request-time state: putting them in the
        routing key sent consecutive turns to different provider cache buckets.
        ``prompt_scope`` remains available to delivery, retry and audit logic,
        but it does not define a second provider cache family. Ordinary turns
        and proactive external events in one conversation share one MemCore
        timeline, so the provider remains authoritative for their exact common
        prefix matching.
        """

        system_prompt = str(generation_context.get("system_prompt") or "")
        stable_system_prefix = system_prompt.split(CURRENT_ASSISTANT_STATE_MARKER, 1)[0].rstrip()
        fallback = generation_context.get("fallback")
        persona = fallback.get("persona") if isinstance(fallback, dict) else None
        layout_version = getattr(
            sys.modules.get("companion_v01.engine"),
            'PROMPT_CACHE_LAYOUT_VERSION',
            PROMPT_CACHE_LAYOUT_VERSION,
        )
        stable_payload = {
            "cache_layout_version": layout_version,
            "system_prefix": stable_system_prefix,
            "conversation_scope": str(generation_context.get("prompt_cache_scope_hash") or ""),
            "persona_active": str(persona.get("active") or "") if isinstance(persona, dict) else "",
            "prompt_profile": generation_context.get("prompt_profile") or {},
            "domain_profile": generation_context.get("domain_profile") or {},
            "stable_system_context_hash": str(generation_context.get("stable_system_context_hash") or ""),
        }
        canonical = json.dumps(stable_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8", errors="ignore")).hexdigest()[:20]
        return f"chat:final:{digest}"

    def _register_cache_usage_scope(self, cache_key, generation_context, client_context):
        register = getattr(self.llm, "register_cache_usage_scope", None)
        if callable(register):
            register(
                cache_key,
                str(generation_context.get("prompt_cache_scope_hash") or ""),
                str(getattr(getattr(client_context, "effective_mode", None), "value", "")),
            )
