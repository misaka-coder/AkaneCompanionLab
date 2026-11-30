"""Rule service: validate model input, persist scoped rules, project them back.

The service owns the write path for initiative rules. Trigger evaluation and
turn wake-up stay outside: this file never requests a model turn.

Every method takes the trusted coordinates (profile, session, character pack,
channel) from the caller. Nothing here guesses a channel from a session name.
"""

from __future__ import annotations

import time
from typing import Any

from .evaluation import describe_facts, earliest_due, evaluate_trigger, initial_due_map
from .rules import (
    MAX_INTENT_CHARS,
    MAX_REASON_CHARS,
    MINUTE_CEILING,
    InitiativeRuleError,
    describe_trigger,
    new_rule_id,
    normalize_persistence,
    normalize_trigger,
)
from .targets import ActivityTargets


GOAL_BINDING_KEY = "__goal_id"
WAKE_CONTEXT_KEY = "__wake_context"


def rule_execution_options(record: dict[str, Any]) -> dict[str, Any]:
    """Keep host association metadata out of activity option contracts."""
    return {key: value for key, value in (record.get("execution") or {}).items()
            if key not in {GOAL_BINDING_KEY, WAKE_CONTEXT_KEY}}


def rule_goal_id(record: dict[str, Any]) -> str:
    return (record.get("execution") or {}).get(GOAL_BINDING_KEY, "")


def goal_binding_reason(record: dict[str, Any], goal_service: Any, *,
                        profile_user_id: str, session_id: str,
                        character_pack_id: str = "", **_scope: Any) -> str:
    """Read current authority in the rule's actual scope, never infer authorization."""
    goal_id = rule_goal_id(record)
    if not goal_id:
        return ""
    if goal_service is None:
        return "initiative_goal_unavailable"
    try:
        goal = goal_service.get(goal_id, profile_user_id=profile_user_id, session_id=session_id,
                                character_pack_id=character_pack_id)
    except Exception:
        return "initiative_goal_unreadable"
    if goal is None:
        return "initiative_goal_missing"
    if goal.get("status") not in {"active", "blocked"}:
        return "initiative_goal_inactive"
    return ""


