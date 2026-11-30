"""Run armed rules: evaluate, wake myself, and leave the outcome to the turn.

The scheduler never composes a message and never decides what to say. It only
answers two questions per tick: is a rule due, and has this conversation asked
for wake-ups at all. Targets enter the original channel or working-Agent queue. An
activity definition may prepare real sources before waking.

Boundaries this file keeps:
- QQ private and desktop only. QQ group sessions remain refused.
- A conversation with the switch off keeps its rules but never wakes.
- A failed wake consumes nothing: the rule stays armed and retries later.
- A submitted wake leaves a pending record, so a long queue wait cannot be
  mistaken for a lost wake-up and submitted twice.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Iterator

from ..conversation.intents import HostJobTurnIntent, HostTurnResult
from .evaluation import advance_schedule, earliest_due, evaluate_trigger
from .facts import build_facts
from .rules import CHANNEL_QQ_PRIVATE, CHANNEL_DESKTOP, describe_trigger
from .wake import render_initiative_brief
from ..tools.protocol.references import object_reference
from .service import GOAL_BINDING_KEY, WAKE_CONTEXT_KEY, goal_binding_reason, rule_execution_options, rule_goal_id

INITIATIVE_TURN_KIND = "qq_initiative"
DEFAULT_INTERVAL_SECONDS = 60.0
# How long a submitted wake-up may stay silent before we start asking the queue
# whether it is still waiting. Only an item that is really gone becomes a retry.
INFLIGHT_TTL_SECONDS = 900
RETRY_BACKOFF_SECONDS = 300
RULE_PAGE_SIZE = 50
SCOPE_PAGE_SIZE = 100


def _is_qq_private(session_id: str) -> bool:
    text = str(session_id or "").strip()
    return text == "master" or text.startswith("qq_pri_")


def _qq_user_id(session_id: str, gateway: Any) -> int:
    text = str(session_id or "").strip()
    if text.startswith("qq_pri_"):
        candidate = text.removeprefix("qq_pri_")
        if candidate.isdigit():
            return int(candidate)
    master_qq = str(getattr(gateway, "master_qq", "") or "").strip()
    if text == "master" and master_qq.isdigit():
        return int(master_qq)
    return 0


class InitiativeScheduler:
    """Tick armed rules and hand due ones to their explicit execution target."""

    def __init__(
        self,
        *,
        engine: Any,
        store: Any,
        service: Any,
        turn_requests: Any,
        conversation_refs: Any,
        qq_gateway: Any,
        inbox_store: Any = None,
        logger: logging.Logger | None = None,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        activity_adapter: Any = None,
    ) -> None:
        self.engine = engine
        self.activity_adapter = activity_adapter
        self.store = store
        self.service = service
        self.turn_requests = turn_requests
        self.conversation_refs = conversation_refs
        self.qq_gateway = qq_gateway
        self.inbox_store = inbox_store
        self.logger = logger or logging.getLogger("akane.initiative")
        self.interval_seconds = max(5.0, float(interval_seconds))
        self._task: asyncio.Task[Any] | None = None
        self._closing = False
        self._stop = asyncio.Event()
        self._retry_after: dict[tuple[str, int], float] = {}
        self._lock = asyncio.Lock()
        self._counters = {"ticks": 0, "fired": 0, "skipped": 0, "failed": 0}

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._closing = False
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="initiative-scheduler")

    async def close(self, *, timeout: float = 5.0) -> dict[str, Any]:
        self._closing = True
        self._stop.set()
        task = self._task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            except asyncio.TimeoutError:
                return {"status": "draining", "reason": "initiative_tick_in_progress"}
        self._task = None
        return {"status": "stopped", "counters": dict(self._counters)}

    def snapshot(self) -> dict[str, Any]:
        return {
            "running": bool(self._task is not None and not self._task.done()),
            "interval_seconds": self.interval_seconds,
            "retry_backoff_count": len(self._retry_after),
            "counters": dict(self._counters),
        }

    def note_retry(self, rule_id: str, *, revision: int, now_ts: int | None = None) -> None:
        """Back off this rule revision after an unsuccessful wake attempt."""
        key = str(rule_id or "").strip()
        if key:
            self._retry_after[(key, revision)] = int(now_ts or _now()) + RETRY_BACKOFF_SECONDS

    async def _loop(self) -> None:
        while not self._closing:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                self.logger.exception("initiative tick failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                pass

    # -- one evaluation pass ----------------------------------------------

    async def tick(self, *, now_ts: int | None = None) -> dict[str, Any]:
        """Evaluate every armed scope once and wake at most one rule per scope."""
        async with self._lock:
            moment = int(now_ts or _now())
            self._drop_expired_retries(moment)
            summary = {"evaluated": 0, "fired": 0, "skipped": 0, "failed": 0, "expired": 0}
            if self.activity_adapter is not None:
                retries = await asyncio.to_thread(self.activity_adapter.reconcile, now_ts=moment)
                for rule_id, revision in retries:
                    self.note_retry(rule_id, revision=revision, now_ts=moment)
            self._counters["ticks"] += 1
            try:
                summary["expired"] = int(self.store.expire_initiative_rules(now_ts=moment) or 0)
            except Exception:
                self.logger.warning("initiative rule expiry failed", exc_info=False)
            for scope in self._iter_scopes():
                if str(scope.get("channel") or "") not in {CHANNEL_QQ_PRIVATE, CHANNEL_DESKTOP}:
                    continue
                if scope["channel"] == CHANNEL_QQ_PRIVATE and not _is_qq_private(scope.get("session_id", "")):
                    continue
                if not self.store.get_initiative_enabled(
                    profile_user_id=scope["profile_user_id"],
                    session_id=scope["session_id"],
                    character_pack_id=scope["character_pack_id"],
                    channel=scope["channel"],
                ):
                    continue
                pending = {row["rule_id"]: row for row in self._pending_fires(scope)}
                for pending_rule_id, row in list(pending.items()):
                    # A wake-up that vanished from the queue must not block its
                    # rule forever: forget it, and let the edge cross again.
                    if self._is_waiting(scope, row, moment):
                        continue
                    pending.pop(pending_rule_id, None)
                facts: dict[str, Any] | None = None
                for record in self._iter_rules(scope):
                    summary["evaluated"] += 1
                    rule_id = str(record.get("rule_id") or "")
                    if goal_binding_reason(record, self.service.goal_service, **scope):
                        summary["skipped"] += 1
                        continue
                    # Decide before evaluating, never after: persisting a fresh
                    # latch for a wake-up we are not allowed to send would spend
                    # the crossing without ever speaking.
                    if moment < self._retry_after.get((rule_id, int(record["revision"])), 0):
                        summary["skipped"] += 1
                        continue
                    if rule_id in pending:
                        summary["skipped"] += 1
                        continue
                    if facts is None:
                        facts = self._facts(scope, moment)
                    evaluation = evaluate_trigger(
                        record.get("trigger") or {},
                        facts,
                        now_ts=moment,
                        last_fired_at=int(record.get("last_fired_at") or 0),
                        edge_state=record.get("edge_state") or {},
                        fallback_due=int(record.get("due_at") or 0),
                    )
                    if evaluation.state_changed and evaluation.observable:
                        # Re-arming is a real state change: without this write a
                        # persistent condition could only ever fire once.
                        try:
                            saved = self.store.save_initiative_rule_edge(
                                profile_user_id=scope["profile_user_id"],
                                session_id=scope["session_id"],
                                character_pack_id=scope["character_pack_id"],
                                channel=scope["channel"],
                                rule_id=rule_id,
                                expected_revision=int(record["revision"]),
                                edge_state=evaluation.edge_state,
                                due_at=evaluation.next_due_at,
                                now_ts=moment,
                            )
                            if not saved:
                                continue
                            record["edge_state"] = evaluation.edge_state
                        except Exception:
                            self.logger.warning(
                                "initiative edge state not saved: rule=%s", rule_id, exc_info=False
                            )
                            continue
                    if not evaluation.matched:
                        continue
                    outcome = await self._fire(
                        scope=scope,
                        record=record,
                        facts=facts,
                        evaluation=evaluation,
                        now_ts=moment,
                    )
                    if outcome == "accepted":
                        summary["fired"] += 1
                        break
                    summary["failed" if outcome == "failed" else "skipped"] += 1
            for key in ("fired", "skipped", "failed"):
                self._counters[key] += summary[key]
            return summary

    # -- paged reads -------------------------------------------------------

    def _iter_scopes(self) -> Iterator[dict[str, str]]:
        after: tuple[str, str, str, str] | None = None
        while True:
            page = self.store.list_initiative_scopes(limit=SCOPE_PAGE_SIZE, after=after)
            if not page:
                return
            yield from page
            last = page[-1]
            after = (last["profile_user_id"], last["session_id"], last["character_pack_id"], last["channel"])
            if len(page) < SCOPE_PAGE_SIZE:
                return

    def _iter_rules(self, scope: dict[str, str]) -> Iterator[dict[str, Any]]:
        after: tuple[int, str] | None = None
        while True:
            page = self.store.list_initiative_rules(
                profile_user_id=scope["profile_user_id"],
                session_id=scope["session_id"],
                character_pack_id=scope["character_pack_id"],
                channel=scope["channel"],
                states=["armed"],
                after=after,
                limit=RULE_PAGE_SIZE,
            )
            if not page:
                return
            yield from page
            last = page[-1]
            after = (int(last.get("created_at") or 0), str(last.get("rule_id") or ""))
            if len(page) < RULE_PAGE_SIZE:
                return

    def _pending_fires(self, scope: dict[str, str]) -> list[dict[str, Any]]:
        return self.store.list_initiative_pending_fires(
            profile_user_id=scope["profile_user_id"],
            session_id=scope["session_id"],
            character_pack_id=scope["character_pack_id"],
            channel=scope["channel"],
        )

    # -- internals ---------------------------------------------------------

    def _submit_agent_wake(self, intent, wake_context):
        """The Agent application boundary owns idle admission and receipt identity."""
        messages = getattr(self.engine, "agent_messages", None)
        if messages is None:
            return HostTurnResult(False, "rejected", "initiative_agent_unavailable")
        return messages.submit_initiative_wake(intent, wake_context=wake_context)

    def _drop_expired_retries(self, now_ts: int) -> None:
        for key, ready_at in list(self._retry_after.items()):
            if now_ts >= ready_at:
                self._retry_after.pop(key, None)

    def _queue_item_status(self, item_id: str) -> str | None:
        getter = getattr(self.inbox_store, "get", None) if self.inbox_store is not None else None
        if not callable(getter) or not item_id:
            return None
        try:
            item = getter(item_id)
        except Exception:
            self.logger.warning("initiative queue status unavailable", exc_info=False)
            return None
        return str(getattr(item, "status", "") or "")

    def _is_waiting(self, scope: dict[str, str], pending: dict[str, Any], now_ts: int) -> bool:
        """Answer whether one submitted wake-up is still on its way."""
        sent_at = int(pending.get("created_at") or 0)
        if now_ts - sent_at <= INFLIGHT_TTL_SECONDS:
            return True
        item_id = str(pending.get("item_id") or "")
        try:
            record = self.store.get_initiative_rule(**scope, rule_id=pending["rule_id"])
            wake_context = (record.get("execution") or {}).get(WAKE_CONTEXT_KEY) or {}
            if wake_context.get("agent_id"):
                messages = getattr(self.engine, "agent_messages", None)
                if messages is None or messages.initiative_wake_is_waiting(item_id, wake_context=wake_context):
                    return True
                self._close(scope=scope, rule_id=pending["rule_id"], revision=None,
                    decision_id=pending["decision_id"], outcome="lost", now_ts=now_ts)
                return False
        except Exception:
            self.logger.warning("initiative wake status unavailable", exc_info=False)
            return True
        status = self._queue_item_status(item_id)
        if status is None or status in {"queued", "claimed", "processing", "running", "paused", "unknown"}:
            # Still waiting in a long queue: never submit a second copy.
            return True
        self._close(
            scope=scope, rule_id=pending["rule_id"], revision=None,
            decision_id=pending["decision_id"], outcome="lost", now_ts=now_ts,
        )
        return False

    def _close(
        self, *, scope: dict[str, str], rule_id: str, revision: int | None,
        decision_id: str, outcome: str, now_ts: int,
    ) -> None:
        self.store.settle_initiative_fire(
            **scope, rule_id=rule_id, expected_revision=revision,
            decision_id=decision_id, outcome=outcome, now_ts=now_ts,
        )

    def _release_latch(self, scope: dict[str, str], rule_id: str, revision: int, now_ts: int) -> None:
        """Let a failed wake-up cross the same edge again next tick."""
        try:
            self.store.clear_initiative_rule_latch(
                profile_user_id=scope["profile_user_id"],
                session_id=scope["session_id"],
                character_pack_id=scope["character_pack_id"],
                channel=scope["channel"],
                rule_id=str(rule_id),
                expected_revision=revision,
                now_ts=now_ts,
            )
        except Exception:
            self.logger.warning("initiative latch not released: %s", rule_id, exc_info=False)

    def _facts(self, scope: dict[str, str], now_ts: int) -> dict[str, Any]:
        care = None
        try:
            module = self.engine.get_care_module()
            runtime = getattr(module, "runtime", None)
            if runtime is not None:
                is_qq = scope["channel"] == CHANNEL_QQ_PRIVATE
                user_id = _qq_user_id(scope["session_id"], self.qq_gateway) if is_qq else 0
                care = runtime.snapshot_for_client(
                    profile_user_id=scope["profile_user_id"],
                    conversation_id=scope["session_id"],
                    character_pack_id=scope["character_pack_id"],
                    client_mode="qq_text" if is_qq else "desktop_pet",
                    relation_user_id=f"qq:{user_id}" if user_id else scope["profile_user_id"],
                    now_ms=now_ts * 1000,
                )
        except Exception:
            self.logger.warning("initiative care snapshot unavailable", exc_info=False)
            care = None
        times = None
        try:
            times = self.store.initiative_message_times(
                profile_user_id=scope["profile_user_id"],
                session_id=scope["session_id"],
                character_pack_id=scope["character_pack_id"],
            )
        except Exception:
            self.logger.warning("initiative message times unavailable", exc_info=False)
        return build_facts(now_ts=now_ts, care=care, message_times=times)

    async def _fire(
        self,
        *,
        scope: dict[str, str],
        record: dict[str, Any],
        facts: dict[str, Any],
        evaluation: Any,
        now_ts: int,
    ) -> str:
        rule_id = str(record.get("rule_id") or "")
        revision = int(record["revision"])
        user_id = _qq_user_id(scope["session_id"], self.qq_gateway)
        wake_context = (record.get("execution") or {}).get(WAKE_CONTEXT_KEY) or {}
        agent_id = str(wake_context.get("agent_id") or "")
        if scope["channel"] == CHANNEL_QQ_PRIVATE and user_id <= 0:
            self.note_retry(rule_id, revision=revision, now_ts=now_ts)
            self._release_latch(scope, rule_id, revision, now_ts)
            return "skipped"
        try:
            if scope["channel"] == CHANNEL_DESKTOP:
                reference = str(wake_context.get("conversation_ref") or "")
                coordinates = wake_context.get("parent_coordinates") if agent_id else scope
                if agent_id and (agent_id != scope["profile_user_id"] or agent_id != scope["session_id"]):
                    raise ValueError("initiative_agent_scope_mismatch")
                if reference:
                    resolved = self.conversation_refs.resolve(reference)
                    if not resolved or resolved.get("channel") != CHANNEL_DESKTOP:
                        raise ValueError("initiative_conversation_mismatch")
                    identity = (resolved.get("profile"), resolved.get("session"))
                    policy = getattr(self.engine, "owner_private_policy", None)
                    if policy is not None:
                        identity = policy.resolve({"user_id": resolved["session"],
                            "real_user_id": resolved["profile"], "_memory_desktop_ref": reference,
                            "client_mode": CHANNEL_DESKTOP}, character=resolved["character"]).memory_identity
                    if identity != (coordinates["profile_user_id"], coordinates["session_id"]) or (
                            resolved["character"] != coordinates["character_pack_id"]):
                        raise ValueError("initiative_conversation_mismatch")
                elif agent_id:
                    raise ValueError("initiative_agent_reference_required")
                else:
                    reference = self.conversation_refs.issue_desktop(profile_user_id=scope["profile_user_id"],
                        session_id=scope["session_id"], character_pack_id=scope["character_pack_id"])
            else:
                reference = self.conversation_refs.issue_qq(
                    profile_user_id=scope["profile_user_id"], session_id=scope["session_id"],
                    character_pack_id=scope["character_pack_id"], user_id=user_id)
        except Exception:
            self.note_retry(rule_id, revision=revision, now_ts=now_ts)
            self._release_latch(scope, rule_id, revision, now_ts)
            self.logger.exception("initiative conversation reference unavailable")
            return "failed"
        if not reference:
            self.note_retry(rule_id, revision=revision, now_ts=now_ts)
            self._release_latch(scope, rule_id, revision, now_ts)
            return "failed"
        trigger = record.get("trigger") or {}
        next_due = 0
        edge_state = dict(evaluation.edge_state or {})
        if str(record.get("persistence") or "once") == "persistent":
            advanced = advance_schedule(trigger, edge_state.get("due"), now_ts)
            edge_state["due"] = advanced
            next_due = earliest_due(advanced)
        decision = self.store.record_initiative_decision(
            rule_id=rule_id,
            profile_user_id=scope["profile_user_id"],
            session_id=scope["session_id"],
            character_pack_id=scope["character_pack_id"],
            channel=scope["channel"],
            outcome="pending",
            reason=str(record.get("reason") or ""),
            execution={"target": record.get("target", "chat"), "mode": "conversation", "revision": revision,
                       "options": rule_execution_options(record)},
            now_ts=now_ts,
        )
        activity_context = ""
        activity_guidance = ""
        if record.get("target", "chat") != "chat":
            try:
                prepared, activity_guidance = await asyncio.to_thread(self.service.targets.prepare, scope=scope,
                    record={**record, "execution": rule_execution_options(record)}, decision_id=decision["decision_id"])
            except Exception as exc:
                reason = str(exc) if isinstance(exc, ValueError) else "activity_preparation_" + type(exc).__name__
                self.store.settle_initiative_fire(**scope, rule_id=rule_id, expected_revision=revision,
                    decision_id=decision["decision_id"], outcome="failed", note=reason[:200], now_ts=now_ts)
                self.logger.warning("initiative source preparation failed: %s", reason[:200])
                self.note_retry(rule_id, revision=revision, now_ts=now_ts)
                return "failed"
            if not prepared.wake:
                # The platform read may have awaited a rule edit or switch-off.
                # Empty checks have no queued turn whose guard could catch it.
                current = self.engine.initiative_wake_is_current(payload={"initiative_rule_id": rule_id,
                    "initiative_fire": {"decision_id": decision["decision_id"], "revision": revision}},
                    profile_user_id=scope["profile_user_id"], session_id=scope["session_id"],
                    character_pack_id=scope["character_pack_id"], now_ts=max(now_ts, int(_now())))
                if not current["ok"]:
                    return "skipped"
                self.store.settle_initiative_fire(**scope, rule_id=rule_id, expected_revision=revision,
                    decision_id=decision["decision_id"], outcome="silent", note=prepared.silent_note,
                    rule_state="fired" if record["persistence"] == "once" else "armed",
                    next_due_at=next_due, edge_state=edge_state, now_ts=now_ts)
                return "accepted"
            activity_context = prepared.context
        decisions = self.store.list_initiative_decisions(
            profile_user_id=scope["profile_user_id"],
            session_id=scope["session_id"],
            character_pack_id=scope["character_pack_id"],
            channel=scope["channel"],
            limit=3,
        )
        brief_record = record
        if rule_goal_id(record):
            # Only the rendered copy carries an alias; guards and settlement keep
            # the original record, fire payload and queue identity.
            coordinates = {key: scope[key] for key in ("profile_user_id", "session_id", "character_pack_id")}
            brief_record = {**record, "execution": {**record["execution"],
                GOAL_BINDING_KEY: object_reference(getattr(self.engine, "job_store", None), kind="goal",
                    identifier=rule_goal_id(record), coordinates=coordinates)}}
        brief = render_initiative_brief(
            rule=brief_record,
            facts=facts,
            now_ts=now_ts,
            recent_decisions=decisions,
            activity_guidance=activity_guidance,
        )
        if activity_context:
            brief += "\n\n" + activity_context
        fire_payload = {
            "rule_id": rule_id,
            "decision_id": str(decision.get("decision_id") or ""),
            "reason": str(record.get("reason") or ""),
            "sent_at": now_ts,
            "revision": int(record.get("revision") or 1),
            "next_due_at": next_due,
            "edge_state": edge_state,
            "persistence": str(record.get("persistence") or "once"),
            "target": record.get("target", "chat"),
            "options": rule_execution_options(record),
            "channel": scope["channel"],
        }
        intent = HostJobTurnIntent(
            message=brief,
            data={
                "rule_id": rule_id,
                "trigger": describe_trigger(trigger),
                "reason": str(record.get("reason") or ""),
            },
            source="host.initiative",
            event_type="host.initiative.fired",
            conversation_ref=reference,
            trace_id=uuid.uuid4().hex,
            idempotency_key=f"initiative:{rule_id}:{now_ts}",
            requires_queue=True,
            memory_mode="current_turn",
            # Keep the existing deliberate-silence prompt contract on desktop too.
            turn_kind=INITIATIVE_TURN_KIND,
            initiative_rule_id=rule_id,
            initiative_fire=fire_payload,
        )
        try:
            if agent_id:
                result = await asyncio.to_thread(self._submit_agent_wake, intent, wake_context)
            else:
                result = await self.turn_requests.submit(intent)
        except Exception:
            self._close(
                scope=scope, rule_id=rule_id, revision=revision,
                decision_id=str(decision.get("decision_id") or ""), outcome="failed", now_ts=now_ts
            )
            self.note_retry(rule_id, revision=revision, now_ts=now_ts)
            self.logger.exception("initiative wake submission failed")
            return "failed"
        ok = bool(getattr(result, "ok", False))
        status = str(getattr(result, "status", "") or "")
        if not ok or status in ("failed", "rejected"):
            self._close(
                scope=scope, rule_id=rule_id, revision=revision,
                decision_id=str(decision.get("decision_id") or ""), outcome="failed", now_ts=now_ts
            )
            self.note_retry(rule_id, revision=revision, now_ts=now_ts)
            self.logger.info(
                "initiative wake not accepted: rule=%s status=%s reason=%s",
                rule_id,
                status,
                str(getattr(result, "reason", "") or ""),
            )
            return "failed"
        item_id = str(getattr(result, "item_id", "") or "")
        if item_id:
            try:
                self.store.attach_initiative_fire_item(
                    decision_id=str(decision.get("decision_id") or ""), item_id=item_id, now_ts=now_ts
                )
            except Exception:
                self.logger.warning("initiative queue item not recorded", exc_info=False)
        self.logger.info("initiative wake accepted: rule=%s status=%s", rule_id, status)
        return "accepted"


def _now() -> float:
    import time

    return time.time()
