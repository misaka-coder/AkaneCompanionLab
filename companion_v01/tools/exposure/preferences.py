"""Initial display rules and non-destructive retirement of profile display fields."""
from __future__ import annotations

from copy import deepcopy

from companion_v01.capabilities.configuration.storage import tool_exposure_config
from .initial import DEFAULT_EXPOSURE_MODE, INITIAL_PRESENTATION_VERSION, INITIAL_TOOL_MODES

MODES = frozenset({"resident", "on_demand", "catalog_only"})
VISIBILITY_RANK = {"resident": 2, "on_demand": 1, "catalog_only": 0}
RETIRED_FIELDS = frozenset({"defaultMode", "toolModes", "defaultSource", "revision"})


def read_initial_preferences(*, base_dir=None, profile_user_id=""):
    """Retired display fields are ignored; reading never mutates saved data."""
    raw = tool_exposure_config(base_dir=base_dir, profile_user_id=profile_user_id) if (
        base_dir is not None and profile_user_id) else {}
    search = raw.get("searchEnabled", True)
    if not isinstance(search, bool):
        raise ValueError("tool_exposure_config_invalid")
    return {"schemaVersion": 2, "revision": 0, "initialVersion": INITIAL_PRESENTATION_VERSION,
            "defaultMode": DEFAULT_EXPOSURE_MODE, "defaultSource": "shared_initial",
            "toolModes": dict(INITIAL_TOOL_MODES), "searchEnabled": search}


def retire_profile_display_fields(section):
    """Called only inside the existing atomic update lock; keep exact recovery data."""
    legacy = {name: deepcopy(section[name]) for name in RETIRED_FIELDS if name in section}
    if not legacy:
        return False
    recovery = section.setdefault("legacyDisplayRecovery", [])
    if not isinstance(recovery, list):
        raise ValueError("tool_exposure_recovery_invalid")
    recovery.append({"version": 1, "fields": legacy})
    for name in legacy:
        section.pop(name)
    section["schemaVersion"] = 2
    return True
