"""Atomic JSON persistence and CAS revision checks for execution rhythm settings."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Mapping

from .contracts import (
    ExecutionRhythmConfig,
    SCHEMA_VERSION,
    default_config_payload,
    normalize_rhythm_config,
)


class ExecutionRhythmRevisionConflict(ValueError):
    """Raised when a write submits an outdated revision."""

    def __init__(self, *, expected: str, actual: str) -> None:
        super().__init__("execution_rhythm_revision_conflict")
        self.reason = "execution_rhythm_revision_conflict"
        self.expected = expected
        self.actual = actual


def compute_config_revision(config_obj: ExecutionRhythmConfig) -> str:
    canonical = json.dumps(config_obj.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class ExecutionRhythmStore:
    """Durable config store backed by atomic JSON replacement."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self) -> tuple[ExecutionRhythmConfig, str]:
        with self._lock:
            if not self.path.exists():
                cfg = normalize_rhythm_config(default_config_payload())
                return cfg, compute_config_revision(cfg)
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                cfg = normalize_rhythm_config(default_config_payload())
                return cfg, compute_config_revision(cfg)
            payload = raw.get("config") if isinstance(raw, Mapping) and "config" in raw else raw
            cfg = normalize_rhythm_config(payload)
            return cfg, compute_config_revision(cfg)

    def save(self, raw_config: Mapping[str, Any], *, expected_revision: str | None = None) -> tuple[ExecutionRhythmConfig, str]:
        with self._lock:
            _current_cfg, current_rev = self.load()
            if expected_revision is not None:
                expected = str(expected_revision or "").strip()
                if expected and expected != current_rev:
                    raise ExecutionRhythmRevisionConflict(expected=expected, actual=current_rev)
            cfg = normalize_rhythm_config(raw_config)
            new_rev = compute_config_revision(cfg)
            self._write_locked(cfg)
            return cfg, new_rev

    def restore_defaults(
        self,
        *,
        rule_id: str | None = None,
        expected_revision: str | None = None,
    ) -> tuple[ExecutionRhythmConfig, str]:
        with self._lock:
            current_cfg, current_rev = self.load()
            if expected_revision is not None:
                expected = str(expected_revision or "").strip()
                if expected and expected != current_rev:
                    raise ExecutionRhythmRevisionConflict(expected=expected, actual=current_rev)
            defaults = normalize_rhythm_config(default_config_payload())
            if not rule_id:
                cfg = defaults
            else:
                default_map = defaults.rule_map()
                if rule_id not in default_map:
                    raise ValueError("execution_rhythm_rule_not_found")
                current_dict = current_cfg.to_dict()
                default_rule = default_map[rule_id].to_dict()
                rules = [
                    default_rule if item["id"] == rule_id else item
                    for item in current_dict["rules"]
                ]
                cfg = normalize_rhythm_config({"enabled": current_dict["enabled"], "rules": rules})
            new_rev = compute_config_revision(cfg)
            self._write_locked(cfg)
            return cfg, new_rev

    def _write_locked(self, cfg: ExecutionRhythmConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schemaVersion": SCHEMA_VERSION,
            "config": cfg.to_dict(),
        }
        temp_path = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_path, self.path)


__all__ = [
    "ExecutionRhythmRevisionConflict",
    "ExecutionRhythmStore",
    "compute_config_revision",
]
