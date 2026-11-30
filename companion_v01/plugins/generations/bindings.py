"""Actual-call accounting and current capability authority."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import MappingProxyType
from contextlib import contextmanager
from companion_v01.skills.contracts import ContributedSkillRoot
from .snapshot import PluginGenerationEndpoint


@dataclass(eq=False)
class _ProcessLifetime:
    process: PluginGenerationEndpoint
    calls: int = 0
    withdrawn: bool = False
    retirement: asyncio.Task | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.get_running_loop)
    service_scope_open: bool = False


@dataclass(eq=False)
class _CapabilityGrant:
    capability_id: str
    plugin_id: str
    revoked: bool = False
    pending: dict[asyncio.Task, asyncio.AbstractEventLoop] = field(default_factory=dict)


class GenerationBindings:
    """Current bindings and actual-use accounting on the shared runtime."""

    __slots__ = ()

    @contextmanager
    def service_scope(self):
        """Keep a single compound service operation stable, not an Agent turn."""
        leased = self._lease_snapshot()
        try:
            yield
        finally:
            if leased is not None:
                self._release(leased[0])

    def capture_service_bindings(self):
        with self._condition:
            return self._active.service_bindings if self._active is not None else MappingProxyType({})

    def retained_site_dirs(self):
        """Host-only installer retention; never include these paths in status."""
        with self._condition:
            return tuple(life.process.site_dir for life in self._lifetimes.values()
                         if getattr(life.process, "site_dir", None) is not None)

    def _binding_live(self, grant):
        process = self._active.process_for_capability(grant.capability_id) if self._active else None
        return self._state == "active" and self._grant_current(grant) and process is not None and process.running

    def _grant_current(self, grant: _CapabilityGrant) -> bool:
        return (self._state in {"active", "updating"} and not grant.revoked
                and self._capability_grants.get(grant.capability_id) is grant)

    def stable_system_prompt_blocks(self) -> tuple[str, ...]:
        snapshot = self._current_snapshot()
        return snapshot.stable_system_prompt_blocks() if snapshot is not None else ()

    def skill_roots(self) -> tuple[ContributedSkillRoot, ...]:
        snapshot = self._current_snapshot()
        return snapshot.skill_roots() if snapshot is not None else ()

    def _lease_processes(self, processes):
        lease = tuple(self._lifetimes[id(process)] for process in processes)
        for life in lease:
            life.calls += 1
        return lease

    def _lease_snapshot(self):
        with self._condition:
            record = self._active
            if record is None or self._state != "active":
                return None
            return self._lease_processes(record.processes), record

    def _lease_hook(self, hook_type):
        with self._condition:
            if self._active is None or self._state != "active":
                return None
            processes = self._active.processes
            selected = tuple(process for process in processes if hook_type in process.registered_hook_types)
            return self._lease_processes(selected), selected

    def _lease_qq_command(self, command):
        with self._condition:
            record = self._active
            if record is None or self._state != "active":
                return None
            process = record.process_for_qq_command(command)
            if process is None:
                return None
            return self._lease_processes((process,)), process

    def _release(self, lease):
        with self._condition:
            for life in lease:
                life.calls -= 1
                self._notify_lifetime(life)
