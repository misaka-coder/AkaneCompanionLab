"""Immutable snapshots of the existing durable conversation inputs."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any


@dataclass(frozen=True, slots=True)
class SessionInboxItem:
    item_id: str
    sequence: int
    session_key: str
    profile_user_id: str
    session_id: str
    kind: str
    source: str
    source_event_id: str
    payload: dict[str, Any]
    status: str
    attempts: int
    available_at: float
    created_at: float
    claimed_at: float
    lease_until: float
    claim_token: str
    last_error: str
    batch_id: str = ""
    processing_started_at: float = 0.0
    updated_at: float = 0.0

    @property
    def revision(self) -> str:
        """CAS evidence derived from existing row facts, never a second counter."""
        facts = (self.item_id, self.status, self.attempts, self.updated_at,
                 self.available_at, self.claimed_at, self.claim_token,
                 self.batch_id, self.processing_started_at, self.last_error)
        return hashlib.sha256(json.dumps(facts, separators=(",", ":")).encode()).hexdigest()
