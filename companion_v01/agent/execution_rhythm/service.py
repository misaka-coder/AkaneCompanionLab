"""Process-local service wrapper combining config store and recent rhythm logs."""

from __future__ import annotations

from collections import deque
from pathlib import Path
import threading
from typing import Any, Mapping

from .contracts import (
    ExecutionRhythmConfig,
    RhythmTriggerEvent,
    default_config_payload,
    normalize_rhythm_config,
)
from .store import ExecutionRhythmStore, compute_config_revision


class ExecutionRhythmService:
    def __init__(self, config_path: Path, *, max_events: int = 50) -> None:
        self.store = ExecutionRhythmStore(Path(config_path))
        self._events: deque[RhythmTriggerEvent] = deque(maxlen=max(10, int(max_events)))
        self._lock = threading.RLock()

    def load_config(self) -> tuple[ExecutionRhythmConfig, str]:
        return self.store.load()

    def save_config(
        self,
        raw_config: Mapping[str, Any],
        *,
        expected_revision: str | None = None,
    ) -> tuple[ExecutionRhythmConfig, str]:
        return self.store.save(raw_config, expected_revision=expected_revision)

    def restore_defaults(
        self,
        *,
        rule_id: str | None = None,
        expected_revision: str | None = None,
    ) -> tuple[ExecutionRhythmConfig, str]:
        return self.store.restore_defaults(rule_id=rule_id, expected_revision=expected_revision)

    def record_events(self, events: list[RhythmTriggerEvent]) -> None:
        if not events:
            return
        with self._lock:
            for item in events:
                self._events.append(item)

    def recent_events(self) -> list[dict[str, Any]]:
        with self._lock:
            return [item.to_dict() for item in reversed(self._events)]

    def clear_events(self) -> None:
        with self._lock:
            self._events.clear()

    def snapshot(self, *, runtime_info: Mapping[str, Any] | None = None) -> dict[str, Any]:
        cfg, revision = self.load_config()
        defaults = normalize_rhythm_config(default_config_payload())
        return {
            "ok": True,
            "status": "available",
            "revision": revision,
            "defaultRevision": compute_config_revision(defaults),
            "config": cfg.to_dict(),
            "defaults": defaults.to_dict(),
            "recentEvents": self.recent_events(),
            "runtimeInfo": dict(runtime_info or {}),
        }


__all__ = ["ExecutionRhythmService"]
