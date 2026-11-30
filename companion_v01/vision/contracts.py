"""An observation target and its existing owner identity."""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path

@dataclass(frozen=True)
class VisionTarget:
    observation_type: str
    target_id: str
    source_path: Path
    public_path: str
    resource_fingerprint: str
    prompt_version: str
    title: str
    hint_text: str
    owner_profile_user_id: str = ""
    owner_session_id: str = ""
