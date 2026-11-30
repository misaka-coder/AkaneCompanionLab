"""Compose the shared Care state instance and its activation boundary."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Any, Callable, Iterable, Mapping

from .client_state import CareClientStateMixin
from .desktop_actions import CareDesktopMixin
from .economy import CareEconomyMixin
from .interactions import CareInteractionMixin
from .inventory import CareInventoryMixin
from .persistence import CarePersistenceMixin
from .rewards import CareRewardsMixin
from .state import CareStateMixin
from .turns import CareTurnMixin


class CareRuntimeStore(
    CareStateMixin,
    CareClientStateMixin,
    CareTurnMixin,
    CareDesktopMixin,
    CareInventoryMixin,
    CareEconomyMixin,
    CareRewardsMixin,
    CareInteractionMixin,
    CarePersistenceMixin,
):
    """Conversation bodies/relationships with role-scoped personal accounts."""

    def __init__(
        self,
        path: Path,
        *,
        reset_baseline_on_first_load: bool = False,
        known_conversations: Callable[[], Iterable[Mapping[str, Any]]] | None = None,
    ):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._state: dict[str, Any] | None = None
        self._state_json: str | None = None
        self._known_conversations = known_conversations
        self._reset_baseline_on_first_load = bool(reset_baseline_on_first_load)


@dataclass(frozen=True, slots=True)
class CareModulePort:
    """Host-owned activation boundary around the existing Care authority.

    A disabled port never constructs or reads a ``CareRuntimeStore``.  Callers
    must branch on ``enabled`` and return the structured disabled result rather
    than inventing default vitals or silently accepting a mutation.
    """

    enabled: bool
    _runtime: CareRuntimeStore | None = None
    reason: str = ""
    reset_baseline_on_start: bool = False

    @classmethod
    def from_feature(
        cls,
        *,
        enabled: bool,
        storage_path: Path,
        reset_baseline_on_start: bool = False,
        known_conversations: Callable[[], Iterable[Mapping[str, Any]]] | None = None,
    ) -> "CareModulePort":
        if not enabled:
            return cls(enabled=False, reason="feature_disabled")
        return cls(
            enabled=True,
            _runtime=CareRuntimeStore(
                storage_path,
                known_conversations=known_conversations,
                reset_baseline_on_first_load=bool(reset_baseline_on_start),
            ),
            reset_baseline_on_start=bool(reset_baseline_on_start),
        )

    @classmethod
    def disabled(cls, reason: str = "feature_disabled") -> "CareModulePort":
        return cls(enabled=False, reason=str(reason or "feature_disabled"))

    @property
    def runtime(self) -> CareRuntimeStore | None:
        return self._runtime if self.enabled else None

    def status_payload(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "status": "enabled" if self.enabled else "disabled",
            "reason": "" if self.enabled else (self.reason or "feature_disabled"),
            "reset_baseline_on_start": bool(self.enabled and self.reset_baseline_on_start),
        }

    def disabled_result(self, *, reply: str = "养成模块未启用。") -> dict[str, Any]:
        return {
            "ok": False,
            "status": "disabled",
            "reason": self.reason or "feature_disabled",
            "reply": str(reply),
        }
