"""Per-session-class MemCore context & memory window profiles (character vs work).

Character sessions (desktop pet, workbench character chat, owner private chat,
and QQ groups) and work sessions (``subagent_*``) each receive an independent
``memcore.MemoryConfig`` at startup.  Values are persisted atomically in the
Bot's config directory (``memory_profiles.json``) with environment/config
defaults as fallback; edits take effect after backend restart.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, Mapping

import config

SCHEMA_VERSION = 1

TOOL_CARD_TRIGGER_MIN = 10_000
TOOL_CARD_TRIGGER_MAX = 2_000_000
HISTORY_RATIO_MIN = 0.1
HISTORY_RATIO_MAX = 0.99
EPISODIC_VISIBLE_MAX_MIN = 1
EPISODIC_VISIBLE_MAX_MAX = 50
EPISODIC_TRIGGER_MIN = 2
EPISODIC_TRIGGER_MAX = 100
EPISODIC_BATCH_MIN = 1
EPISODIC_BATCH_MAX = 50
SEMANTIC_VISIBLE_MIN = 1
SEMANTIC_VISIBLE_MAX = 30

PROFILE_BOUNDS: dict[str, dict[str, int | float]] = {
    "toolCardInputTokenTrigger": {"min": TOOL_CARD_TRIGGER_MIN, "max": TOOL_CARD_TRIGGER_MAX},
    "historyCompactionRatio": {"min": HISTORY_RATIO_MIN, "max": HISTORY_RATIO_MAX},
    "episodicVisibleMax": {"min": EPISODIC_VISIBLE_MAX_MIN, "max": EPISODIC_VISIBLE_MAX_MAX},
    "episodicCompactTriggerCount": {"min": EPISODIC_TRIGGER_MIN, "max": EPISODIC_TRIGGER_MAX},
    "episodicCompactBatchSize": {"min": EPISODIC_BATCH_MIN, "max": EPISODIC_BATCH_MAX},
    "semanticVisibleLimit": {"min": SEMANTIC_VISIBLE_MIN, "max": SEMANTIC_VISIBLE_MAX},
}


class MemcoreProfilesError(ValueError):
    """Structured validation error for MemCore context profile writes."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail or reason


@dataclass(frozen=True, slots=True)
class MemcoreContextProfile:
    tool_card_input_token_trigger: int
    history_compaction_ratio: float
    episodic_visible_max: int
    episodic_compact_trigger_count: int
    episodic_compact_batch_size: int
    semantic_visible_limit: int

    @property
    def history_compaction_token_trigger(self) -> int:
        return max(1, int(self.tool_card_input_token_trigger * self.history_compaction_ratio))

    def to_dict(self) -> dict[str, Any]:
        return {
            "toolCardInputTokenTrigger": int(self.tool_card_input_token_trigger),
            "historyCompactionRatio": round(float(self.history_compaction_ratio), 4),
            "historyCompactionTokenTrigger": self.history_compaction_token_trigger,
            "episodicVisibleMax": int(self.episodic_visible_max),
            "episodicCompactTriggerCount": int(self.episodic_compact_trigger_count),
            "episodicCompactBatchSize": int(self.episodic_compact_batch_size),
            "semanticVisibleLimit": int(self.semantic_visible_limit),
        }


@dataclass(frozen=True, slots=True)
class MemcoreContextProfiles:
    work: MemcoreContextProfile
    character: MemcoreContextProfile
    character_inherit_work: bool = True

    def effective_character(self) -> MemcoreContextProfile:
        return self.work if self.character_inherit_work else self.character

    def for_session(self, *, is_subagent: bool) -> MemcoreContextProfile:
        return self.work if is_subagent else self.effective_character()

    def to_dict(self) -> dict[str, Any]:
        effective_char = self.effective_character()
        return {
            "work": self.work.to_dict(),
            "character": {
                **effective_char.to_dict(),
                "inheritWork": bool(self.character_inherit_work),
            },
        }


def _safe_int(value: Any, fallback: int, *, minimum: int = 1) -> int:
    try:
        if isinstance(value, bool):
            return fallback
        parsed = int(value)
        return max(minimum, parsed)
    except Exception:
        return fallback


def _safe_ratio(value: Any, fallback: float) -> float:
    try:
        if isinstance(value, bool):
            return fallback
        parsed = float(value)
        if not math.isfinite(parsed) or parsed <= 0.0 or parsed >= 1.0:
            return fallback
        return round(parsed, 4)
    except Exception:
        return fallback


