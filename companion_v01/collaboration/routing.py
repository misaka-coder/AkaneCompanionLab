"""Ephemeral destination evidence. A serialized request or model message cannot mint it."""
from dataclasses import dataclass

from .models import CollaborationError


@dataclass(frozen=True, slots=True)
class RoomWakeRoute:
    room_id: str
    intent_id: str
    execution_id: str  # role turn token or working-session run ID


@dataclass(frozen=True, slots=True)
class ToolPostOrigin:
    wake: RoomWakeRoute | None
    implicit: bool

    def posted_intent(self, conn, *, principal, room_id, membership_id) -> str | None:
        """Resolve attribution in the write transaction; explicit addressing needs no wake."""
        route = self.wake
        if route is None or route.room_id != room_id:
            if self.implicit:
                raise CollaborationError(422, "room_target_required")
            return None
        # A removed-and-rejoined member cannot revive its previous epoch's wake.
        row = conn.execute("SELECT job_or_item_id FROM room_wakes WHERE intent_id=? AND room_id=? AND membership_id=? "
                           "AND state IN ('claimed','admitted','observed')",
                           (route.intent_id, room_id, membership_id)).fetchone()
        working = principal.participant_ref.startswith("subagent_")
        if not row or (working and row[0] and row[0] != route.execution_id):
            if self.implicit:
                raise CollaborationError(409, "room_wake_binding_expired")
            return None
        # Legacy mixed runs may predate separate-turn wake admission. Do not pick
        # one of several rooms from their mailbox/order; require an explicit target.
        if self.implicit and working and conn.execute(
            "SELECT 1 FROM room_wakes WHERE job_or_item_id=? AND room_id<>? "
            "AND state IN ('admitted','observed') LIMIT 1", (route.execution_id, room_id),
        ).fetchone():
            raise CollaborationError(409, "room_wake_binding_ambiguous")
        return route.intent_id


def subagent_wake_route(request) -> RoomWakeRoute | None:
    # Inspect the admitted sender envelope, never event text, historical memory,
    # or a supplementary input that has not yet reached this run's model boundary.
    if request.sender_kind != "host" or request.sender_id != "host.collaboration" or not request.run_id:
        return None
    meta = request.input_record.get("_room_wake")
    if not isinstance(meta, dict) or not meta.get("room_id") or not meta.get("wake_id"):
        return None
    if request.message_id != f"room-wake:{meta['wake_id']}":
        return None
    return RoomWakeRoute(meta["room_id"], meta["wake_id"], request.run_id)
