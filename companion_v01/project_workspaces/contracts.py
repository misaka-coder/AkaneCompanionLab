"""Project errors, immutable ownership/selection scopes and shared root kinds."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from typing import Any

_ROOT_KIND_MANAGED = "managed"
_ROOT_KIND_HOST_BOUND = "host_bound"


class ProjectWorkspaceError(ValueError):
    def __init__(self, reason: str, **details: Any) -> None:
        super().__init__(reason)
        self.reason = str(reason)
        self.details = dict(details)


@dataclass(frozen=True)
class ProjectWorkspaceScope:
    owner_kind: str
    owner_id: str
    actor_scope: str
    selection_scope: str = ""

    def for_agent(self, agent_id: str) -> ProjectWorkspaceScope:
        """Share the catalog grants, but keep this Agent's selection independent."""
        return replace(self, selection_scope=f"agent:{agent_id}")

    @property
    def shared_group(self) -> str:
        return self.selection_scope if self.selection_scope.startswith("qq_group_shared_") else ""

    @property
    def selection_key(self) -> str:
        if self.selection_scope.startswith("agent:"):
            return "project-selection:" + hashlib.sha256(self.selection_scope.encode("utf-8")).hexdigest()
        if self.shared_group:
            return "project-selection:group:" + hashlib.sha256(self.shared_group.encode("utf-8")).hexdigest()
        base = f"{self.owner_kind}\x1f{self.owner_id}\x1f{self.actor_scope}"
        payload = (base if not self.selection_scope else f"{base}\x1f{self.selection_scope}").encode("utf-8")
        return "project-selection:" + hashlib.sha256(payload).hexdigest()