def _optional_int(value: Any, *, minimum: int = 1) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        parsed = int(value)
    except Exception:
        return None
    return parsed if parsed >= minimum else None


def _optional_ratio(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        parsed = float(value)
    except Exception:
        return None
    if not math.isfinite(parsed) or parsed <= 0.0 or parsed >= 1.0:
        return None
    return round(parsed, 4)


def baseline_memcore_profiles(config_source: Any = config) -> MemcoreContextProfiles:
    """Resolve work & character baseline profiles from config/environment."""

    work = MemcoreContextProfile(
        tool_card_input_token_trigger=_safe_int(
            getattr(config_source, "MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER", 200_000),
            200_000,
            minimum=1,
        ),
        history_compaction_ratio=_safe_ratio(
            getattr(config_source, "MEMCORE_HISTORY_COMPACTION_RATIO", 0.9),
            0.9,
        ),
        episodic_visible_max=_safe_int(
            getattr(config_source, "EPISODIC_VISIBLE_MAX", 10),
            10,
            minimum=1,
        ),
        episodic_compact_trigger_count=_safe_int(
            getattr(config_source, "EPISODIC_COMPACT_TRIGGER_COUNT", 10),
            10,
            minimum=1,
        ),
        episodic_compact_batch_size=_safe_int(
            getattr(config_source, "EPISODIC_COMPACT_BATCH_SIZE", 5),
            5,
            minimum=1,
        ),
        semantic_visible_limit=_safe_int(
            getattr(config_source, "SEMANTIC_VISIBLE_LIMIT", 3),
            3,
            minimum=1,
        ),
    )

    char_trigger = _optional_int(getattr(config_source, "MEMCORE_CHARACTER_TOOL_CARD_INPUT_TOKEN_TRIGGER", None))
    char_ratio = _optional_ratio(getattr(config_source, "MEMCORE_CHARACTER_HISTORY_COMPACTION_RATIO", None))
    char_epi_vis = _optional_int(getattr(config_source, "MEMCORE_CHARACTER_EPISODIC_VISIBLE_MAX", None))
    char_epi_trig = _optional_int(getattr(config_source, "MEMCORE_CHARACTER_EPISODIC_COMPACT_TRIGGER_COUNT", None))
    char_epi_batch = _optional_int(getattr(config_source, "MEMCORE_CHARACTER_EPISODIC_COMPACT_BATCH_SIZE", None))
    char_sem_vis = _optional_int(getattr(config_source, "MEMCORE_CHARACTER_SEMANTIC_VISIBLE_LIMIT", None))

    has_char_override = any(
        val is not None
        for val in (char_trigger, char_ratio, char_epi_vis, char_epi_trig, char_epi_batch, char_sem_vis)
    )
    if not has_char_override:
        return MemcoreContextProfiles(work=work, character=work, character_inherit_work=True)

    trigger_count = char_epi_trig if char_epi_trig is not None else work.episodic_compact_trigger_count
    batch_size = char_epi_batch if char_epi_batch is not None else min(work.episodic_compact_batch_size, trigger_count)
    character = MemcoreContextProfile(
        tool_card_input_token_trigger=(
            char_trigger if char_trigger is not None else work.tool_card_input_token_trigger
        ),
        history_compaction_ratio=char_ratio if char_ratio is not None else work.history_compaction_ratio,
        episodic_visible_max=char_epi_vis if char_epi_vis is not None else work.episodic_visible_max,
        episodic_compact_trigger_count=trigger_count,
        episodic_compact_batch_size=max(1, batch_size),
        semantic_visible_limit=char_sem_vis if char_sem_vis is not None else work.semantic_visible_limit,
    )
    return MemcoreContextProfiles(work=work, character=character, character_inherit_work=False)


def _require_int_field(
    raw: Mapping[str, Any],
    key: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
    prefix: str,
) -> int:
    if key not in raw or raw[key] is None:
        return default
    value = raw[key]
    if isinstance(value, bool):
        raise MemcoreProfilesError(f"invalid_{prefix}_{key}", f"{prefix}.{key} must be an integer")
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise MemcoreProfilesError(f"invalid_{prefix}_{key}", f"{prefix}.{key} must be an integer")
        parsed = int(value)
    elif isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise MemcoreProfilesError(f"invalid_{prefix}_{key}", f"{prefix}.{key} must not be empty")
        try:
            parsed = int(text)
        except ValueError as exc:
            raise MemcoreProfilesError(f"invalid_{prefix}_{key}", f"{prefix}.{key} must be an integer") from exc
    else:
        raise MemcoreProfilesError(f"invalid_{prefix}_{key}", f"{prefix}.{key} must be an integer")
    if parsed < minimum or parsed > maximum:
        raise MemcoreProfilesError(
            f"out_of_range_{prefix}_{key}",
            f"{prefix}.{key} must be between {minimum} and {maximum}",
        )
    return parsed


def _require_ratio_field(
    raw: Mapping[str, Any],
    key: str,
    *,
    default: float,
    prefix: str,
) -> float:
    if key not in raw or raw[key] is None:
        return default
    value = raw[key]
    if isinstance(value, bool):
        raise MemcoreProfilesError(f"invalid_{prefix}_{key}", f"{prefix}.{key} must be a number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise MemcoreProfilesError(f"invalid_{prefix}_{key}", f"{prefix}.{key} must be a number") from exc
    if not math.isfinite(parsed) or parsed < HISTORY_RATIO_MIN or parsed > HISTORY_RATIO_MAX:
        raise MemcoreProfilesError(
            f"out_of_range_{prefix}_{key}",
            f"{prefix}.{key} must be between {HISTORY_RATIO_MIN} and {HISTORY_RATIO_MAX}",
        )
    return round(parsed, 4)


def validate_profile_mapping(
    raw: Mapping[str, Any],
    *,
    fallback: MemcoreContextProfile,
    prefix: str,
) -> MemcoreContextProfile:
    if not isinstance(raw, Mapping):
        raise MemcoreProfilesError(f"invalid_{prefix}_profile", f"{prefix} must be an object")
    trigger_tokens = _require_int_field(
        raw,
        "toolCardInputTokenTrigger",
        default=fallback.tool_card_input_token_trigger,
        minimum=TOOL_CARD_TRIGGER_MIN,
        maximum=TOOL_CARD_TRIGGER_MAX,
        prefix=prefix,
    )
    ratio = _require_ratio_field(
        raw,
        "historyCompactionRatio",
        default=fallback.history_compaction_ratio,
        prefix=prefix,
    )
    epi_visible = _require_int_field(
        raw,
        "episodicVisibleMax",
        default=fallback.episodic_visible_max,
        minimum=EPISODIC_VISIBLE_MAX_MIN,
        maximum=EPISODIC_VISIBLE_MAX_MAX,
        prefix=prefix,
    )
    epi_trigger = _require_int_field(
        raw,
        "episodicCompactTriggerCount",
        default=fallback.episodic_compact_trigger_count,
        minimum=EPISODIC_TRIGGER_MIN,
        maximum=EPISODIC_TRIGGER_MAX,
        prefix=prefix,
    )
    epi_batch = _require_int_field(
        raw,
        "episodicCompactBatchSize",
        default=min(fallback.episodic_compact_batch_size, epi_trigger),
        minimum=EPISODIC_BATCH_MIN,
        maximum=EPISODIC_BATCH_MAX,
        prefix=prefix,
    )
    sem_visible = _require_int_field(
        raw,
        "semanticVisibleLimit",
        default=fallback.semantic_visible_limit,
        minimum=SEMANTIC_VISIBLE_MIN,
        maximum=SEMANTIC_VISIBLE_MAX,
        prefix=prefix,
    )
    if epi_batch > epi_trigger:
        raise MemcoreProfilesError(
            "batch_size_exceeds_trigger_count",
            f"{prefix}.episodicCompactBatchSize ({epi_batch}) cannot exceed episodicCompactTriggerCount ({epi_trigger})",
        )
    return MemcoreContextProfile(
        tool_card_input_token_trigger=trigger_tokens,
        history_compaction_ratio=ratio,
        episodic_visible_max=epi_visible,
        episodic_compact_trigger_count=epi_trigger,
        episodic_compact_batch_size=epi_batch,
        semantic_visible_limit=sem_visible,
    )


def profiles_differ(left: MemcoreContextProfiles, right: MemcoreContextProfiles) -> bool:
    return (
        left.work != right.work
        or left.character_inherit_work != right.character_inherit_work
        or left.effective_character() != right.effective_character()
    )


class MemcoreProfilesStore:
    """Atomic JSON store for per-Bot MemCore work/character context profiles."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def load_raw(self) -> tuple[dict[str, Any] | None, str]:
        with self._lock:
            if not self.path.exists():
                return None, "missing"
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                return None, "invalid_config"
            if not isinstance(raw, dict):
                return None, "invalid_config"
            return raw, "ok"

    def load(self, config_source: Any = config) -> tuple[MemcoreContextProfiles, str]:
        baseline = baseline_memcore_profiles(config_source)
        raw, status = self.load_raw()
        if status != "ok" or raw is None:
            return baseline, status
        try:
            work_raw = raw.get("work")
            work = (
                validate_profile_mapping(work_raw, fallback=baseline.work, prefix="work")
                if isinstance(work_raw, Mapping)
                else baseline.work
            )
            char_raw = raw.get("character")
            if isinstance(char_raw, Mapping):
                inherit_raw = char_raw.get("inheritWork")
                if inherit_raw is not None and not isinstance(inherit_raw, bool):
                    return baseline, "invalid_config"
                inherit_work = bool(inherit_raw) if inherit_raw is not None else False
                if inherit_work:
                    character = work
                else:
                    character = validate_profile_mapping(
                        char_raw,
                        fallback=baseline.effective_character(),
                        prefix="character",
                    )
            else:
                inherit_work = baseline.character_inherit_work
                character = work if inherit_work else baseline.effective_character()
            return MemcoreContextProfiles(work=work, character=character, character_inherit_work=inherit_work), "ok"
        except MemcoreProfilesError:
            return baseline, "invalid_config"

    def save(
        self,
        payload: Mapping[str, Any],
        *,
        config_source: Any = config,
    ) -> MemcoreContextProfiles:
        if not isinstance(payload, Mapping):
            raise MemcoreProfilesError("invalid_payload", "payload must be a JSON object")
        with self._lock:
            existing, _status = self.load(config_source)
            work_raw = payload.get("work")
            if work_raw is None:
                work = existing.work
            else:
                work = validate_profile_mapping(work_raw, fallback=existing.work, prefix="work")

            char_raw = payload.get("character")
            if char_raw is None:
                inherit_work = existing.character_inherit_work
                character = work if inherit_work else existing.effective_character()
            else:
                if not isinstance(char_raw, Mapping):
                    raise MemcoreProfilesError("invalid_character_profile", "character must be an object")
                inherit_raw = char_raw.get("inheritWork")
                if inherit_raw is None:
                    inherit_work = False
                elif isinstance(inherit_raw, bool):
                    inherit_work = inherit_raw
                else:
                    raise MemcoreProfilesError("invalid_character_inheritWork", "character.inheritWork must be boolean")
                if inherit_work:
                    character = work
                else:
                    character = validate_profile_mapping(
                        char_raw,
                        fallback=existing.effective_character(),
                        prefix="character",
                    )

            updated = MemcoreContextProfiles(
                work=work,
                character=character,
                character_inherit_work=inherit_work,
            )
            doc = {
                "schemaVersion": SCHEMA_VERSION,
                **updated.to_dict(),
            }
            self._write_atomic(doc)
            return updated

    def reset(self, *, config_source: Any = config) -> MemcoreContextProfiles:
        with self._lock:
            try:
                if self.path.exists():
                    self.path.unlink()
            except FileNotFoundError:
                pass
            return baseline_memcore_profiles(config_source)

    def _write_atomic(self, doc: Mapping[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=f"{self.path.name}.", suffix=".tmp", dir=str(self.path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(str(tmp_path), str(self.path))
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            raise


def build_context_profiles_snapshot(
    *,
    current: MemcoreContextProfiles,
    store: MemcoreProfilesStore | None,
    config_source: Any = config,
) -> dict[str, Any]:
    defaults = baseline_memcore_profiles(config_source)
    if store is not None:
        desired, load_status = store.load(config_source)
    else:
        desired, load_status = current, "missing"
    return {
        "schemaVersion": SCHEMA_VERSION,
        "loadStatus": load_status,
        "pendingRestart": profiles_differ(current, desired),
        "current": current.to_dict(),
        "desired": desired.to_dict(),
        "defaults": defaults.to_dict(),
        "bounds": PROFILE_BOUNDS,
    }


__all__ = [
    "MemcoreContextProfile",
    "MemcoreContextProfiles",
    "MemcoreProfilesError",
    "MemcoreProfilesStore",
    "PROFILE_BOUNDS",
    "SCHEMA_VERSION",
    "baseline_memcore_profiles",
    "build_context_profiles_snapshot",
    "profiles_differ",
    "validate_profile_mapping",
]
