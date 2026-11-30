"""Scheduler, wake-up brief and delivery-based settlement for self-scheduled turns."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from companion_v01.conversation.intents import HostJobTurnIntent, HostTurnResult
from companion_v01.channels.qq.delivery.outcomes import summarize_qq_delivery
from companion_v01.initiative import (
    InitiativeOutcomeMixin,
    InitiativeScheduler,
    build_facts,
    render_initiative_brief,
)
from companion_v01.initiative.service import InitiativeRuleService
from companion_v01.store import MemoryStore

NOW = 1_760_000_000
SESSION = "qq_pri_900060006"


class _CareRuntime:
    def __init__(self, snapshot: dict) -> None:
        self._snapshot = snapshot
        self.calls = 0

    def snapshot_for_client(self, **_kwargs):
        self.calls += 1
        return dict(self._snapshot)


class _CareModule:
    def __init__(self, snapshot: dict) -> None:
        self.runtime = _CareRuntime(snapshot)


class _FakeEngine(InitiativeOutcomeMixin):
    def __init__(self, store: MemoryStore, snapshot: dict) -> None:
        self.store = store
        self._module = _CareModule(snapshot)
        self.initiative_scheduler = None

    def get_care_module(self):
        return self._module


class _FakeTurnRequests:
    def __init__(self, *, ok: bool = True, status: str = "accepted", reason: str = "", item_id: str = "item_1"):
        self.ok = ok
        self.status = status
        self.reason = reason
        self.item_id = item_id
        self.intents: list[HostJobTurnIntent] = []

    async def submit(self, intent):
        self.intents.append(intent)
        if self.ok:
            return HostTurnResult(True, self.status, "", "queued", self.item_id)
        return HostTurnResult(False, self.status, self.reason)


class _FakeRefs:
    def __init__(self, reference: str = "acr1.test.reference") -> None:
        self.reference = reference
        self.calls: list[dict] = []

    def issue_qq(self, **kwargs):
        self.calls.append(dict(kwargs))
        return self.reference

    def issue_desktop(self, **kwargs):
        self.calls.append(dict(kwargs))
        return "acr1.test.desktop"


class _FakeInbox:
    def __init__(self, statuses: dict[str, str] | None = None) -> None:
        self.statuses = dict(statuses or {})

    def get(self, item_id: str):
        status = self.statuses.get(str(item_id))
        if status is None:
            return None
        return SimpleNamespace(item_id=str(item_id), status=status)


class _FakeGateway:
    master_qq = "900060006"


def _run(coro):
    return asyncio.run(coro)


class InitiativeSchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self._tmp.name))
        self.service = InitiativeRuleService(store=self.store)
        self.engine = _FakeEngine(
            self.store, {"enabled": True, "hunger": 20, "energy": 90, "affection": 100}
        )
        self.requests = _FakeTurnRequests()
        self.refs = _FakeRefs()
        self.inbox = _FakeInbox()
        self.scheduler = InitiativeScheduler(
            engine=self.engine,
            store=self.store,
            service=self.service,
            turn_requests=self.requests,
            conversation_refs=self.refs,
            qq_gateway=_FakeGateway(),
            inbox_store=self.inbox,
        )
        self.engine.initiative_scheduler = self.scheduler

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # -- helpers -----------------------------------------------------------

    def _add_rule(
        self,
        *,
        session_id: str = SESSION,
        character_pack_id: str = "cecilia",
        channel: str = "qq_private",
        persistence: str = "once",
        trigger: dict | None = None,
        reason: str = "中午没吃东西，下午会饿",
        intent: str = "问他要不要一起吃饭",
        now_ts: int | None = None,
        **kwargs,
    ):
        return self.service.add_rule(
            profile_user_id="master",
            session_id=session_id,
            character_pack_id=character_pack_id,
            channel=channel,
            trigger=trigger
            or {"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
            reason=reason,
            intent=intent,
            persistence=persistence,
            now_ts=NOW - 3600 if now_ts is None else now_ts,
            **kwargs,
        )

    def _enable(self, *, session_id: str = SESSION, character_pack_id: str = "cecilia", channel: str = "qq_private"):
        self.service.set_enabled(
            profile_user_id="master",
            session_id=session_id,
            character_pack_id=character_pack_id,
            channel=channel,
            enabled=True,
            now_ts=NOW - 10,
        )

    def _rule(self, rule_id: str, *, session_id: str = SESSION, character_pack_id: str = "cecilia", channel: str = "qq_private"):
        return self.store.get_initiative_rule(
            profile_user_id="master",
            session_id=session_id,
            character_pack_id=character_pack_id,
            channel=channel,
            rule_id=rule_id,
        )

    def _decisions(self, *, session_id: str = SESSION):
        return self.store.list_initiative_decisions(
            profile_user_id="master",
            session_id=session_id,
            character_pack_id="cecilia",
            channel="qq_private",
        )

    def _deliver(self, intent: HostJobTurnIntent, delivery: dict, *, now_ts: int = NOW + 5):
        return self.engine._note_initiative_turn_outcome(
            payload={
                "initiative_rule_id": intent.initiative_rule_id,
                "initiative_fire": dict(intent.initiative_fire or {}),
            },
            delivery=delivery,
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            now_ts=now_ts,
        )

    def _fire_once(self, *, now_ts: int = NOW) -> HostJobTurnIntent:
        _run(self.scheduler.tick(now_ts=now_ts))
        self.assertEqual(len(self.requests.intents), 1, "expected exactly one wake-up")
        return self.requests.intents[0]

    # -- switch and channel boundaries ------------------------------------

    def test_disabled_session_never_wakes(self) -> None:
        self._add_rule()
        summary = _run(self.scheduler.tick(now_ts=NOW))
        self.assertEqual(summary["fired"], 0)
        self.assertEqual(self.requests.intents, [])

    def test_enable_switch_roundtrip(self) -> None:
        self.assertFalse(
            self.service.is_enabled(
                profile_user_id="master",
                session_id=SESSION,
                character_pack_id="cecilia",
                channel="qq_private",
            )
        )
        self._enable()
        self.assertTrue(
            self.service.is_enabled(
                profile_user_id="master",
                session_id=SESSION,
                character_pack_id="cecilia",
                channel="qq_private",
            )
        )

    def test_group_scope_is_never_woken(self) -> None:
        group = "qq_group_shared_123456"
        self._add_rule(session_id=group)
        self._enable(session_id=group)
        summary = _run(self.scheduler.tick(now_ts=NOW))
        self.assertEqual(summary["fired"], 0)
        self.assertEqual(self.requests.intents, [])

    def test_desktop_rules_use_desktop_reference_not_qq(self) -> None:
        self._add_rule(channel="desktop_pet", session_id=SESSION)
        self._enable(channel="desktop_pet")
        # The QQ switch being on must not borrow the desktop rule either.
        self._enable()
        summary = _run(self.scheduler.tick(now_ts=NOW))
        self.assertEqual(summary["fired"], 1)
        self.assertEqual(self.requests.intents[0].conversation_ref, "acr1.test.desktop")
        self.assertEqual(self.requests.intents[0].initiative_fire["channel"], "desktop_pet")
        self.assertNotIn("user_id", self.refs.calls[0])

    def test_only_the_enabled_character_wakes(self) -> None:
        mine = self._add_rule(character_pack_id="cecilia", reason="圣女自己的规则")
        other_rule = self._add_rule(character_pack_id="other", reason="另一个角色的规则")
        self._enable(character_pack_id="other")
        summary = _run(self.scheduler.tick(now_ts=NOW))
        self.assertEqual(summary["fired"], 1)
        self.assertEqual(self.requests.intents[0].initiative_rule_id, other_rule["rule_id"])
        self.assertEqual(self._rule(mine["rule_id"])["fire_count"], 0)
        self.assertEqual(self._decisions(), [])

    # -- firing ------------------------------------------------------------

    def test_condition_wake_reaches_the_private_turn_path(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()
        self.assertEqual(intent.source, "host.initiative")
        self.assertEqual(intent.turn_kind, "qq_initiative")
        self.assertEqual(intent.initiative_rule_id, rule["rule_id"])
        self.assertEqual(intent.memory_mode, "current_turn")
        self.assertTrue(intent.requires_queue)
        self.assertIn("你当时的理由：中午没吃东西，下午会饿", intent.message)
        self.assertIn("空 utterances 就是沉默", intent.message)
        self.assertEqual(self.refs.calls[0]["user_id"], 900060006)
        self.assertTrue(intent.initiative_fire["decision_id"])
        self.assertEqual(intent.initiative_fire["revision"], rule["revision"])

    def test_failed_admission_keeps_the_rule_armed(self) -> None:
        rule = self._add_rule()
        self._enable()
        self.requests.ok = False
        self.requests.status = "rejected"
        summary = _run(self.scheduler.tick(now_ts=NOW))
        self.assertEqual(summary["fired"], 0)
        stored = self._rule(rule["rule_id"])
        self.assertEqual(stored["state"], "armed")
        self.assertEqual(stored["fire_count"], 0)
        self.assertFalse(stored["edge_state"]["latched"]["0"], "a failed wake must re-arm the edge")
        self.assertEqual([item["outcome"] for item in self._decisions()], ["failed"])

    def test_one_wake_per_session_per_tick(self) -> None:
        self._add_rule(reason="第一条")
        self._add_rule(reason="第二条")
        self._enable()
        summary = _run(self.scheduler.tick(now_ts=NOW))
        self.assertEqual(summary["fired"], 1)
        self.assertEqual(len(self.requests.intents), 1)

    def test_accepted_wake_is_not_submitted_twice_while_pending(self) -> None:
        self._add_rule()
        self._enable()
        self._fire_once()
        summary = _run(self.scheduler.tick(now_ts=NOW + 30))
        self.assertEqual(summary["fired"], 0)
        self.assertEqual(len(self.requests.intents), 1)
        self.assertEqual(self._decisions(), [])
        pending = self.store.list_initiative_pending_fires(
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            channel="qq_private",
        )
        self.assertEqual(len(pending), 1)

    def test_stale_pending_waits_for_a_live_queue_item(self) -> None:
        self._add_rule()
        self._enable()
        self._fire_once()
        self.inbox.statuses["item_1"] = "queued"
        summary = _run(self.scheduler.tick(now_ts=NOW + 5000))
        self.assertEqual(summary["fired"], 0)
        self.assertEqual(len(self.requests.intents), 1)

    def test_lost_queue_item_is_closed_then_retried(self) -> None:
        self._add_rule()
        self._enable()
        self._fire_once()
        # No inbox item at all: the wake-up never made it into the queue.
        summary = _run(self.scheduler.tick(now_ts=NOW + 5000))
        self.assertEqual(summary["fired"], 1)
        self.assertEqual(len(self.requests.intents), 2)
        outcomes = [
            decision["outcome"]
            for decision in self.store.list_initiative_decisions(
                profile_user_id="master",
                session_id=SESSION,
                character_pack_id="cecilia",
                channel="qq_private",
                include_pending=True,
            )
        ]
        self.assertIn("lost", outcomes)

    def test_rules_beyond_one_page_still_get_their_turn(self) -> None:
        from companion_v01.initiative import scheduler as scheduler_module

        original = scheduler_module.RULE_PAGE_SIZE
        scheduler_module.RULE_PAGE_SIZE = 10
        try:
            for index in range(24):
                self._add_rule(
                    trigger={"kind": "timer", "after_minutes": 600},
                    reason=f"以后再说 {index}",
                    now_ts=NOW - 3600 + index,
                )
            due = self._add_rule(
                trigger={"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
                reason="真的饿了",
                now_ts=NOW - 100,
            )
            self._enable()
            summary = _run(self.scheduler.tick(now_ts=NOW))
            self.assertEqual(summary["fired"], 1)
            self.assertEqual(self.requests.intents[0].initiative_rule_id, due["rule_id"])
        finally:
            scheduler_module.RULE_PAGE_SIZE = original

    def test_expired_rule_never_wakes(self) -> None:
        rule = self._add_rule(expires_in_minutes=1, now_ts=NOW - 600)
        self._enable()
        summary = _run(self.scheduler.tick(now_ts=NOW))
        self.assertGreaterEqual(summary["expired"], 1)
        self.assertEqual(summary["fired"], 0)
        self.assertEqual(self._rule(rule["rule_id"])["state"], "expired")

    # -- persistent conditions re-arm (review issue 1) ---------------------

    def test_recovered_persistent_condition_fires_again(self) -> None:
        rule = self._add_rule(persistence="persistent")
        self._enable()
        first = self._fire_once()
        self._deliver(
            first,
            {"frame": {}, "send_result": {"ok": True}, "reply_messages": ["我先吃点东西啦。"]},
        )
        self.assertEqual(self._rule(rule["rule_id"])["state"], "armed")

        # Still hungry: the latch holds, so no second wake at the same crossing.
        summary = _run(self.scheduler.tick(now_ts=NOW + 60))
        self.assertEqual(summary["fired"], 0)

        # He feeds me: the condition turns false and must persist that unlatching.
        self.engine._module.runtime._snapshot["hunger"] = 55
        summary = _run(self.scheduler.tick(now_ts=NOW + 120))
        self.assertEqual(summary["fired"], 0)
        self.assertFalse(self._rule(rule["rule_id"])["edge_state"]["latched"]["0"])

        # It drops again: a fresh crossing has to wake me a second time.
        self.engine._module.runtime._snapshot["hunger"] = 12
        summary = _run(self.scheduler.tick(now_ts=NOW + 180))
        self.assertEqual(summary["fired"], 1)
        self.assertEqual(len(self.requests.intents), 2)

    # -- composite timers (review issue 4) --------------------------------

    def test_timer_inside_all_becomes_due(self) -> None:
        rule = self._add_rule(
            trigger={
                "kind": "all",
                "of": [
                    {"kind": "timer", "after_minutes": 5},
                    {"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
                ],
            },
            now_ts=NOW,
        )
        self._enable()
        early = _run(self.scheduler.tick(now_ts=NOW + 60))
        self.assertEqual(early["fired"], 0)
        late = _run(self.scheduler.tick(now_ts=NOW + 6 * 60))
        self.assertEqual(late["fired"], 1)
        self.assertEqual(self.requests.intents[0].initiative_rule_id, rule["rule_id"])

    # -- settlement --------------------------------------------------------

    def test_spoken_wake_closes_a_once_rule(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()
        result = self._deliver(
            intent,
            {
                "frame": {},
                "send_result": {"ok": True},
                "reply_messages": ["晚饭想吃什么？我这边有乌冬面。"],
            },
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["outcome"], "spoke")
        stored = self._rule(rule["rule_id"])
        self.assertEqual(stored["state"], "fired")
        self.assertEqual(stored["fire_count"], 1)
        decisions = self._decisions()
        self.assertEqual([item["outcome"] for item in decisions], ["spoke"])
        self.assertIn("乌冬面", decisions[0]["note"])

    def test_partial_delivery_advances_persistent_timer_instead_of_five_minute_retry(self):
        rule = self._add_rule(persistence="persistent", now_ts=NOW - 180 * 60, trigger={
            "kind": "all", "of": [
                {"kind": "timer", "after_minutes": 180},
                {"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
            ],
        })
        self._enable()
        intent = self._fire_once()
        delivery = {"frame": {}, "model_status": "completed", "final_frame_received": True,
            "reply_messages": ["下午好。"], "send_result": {"ok": False,
                "text_result": {"ok": True, "results": [{"ok": True, "status": "sent"}]},
                "voice_result": {"ok": False, "reason": "voice_synthesis_failed", "results": []}}}
        delivery["delivery_summary"] = summarize_qq_delivery(delivery)
        result = self._deliver(intent, delivery)
        self.assertEqual(result["outcome"], "spoke")
        stored = self._rule(rule["rule_id"])
        self.assertEqual(stored["state"], "armed")
        self.assertEqual(stored["fire_count"], 1)
        self.assertEqual(stored["due_at"], NOW + 180 * 60)
        self.assertEqual(self.scheduler.snapshot()["retry_backoff_count"], 0)
        for elapsed in (60, 306, 360, 180 * 60 - 1):
            self.assertEqual(_run(self.scheduler.tick(now_ts=NOW + elapsed))["fired"], 0)
        self.assertEqual(len(self.requests.intents), 1)
        self.assertEqual(_run(self.scheduler.tick(now_ts=NOW + 180 * 60))["fired"], 1)

    def test_silence_keeps_a_persistent_rule_armed(self) -> None:
        rule = self._add_rule(persistence="persistent")
        self._enable()
        intent = self._fire_once()
        result = self._deliver(
            intent,
            {"frame": {}, "send_result": {"ok": True, "reason": "deliberate_silence"}, "reply_messages": []},
        )
        self.assertEqual(result["outcome"], "silent")
        stored = self._rule(rule["rule_id"])
        self.assertEqual(stored["state"], "armed")
        self.assertTrue(stored["edge_state"]["latched"]["0"])
        self.assertEqual(self._decisions()[0]["outcome"], "silent")

    def test_silence_ends_a_once_rule_without_leaving_a_bubble(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()
        result = self._deliver(
            intent,
            {"frame": {}, "send_result": {"ok": True}, "reply_messages": []},
        )
        self.assertEqual(result["outcome"], "silent")
        self.assertEqual(self._rule(rule["rule_id"])["state"], "fired")

    def test_transport_failure_consumes_nothing(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()
        result = self._deliver(
            intent,
            {"frame": {}, "send_result": {"ok": False, "reason": "qq_http_500"}, "reply_messages": []},
        )
        self.assertEqual(result["outcome"], "failed")
        stored = self._rule(rule["rule_id"])
        self.assertEqual(stored["state"], "armed")
        self.assertEqual(stored["fire_count"], 0)
        self.assertEqual(self._decisions()[0]["outcome"], "failed")
        # The backoff stops an immediate retry, but it does retry later.
        self.assertEqual(_run(self.scheduler.tick(now_ts=NOW + 30))["fired"], 0)
        self.assertEqual(_run(self.scheduler.tick(now_ts=NOW + 306))["fired"], 1)

    def test_provider_failure_is_not_mistaken_for_silence(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()
        result = self._deliver(
            intent,
            {
                "frame": {"_transient_final_failure": True, "error": "provider_timeout"},
                "send_result": {"ok": True},
                "reply_messages": [],
            },
        )
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(self._rule(rule["rule_id"])["state"], "armed")

    def test_stopped_turn_is_not_mistaken_for_silence(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()
        result = self._deliver(
            intent,
            {"frame": {"_turn_stopped": True}, "send_result": {"ok": True}, "reply_messages": []},
        )
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(self._rule(rule["rule_id"])["state"], "armed")

    def test_editing_a_rule_supersedes_a_queued_wake(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()
        self.service.update_rule(
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id=rule["rule_id"],
            reason="改成问他吃了没",
            now_ts=NOW + 10,
        )
        check = self.engine.initiative_wake_is_current(
            payload={
                "initiative_rule_id": intent.initiative_rule_id,
                "initiative_fire": dict(intent.initiative_fire or {}),
            },
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            now_ts=NOW + 20,
        )
        self.assertFalse(check["ok"])
        self.assertEqual(check["reason"], "initiative_rule_changed")

    def test_switching_off_supersedes_a_queued_wake(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()
        self.service.set_enabled(
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            channel="qq_private",
            enabled=False,
            now_ts=NOW + 10,
        )
        check = self.engine.initiative_wake_is_current(
            payload={
                "initiative_rule_id": intent.initiative_rule_id,
                "initiative_fire": dict(intent.initiative_fire or {}),
            },
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            now_ts=NOW + 20,
        )
        self.assertEqual(check["reason"], "initiative_switch_off")
        self.assertEqual(self._rule(rule["rule_id"])["state"], "armed")

    def test_untouched_rule_still_passes_the_guard(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()
        check = self.engine.initiative_wake_is_current(
            payload={
                "initiative_rule_id": intent.initiative_rule_id,
                "initiative_fire": dict(intent.initiative_fire or {}),
            },
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            now_ts=NOW + 20,
        )
        self.assertTrue(check["ok"])
        self.assertTrue(check["applicable"])
        self.assertEqual(rule["rule_id"], intent.initiative_rule_id)

    def test_decide_note_is_not_overwritten_by_settlement(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()
        self.service.decide(
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id=rule["rule_id"],
            note="他说要去开会，现在大概还在忙",
            now_ts=NOW + 3,
        )
        self._deliver(
            intent,
            {"frame": {}, "send_result": {"ok": True}, "reply_messages": []},
        )
        decisions = self._decisions()
        self.assertEqual(len(decisions), 1)
        self.assertIn("开会", decisions[0]["note"])

    def test_settlement_ignores_ordinary_turns(self) -> None:
        result = self.engine._note_initiative_turn_outcome(
            payload={},
            delivery={"frame": {}, "send_result": {"ok": True}, "reply_messages": ["普通回复"]},
            profile_user_id="master",
            session_id=SESSION,
            now_ts=NOW,
        )
        self.assertEqual(result, {})

    def test_unreadable_rule_refuses_to_speak_without_consuming_it(self) -> None:
        rule = self._add_rule()
        self._enable()
        intent = self._fire_once()

        class _BrokenStore:
            def get_initiative_rule(self, **_kwargs):
                raise RuntimeError("disk gone")

        broken = _FakeEngine(_BrokenStore(), {})
        check = broken.initiative_wake_is_current(
            payload={
                "initiative_rule_id": intent.initiative_rule_id,
                "initiative_fire": dict(intent.initiative_fire or {}),
            },
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            now_ts=NOW + 20,
        )
        self.assertFalse(check["ok"])
        self.assertEqual("initiative_rule_unreadable", check["reason"])
        # Nothing was consumed: the rule is still armed and the wake still pending.
        stored = self.store.get_initiative_rule(
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id=rule["rule_id"],
        )
        self.assertEqual("armed", stored["state"])
        pending = self.store.list_initiative_pending_fires(
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            channel="qq_private",
        )
        self.assertEqual(1, len(pending))


class InitiativeFactsTests(unittest.TestCase):
    def test_facts_cover_vitals_clock_and_recency(self) -> None:
        facts = build_facts(
            now_ts=NOW,
            care={"enabled": True, "hunger": 88, "energy": 100, "affection": 100},
            message_times={
                "last_user_at": NOW - 7200,
                "last_own_at": NOW - 60,
                "unanswered_own_messages": 2,
            },
        )
        self.assertEqual(facts["hunger"], 88)
        self.assertEqual(facts["minutes_since_user_message"], 120)
        self.assertEqual(facts["minutes_since_own_message"], 1)
        self.assertEqual(facts["unanswered_own_messages"], 2)
        self.assertIn("hour_of_day", facts)
        self.assertIn("weekday", facts)

    def test_missing_care_leaves_facts_out_instead_of_guessing(self) -> None:
        facts = build_facts(now_ts=NOW, care=None, message_times={})
        self.assertNotIn("hunger", facts)
        self.assertNotIn("minutes_since_user_message", facts)


class WakeBriefTests(unittest.TestCase):
    def test_assistant_memory_metadata_keeps_the_reason(self) -> None:
        from companion_v01.agent.turns.finalization import _with_initiative_metadata

        turn = SimpleNamespace(
            request=SimpleNamespace(
                payload={
                    "initiative_rule_id": "rule_1",
                    "initiative_fire": {"reason": "他今天一直没说话"},
                    "data": {"trigger": "条件 hunger 低于 30"},
                }
            )
        )
        metadata = _with_initiative_metadata({"response_emotion": "normal"}, turn)
        self.assertEqual(metadata["response_emotion"], "normal")
        self.assertEqual(metadata["initiative"]["rule_id"], "rule_1")
        self.assertEqual(metadata["initiative"]["reason"], "他今天一直没说话")
        self.assertIn("hunger", metadata["initiative"]["trigger"])
        plain = _with_initiative_metadata({}, SimpleNamespace(request=SimpleNamespace(payload={})))
        self.assertEqual(plain, {})

    def test_brief_replays_reason_and_keeps_silence_open(self) -> None:
        brief = render_initiative_brief(
            rule={
                "trigger": {"kind": "clock", "at": "22:30", "repeat": "daily"},
                "reason": "他今天话很少",
                "intent": "问问他是不是累了",
                "created_at": NOW - 86400,
            },
            facts={"minutes_since_user_message": 200, "unanswered_own_messages": 0},
            now_ts=NOW,
            recent_decisions=[{"outcome": "silent", "note": "他在上课", "created_at": NOW - 7200}],
        )
        self.assertIn("他今天话很少", brief)
        self.assertIn("问问他是不是累了", brief)
        self.assertIn("决定不打扰：他在上课", brief)
        self.assertIn("距离他上次开口", brief)
        self.assertIn("空 utterances 就是沉默", brief)


if __name__ == "__main__":
    unittest.main()