class InitiativeRuleService:
    def __init__(self, *, store: Any, targets: ActivityTargets | None = None,
                 goal_service: Any = None) -> None:
        self.store = store
        self.targets = targets if targets is not None else ActivityTargets()
        self.goal_service = goal_service

    # -- rules -------------------------------------------------------------

    def add_rule(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        channel: str,
        trigger: Any,
        reason: Any,
        intent: Any = "",
        target: str = "chat",
        execution: dict[str, Any] | None = None,
        goal_id: Any = "",
        wake_context: dict[str, Any] | None = None,
        persistence: Any = "once",
        expires_in_minutes: Any = None,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        moment = int(now_ts or time.time())
        normalized_trigger = normalize_trigger(trigger)
        normalized_reason = self._text(reason, limit=MAX_REASON_CHARS, code="initiative_reason_required")
        normalized_intent = self._text(
            intent, limit=MAX_INTENT_CHARS, code="initiative_intent_invalid", required=False
        )
        normalized_persistence = normalize_persistence(persistence)
        target, execution = self.targets.normalize_execution(target, execution)
        execution = self._bind_goal(execution, goal_id, profile_user_id=profile_user_id,
            session_id=session_id, character_pack_id=character_pack_id)
        if wake_context:
            execution[WAKE_CONTEXT_KEY] = dict(wake_context)
        expires_at = self._expires_at(expires_in_minutes, moment)
        due_map = initial_due_map(normalized_trigger, moment)
        record = self.store.create_initiative_rule(
            rule_id=new_rule_id(),
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
            channel=channel,
            trigger=normalized_trigger,
            reason=normalized_reason,
            intent=normalized_intent,
            target=target,
            execution=execution,
            persistence=normalized_persistence,
            due_at=earliest_due(due_map),
            due_map=due_map,
            expires_at=expires_at,
            now_ts=moment,
        )
        return self.project_rule(record)

    def list_rules(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        channel: str,
        states: list[str] | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return rules in creation order, one page at a time."""
        page_size = max(1, min(int(limit), 100))
        records: list[dict[str, Any]] = []
        after: tuple[int, str] | None = None
        skipped = 0
        target_offset = max(0, int(offset))
        while len(records) < page_size:
            page = self.store.list_initiative_rules(
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                channel=channel,
                states=states,
                after=after,
                limit=50,
            )
            if not page:
                break
            for record in page:
                if skipped < target_offset:
                    skipped += 1
                    continue
                records.append(record)
                if len(records) >= page_size:
                    break
            last = page[-1]
            after = (int(last.get("created_at") or 0), str(last.get("rule_id") or ""))
        return [self.project_rule(record) for record in records]

    def remove_rule(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        channel: str,
        rule_id: str,
    ) -> bool:
        return bool(
            self.store.delete_initiative_rule(
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                channel=channel,
                rule_id=str(rule_id),
            )
        )

    def update_rule(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        channel: str,
        rule_id: str,
        trigger: Any = None,
        reason: Any = None,
        intent: Any = None,
        target: str | None = None,
        execution: dict[str, Any] | None = None,
        goal_id: Any = None,
        persistence: Any = None,
        expires_in_minutes: Any = None,
        now_ts: int | None = None,
    ) -> dict[str, Any] | None:
        moment = int(now_ts or time.time())
        if target is not None or execution is not None or goal_id is not None:
            previous = self.store.get_initiative_rule(profile_user_id=profile_user_id, session_id=session_id,
                character_pack_id=character_pack_id, channel=channel, rule_id=rule_id)
            if previous is None:
                return None
            selected = target if target is not None else previous["target"]
            options = execution if execution is not None else (rule_execution_options(previous) if selected == previous["target"] else {})
            target, execution = self.targets.normalize_execution(selected, options)
            execution = self._bind_goal(execution, goal_id if goal_id is not None else rule_goal_id(previous),
                profile_user_id=profile_user_id, session_id=session_id, character_pack_id=character_pack_id)
            if (previous.get("execution") or {}).get(WAKE_CONTEXT_KEY):
                execution[WAKE_CONTEXT_KEY] = previous["execution"][WAKE_CONTEXT_KEY]
        normalized_trigger = normalize_trigger(trigger) if trigger is not None else None
        normalized_reason = (
            self._text(reason, limit=MAX_REASON_CHARS, code="initiative_reason_required")
            if reason is not None
            else None
        )
        normalized_intent = (
            self._text(intent, limit=MAX_INTENT_CHARS, code="initiative_intent_invalid", required=False)
            if intent is not None
            else None
        )
        normalized_persistence = normalize_persistence(persistence) if persistence is not None else None
        due_map = initial_due_map(normalized_trigger, moment) if normalized_trigger is not None else None
        updated = self.store.update_initiative_rule(
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
            channel=channel,
            rule_id=str(rule_id),
            trigger=normalized_trigger,
            reason=normalized_reason,
            intent=normalized_intent,
            target=target,
            execution=execution,
            persistence=normalized_persistence,
            due_at=earliest_due(due_map) if due_map is not None else None,
            due_map=due_map,
            expires_at=(
                self._expires_at(expires_in_minutes, moment) if expires_in_minutes is not None else None
            ),
            state="armed" if normalized_trigger is not None else None,
            reset_edge=normalized_trigger is not None,
            now_ts=moment,
        )
        return self.project_rule(updated) if updated else None

    def due_rules(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        channel: str,
        facts: dict[str, Any],
        now_ts: int | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return currently matched rules without consuming them."""
        moment = int(now_ts or time.time())
        projection = describe_facts(facts)
        matched: list[dict[str, Any]] = []
        for record in self.store.list_initiative_rules(
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
            channel=channel,
            states=["armed"],
            limit=limit,
        ):
            if goal_binding_reason(record, self.goal_service, profile_user_id=profile_user_id,
                    session_id=session_id, character_pack_id=character_pack_id):
                continue
            result = evaluate_trigger(
                record["trigger"],
                projection,
                now_ts=moment,
                last_fired_at=record["last_fired_at"],
                edge_state=record["edge_state"],
                fallback_due=record["due_at"],
            )
            if result.matched:
                matched.append({**record, "evaluation": result})
        return matched

    def project_rule(self, record: dict[str, Any]) -> dict[str, Any]:
        trigger = record.get("trigger") or {}
        return {
            "rule_id": record.get("rule_id", ""),
            "trigger_text": describe_trigger(trigger) if trigger else "",
            "reason": record.get("reason", ""),
            "intent": record.get("intent", ""),
            "target": record.get("target", "chat"),
            "execution": rule_execution_options(record),
            "goal_id": rule_goal_id(record),
            "persistence": record.get("persistence", "once"),
            "state": record.get("state", "armed"),
            "channel": record.get("channel", ""),
            # The wake guard compares this with the value snapshotted at submit
            # time, so an edit made while a wake-up waits invalidates it.
            "revision": int(record.get("revision") or 1),
            "created_at": int(record.get("created_at") or 0),
            "due_at": int(record.get("due_at") or 0),
            "expires_at": int(record.get("expires_at") or 0),
            "fire_count": int(record.get("fire_count") or 0),
        }

    # -- switch ------------------------------------------------------------

    def _bind_goal(self, execution: dict[str, Any], goal_id: Any, **scope: Any) -> dict[str, Any]:
        from ..goals.service import MAX_GOAL_ID_LENGTH
        if not isinstance(goal_id, str) or len(goal_id) > MAX_GOAL_ID_LENGTH or goal_id != goal_id.strip():
            raise InitiativeRuleError("initiative_goal_id_invalid")
        bound = {**execution, **({GOAL_BINDING_KEY: goal_id} if goal_id else {})}
        reason = goal_binding_reason({"execution": bound}, self.goal_service, **scope)
        if reason:
            raise InitiativeRuleError(reason)
        return bound

    def is_enabled(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
    ) -> bool:
        return bool(
            self.store.get_initiative_enabled(
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                channel=channel,
            )
        )

    def set_enabled(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
        enabled: bool,
        now_ts: int | None = None,
    ) -> bool:
        return bool(
            self.store.set_initiative_enabled(
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                channel=channel,
                enabled=enabled,
                now_ts=now_ts,
            )
        )

    # -- history -----------------------------------------------------------

    def history(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "",
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        return self.store.list_initiative_decisions(
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
            channel=channel,
            limit=limit,
        )

    def decide(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
        rule_id: str = "",
        decision_id: str = "",
        note: Any = "",
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Annotate the current wake; the delivery receipt settles its outcome."""
        moment = int(now_ts or time.time())
        normalized_note = self._text(
            note, limit=MAX_REASON_CHARS, code="initiative_note_invalid", required=False
        )
        resolved_rule_id = str(rule_id or "").strip()
        pending = self.store.list_initiative_pending_fires(
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
            channel=channel,
        )
        candidates = [
            row for row in pending
            if (not resolved_rule_id or row["rule_id"] == resolved_rule_id)
            and (not decision_id or row["decision_id"] == decision_id)
        ]
        if candidates:
            annotated = self.store.note_initiative_decision(
                decision_id=candidates[-1]["decision_id"], note=normalized_note
            )
            if annotated is not None:
                return annotated
            raise InitiativeRuleError("initiative_fire_already_settled")
        if decision_id:
            raise InitiativeRuleError("initiative_fire_not_pending")
        if not resolved_rule_id:
            recent = self.store.list_initiative_decisions(
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                channel=channel,
                limit=1,
            )
            if recent:
                resolved_rule_id = str(recent[0].get("rule_id") or "")
        if not resolved_rule_id:
            rules = self.store.list_initiative_rules(
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                channel=channel,
                states=None,
                limit=1,
                newest_first=True,
            )
            if not rules:
                raise InitiativeRuleError("initiative_rule_not_found")
            resolved_rule_id = str(rules[0].get("rule_id") or "")
        rule = self.store.get_initiative_rule(
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
            channel=channel,
            rule_id=resolved_rule_id,
        )
        if rule is None:
            raise InitiativeRuleError("initiative_rule_not_found")
        # Outside an active wake this is a manual history note, not a receipt.
        return self.store.record_initiative_decision(
            rule_id=resolved_rule_id,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
            channel=channel,
            outcome="silent",
            note=normalized_note,
            reason=str(rule.get("reason") or ""),
            now_ts=moment,
        )

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _expires_at(value: Any, now_ts: int) -> int:
        if value is None:
            return 0
        if isinstance(value, bool):
            raise InitiativeRuleError("initiative_expiry_invalid")
        try:
            minutes = int(round(float(value)))
        except (TypeError, ValueError):
            raise InitiativeRuleError("initiative_expiry_invalid") from None
        if minutes <= 0:
            return 0
        if minutes > MINUTE_CEILING:
            raise InitiativeRuleError("initiative_expiry_invalid")
        return int(now_ts) + minutes * 60

    @staticmethod
    def _text(value: Any, *, limit: int, code: str, required: bool = True) -> str:
        if value is None:
            text = ""
        elif isinstance(value, str):
            text = value.strip()
        else:
            raise InitiativeRuleError(code)
        if required and not text:
            raise InitiativeRuleError(code)
        if len(text) > limit:
            raise InitiativeRuleError(code)
        return text
