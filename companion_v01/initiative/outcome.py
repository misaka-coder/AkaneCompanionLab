"""Guard a queued wake-up and settle the one that really ran.

Two separate moments matter, and they are not the same moment:

1. The queued wake-up finally starts. The rule may have been edited, cancelled,
   disabled or expired while it waited, so the run must re-check its authority
   before spending a model turn.
2. The reply was really delivered (or the channel really kept it back). Only
   then does the wake-up count as spoken or as deliberately silent.

A provider failure, a stop request or a transport failure with no confirmed
reply consumes nothing. A completed reply delivered in one medium still counts
when another selected medium fails; the channel keeps that partial failure.
"""

from __future__ import annotations

from typing import Any

from .rules import CHANNEL_QQ_PRIVATE, CHANNEL_DESKTOP
from .service import goal_binding_reason

SILENT = "silent"
SPOKE = "spoke"
FAILED = "failed"
SUPERSEDED = "superseded"
NOTE_LIMIT = 200


def _fire_of(payload: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    source = payload if isinstance(payload, dict) else {}
    rule_id = str(source.get("initiative_rule_id") or "").strip()
    fire = source.get("initiative_fire")
    return rule_id, fire if isinstance(fire, dict) else {}


class InitiativeOutcomeMixin:
    # -- before the turn runs ---------------------------------------------

    def initiative_wake_is_current(
        self,
        *,
        payload: dict[str, Any] | None,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Return {'ok': True} when this queued wake-up may still speak."""
        rule_id, fire = _fire_of(payload)
        if not rule_id:
            return {"ok": True, "applicable": False}
        channel = str(fire.get("channel") or CHANNEL_QQ_PRIVATE)
        if channel not in {CHANNEL_QQ_PRIVATE, CHANNEL_DESKTOP}:
            return {"ok": False, "applicable": True, "reason": "initiative_channel_invalid"}
        store = getattr(self, "store", None)
        if store is None:
            return {"ok": True, "applicable": False}
        import time as _time

        moment = int(now_ts or _time.time())
        try:
            record = store.get_initiative_rule(
                profile_user_id=str(profile_user_id),
                session_id=str(session_id),
                rule_id=rule_id,
                character_pack_id=str(character_pack_id or ""),
                channel=channel,
            )
        except Exception:
            # Cannot verify authority, so do not speak. The wake-up is also not
            # marked superseded: a transient read error must not eat the rule,
            # and the queue's own lost-item path will free it later.
            return {"ok": False, "applicable": True, "reason": "initiative_rule_unreadable"}
        reason = ""
        if record is None:
            reason = "initiative_rule_missing"
        elif str(record.get("state") or "") != "armed":
            reason = "initiative_rule_not_armed"
        elif int(record.get("revision") or 1) != int(fire.get("revision") or 1):
            reason = "initiative_rule_changed"
        elif int(record.get("expires_at") or 0) and moment >= int(record.get("expires_at") or 0):
            reason = "initiative_rule_expired"
        else:
            try:
                enabled = store.get_initiative_enabled(
                    profile_user_id=str(profile_user_id),
                    session_id=str(session_id),
                    character_pack_id=str(character_pack_id or ""),
                    channel=channel,
                )
            except Exception:
                return {"ok": False, "applicable": True, "reason": "initiative_switch_unreadable"}
            if not enabled:
                reason = "initiative_switch_off"
        if not reason:
            reason = goal_binding_reason(record, getattr(self, "goal_service", None),
                profile_user_id=str(profile_user_id), session_id=str(session_id),
                character_pack_id=str(character_pack_id or ""))
            if reason in {"initiative_goal_unavailable", "initiative_goal_unreadable"}:
                return {"ok": False, "applicable": True, "reason": reason}
        if not reason:
            return {"ok": True, "applicable": True}
        decision_id = str(fire.get("decision_id") or "")
        if decision_id:
            try:
                store.settle_initiative_fire(
                    decision_id=decision_id,
                    rule_id=rule_id,
                    profile_user_id=str(profile_user_id),
                    session_id=str(session_id),
                    character_pack_id=str(character_pack_id or ""),
                    channel=channel,
                    expected_revision=int(fire.get("revision") or 1),
                    outcome=SUPERSEDED,
                    note=reason,
                    now_ts=moment,
                )
            except Exception:
                return {
                    "ok": False, "applicable": True, "reason": reason,
                    "settlement_error": "initiative_rule_settle_failed",
                }
        return {"ok": False, "applicable": True, "reason": reason}

    # -- after the reply was delivered ------------------------------------

    def _note_initiative_turn_outcome(
        self,
        *,
        payload: dict[str, Any] | None,
        delivery: dict[str, Any] | None,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Settle a wake-up from the channel's real delivery receipt."""
        rule_id, fire = _fire_of(payload)
        if not rule_id:
            return {}
        channel = str(fire.get("channel") or CHANNEL_QQ_PRIVATE)
        if channel not in {CHANNEL_QQ_PRIVATE, CHANNEL_DESKTOP}:
            return {"ok": False, "reason": "initiative_channel_invalid"}
        store = getattr(self, "store", None)
        if store is None:
            return {}
        import time as _time

        moment = int(now_ts or _time.time())
        decision_id = str(fire.get("decision_id") or "")
        outcome, note = _classify_delivery(delivery if isinstance(delivery, dict) else {})
        persistence = str(fire.get("persistence") or "once")
        revision = int(fire.get("revision") or 1)
        try:
            settled = store.settle_initiative_fire(
                decision_id=decision_id,
                rule_id=rule_id,
                profile_user_id=str(profile_user_id),
                session_id=str(session_id),
                character_pack_id=str(character_pack_id or ""),
                channel=channel,
                expected_revision=revision,
                outcome=outcome,
                note=note,
                rule_state="armed" if persistence == "persistent" else "fired",
                next_due_at=int(fire.get("next_due_at") or 0),
                edge_state=dict(fire.get("edge_state") or {}),
                now_ts=moment,
            )
        except Exception:
            return {"ok": False, "reason": "initiative_rule_settle_failed", "outcome": outcome}
        if not settled:
            return {"ok": False, "reason": "initiative_fire_already_settled", "outcome": outcome}
        if outcome == FAILED:
            scheduler = getattr(self, "initiative_scheduler", None)
            if scheduler is not None:
                scheduler.note_retry(rule_id, revision=revision, now_ts=moment)
        return {"ok": True, "outcome": outcome, "rule_id": rule_id}


def _classify_delivery(delivery: dict[str, Any]) -> tuple[str, str]:
    """Map one channel receipt to spoke / silent / failed."""
    frame = delivery.get("frame")
    frame = frame if isinstance(frame, dict) else {}
    send = delivery.get("send_result")
    send = send if isinstance(send, dict) else {}
    model_failed = (
        bool(frame.get("_transient_final_failure"))
        or str(delivery.get("model_status") or "") == "failed"
        or bool(frame.get("_turn_stopped"))
        or str(frame.get("status") or "") == "stopped"
        or delivery.get("final_frame_received") is False
    )
    if model_failed:
        return FAILED, str(frame.get("error") or "model_turn_incomplete")[:NOTE_LIMIT]
    messages = delivery.get("reply_messages")
    spoken = [str(item) for item in messages] if isinstance(messages, list) else []
    spoken_text = "".join(spoken).strip()
    summary = delivery.get("delivery_summary")
    if isinstance(summary, dict):
        # QQ's aggregate can fail after text reached the recipient (for example
        # when the paired voice failed). Repeating the whole wake would send
        # that text again. Only the channel's confirmed primary delivery counts;
        # a host error notice or an unknown send is not a delivered reply.
        if summary["reply_delivered"]:
            return SPOKE, spoken_text[:NOTE_LIMIT] or "visible_reply"
        if not summary["all_succeeded"] or summary["notice_sent_count"]:
            return FAILED, str(send.get("reason") or "delivery_failed")[:NOTE_LIMIT]
        return SILENT, str(send.get("reason") or "deliberate_silence")[:NOTE_LIMIT]
    # Desktop and working-Agent callers supply their own confirmed view receipt.
    if not bool(send.get("ok")):
        return FAILED, str(send.get("reason") or "delivery_failed")[:NOTE_LIMIT]
    if spoken_text:
        return SPOKE, spoken_text[:NOTE_LIMIT]
    if bool(delivery.get("visible_action_delivered")):
        return SPOKE, "visible_action"
    return SILENT, str(send.get("reason") or "deliberate_silence")[:NOTE_LIMIT]
