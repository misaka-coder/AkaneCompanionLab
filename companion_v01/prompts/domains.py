"""Fixed default domain retained by existing prompt/tool context payloads.

All requested IDs resolve to default; this module adds no prompt or tool policy.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


DEFAULT_DOMAIN_PROFILE_ID = "default"


@dataclass(frozen=True)
class DomainProfile:
    id: str
    enabled: bool
    prompt_block_ids: tuple[str, ...] = field(default_factory=tuple)
    allowed_tool_names: tuple[str, ...] = field(default_factory=tuple)
    hidden_tool_names: tuple[str, ...] = field(default_factory=tuple)
    capability_hints: tuple[str, ...] = field(default_factory=tuple)
    proactive_delivery_enabled: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "enabled": self.enabled,
            "prompt_block_ids": list(self.prompt_block_ids),
            "allowed_tool_names": list(self.allowed_tool_names),
            "hidden_tool_names": list(self.hidden_tool_names),
            "proactive_delivery_enabled": self.proactive_delivery_enabled,
        }


class DomainProfileRegistry:
    """Resolve historical domain requests to the host's fixed default."""

    def __init__(self) -> None:
        self._default = DomainProfile(id=DEFAULT_DOMAIN_PROFILE_ID, enabled=True)

    def get(self, profile_id: Any) -> DomainProfile:
        del profile_id
        return self._default

    def resolve(self, *, profile_id: Any = "") -> DomainProfile:
        return self.get(profile_id)


def build_domain_profile_prompt(profile: DomainProfile | None) -> str:
    del profile
    return ""


def filter_tool_names(tool_names: tuple[str, ...] | list[str], profile: DomainProfile | None) -> tuple[str, ...]:
    del profile
    return tuple(str(name or "").strip() for name in tool_names if str(name or "").strip())
