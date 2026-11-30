"""Original task request snapshots, fingerprints and source identity."""
from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Mapping


logger = logging.getLogger("akane.host_tool_jobs")


HOST_TOOL_JOB_SOURCE = "tool"


def _safe_request_context(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, Mapping) else {}
    allowed = (
        "actor_stable_id",
        "actor_profile_user_id",
        "authorization_profile_user_id",
        "group_id",
        "user_id",
        "message_id",
    )
    return {
        key: source[key]
        for key in allowed
        if key in source and isinstance(source[key], (str, int, float, bool))
    }


def _fingerprint(call: Mapping[str, Any]) -> str:
    encoded = json.dumps(dict(call), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()
