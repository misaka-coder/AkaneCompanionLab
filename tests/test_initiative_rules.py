"""Initiative rule vocabulary, edge latching and SQLite-backed scoping."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from companion_v01.initiative import (
    InitiativeRuleError,
    advance_schedule,
    channel_for_client,
    describe_trigger,
    earliest_due,
    evaluate_trigger,
    initial_due_at,
    initial_due_map,
    normalize_persistence,
    normalize_trigger,
)
from companion_v01.initiative.service import InitiativeRuleService
from companion_v01.store import MemoryStore


def _ts(text: str) -> int:
    return int(datetime.fromisoformat(text).timestamp())


class TriggerNormalizationTests(unittest.TestCase):
    def test_timer_and_clock_are_canonical(self) -> None:
        self.assertEqual(
            normalize_trigger({"kind": "timer", "after_minutes": 90}),
            {"kind": "timer", "after_minutes": 90},
        )
        self.assertEqual(
            normalize_trigger({"kind": "clock", "at": "8:05", "repeat": "daily"}),
            {"kind": "clock", "at": "08:05", "repeat": "daily"},
        )

    def test_condition_rejects_unknown_facts_and_operators(self) -> None:
        with self.assertRaises(InitiativeRuleError):
            normalize_trigger({"kind": "condition", "fact": "money", "op": "below", "value": 10})
        with self.assertRaises(InitiativeRuleError):
            normalize_trigger({"kind": "condition", "fact": "hunger", "op": "matches", "value": 10})
        with self.assertRaises(InitiativeRuleError):
            normalize_trigger({"kind": "condition", "fact": "hunger", "op": "below", "value": 300})

    def test_boolean_fact_only_accepts_equals(self) -> None:
        self.assertEqual(
            normalize_trigger(
                {"kind": "condition", "fact": "work_task_active", "op": "equals", "value": True}
            ),
            {"kind": "condition", "fact": "work_task_active", "op": "equals", "value": True},
        )
        with self.assertRaises(InitiativeRuleError):
            normalize_trigger(
                {"kind": "condition", "fact": "work_task_active", "op": "below", "value": True}
            )

    def test_between_requires_ordered_bounds(self) -> None:
        self.assertEqual(
            normalize_trigger(
                {"kind": "condition", "fact": "hunger", "op": "between", "value": [20, 40]}
            )["value"],
            [20, 40],
        )
        with self.assertRaises(InitiativeRuleError):
            normalize_trigger(
                {"kind": "condition", "fact": "hunger", "op": "between", "value": [40, 20]}
            )

    def test_nested_triggers_are_normalized_recursively(self) -> None:
        normalized = normalize_trigger(
            {
                "kind": "any",
                "of": [
                    {"kind": "clock", "at": "22:00", "repeat": "daily"},
                    {"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
                ],
            }
        )
        self.assertEqual(normalized["kind"], "any")
        self.assertEqual(normalized["of"][0]["at"], "22:00")
        self.assertEqual(normalized["of"][1]["fact"], "hunger")

    def test_persistence_and_description(self) -> None:
        self.assertEqual(normalize_persistence(None), "once")
        self.assertEqual(normalize_persistence("persistent"), "persistent")
        with self.assertRaises(InitiativeRuleError):
            normalize_persistence("forever")
        self.assertIn("30", describe_trigger(
            {"kind": "condition", "fact": "hunger", "op": "below", "value": 30}
        ))

    def test_channel_follows_the_trusted_client_mode(self) -> None:
        self.assertEqual(channel_for_client("qq_text", session_id="master"), "qq_private")
        self.assertEqual(channel_for_client("qq_text", session_id="qq_pri_1"), "qq_private")
        self.assertEqual(channel_for_client("qq_text", session_id="qq_group_shared_9"), "")
        self.assertEqual(channel_for_client("desktop_pet", session_id="master"), "desktop_pet")
        self.assertEqual(channel_for_client("", session_id="master"), "")


class EdgeTriggerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.trigger = normalize_trigger(
            {"kind": "condition", "fact": "hunger", "op": "below", "value": 30}
        )
        self.now = _ts("2026-10-18T10:00:00")

    def _step(self, hunger: int | None, state: dict):
        facts = {} if hunger is None else {"hunger": hunger}
        return evaluate_trigger(self.trigger, facts, now_ts=self.now, edge_state=state)

    def test_crossing_down_fires_once_and_stays_quiet_until_rearmed(self) -> None:
        fired = self._step(29, {})
        self.assertTrue(fired.matched)
        self.assertTrue(fired.state_changed)
        self.assertFalse(self._step(28, fired.edge_state).matched)
        self.assertFalse(self._step(10, fired.edge_state).matched)

    def test_returning_above_threshold_rearms_the_next_crossing(self) -> None:
        fired = self._step(29, {})
        recovered = self._step(45, fired.edge_state)
        self.assertFalse(recovered.matched)
        self.assertTrue(recovered.state_changed)
        self.assertFalse(recovered.edge_state["latched"]["0"])
        self.assertTrue(self._step(29, recovered.edge_state).matched)

    def test_missing_fact_is_unknown_and_never_clears_the_latch(self) -> None:
        fired = self._step(29, {})
        blind = self._step(None, fired.edge_state)
        self.assertFalse(blind.matched)
        self.assertFalse(blind.observable)
        self.assertFalse(blind.state_changed)
        self.assertTrue(blind.edge_state["latched"]["0"])
        # The sensor returns while the condition is still true: still latched.
        self.assertFalse(self._step(20, blind.edge_state).matched)

    def test_above_operator_uses_the_same_latch(self) -> None:
        trigger = normalize_trigger(
            {"kind": "condition", "fact": "energy", "op": "above", "value": 80}
        )
        first = evaluate_trigger(trigger, {"energy": 90}, now_ts=self.now, edge_state={})
        second = evaluate_trigger(
            trigger, {"energy": 95}, now_ts=self.now, edge_state=first.edge_state
        )
        self.assertTrue(first.matched)
        self.assertFalse(second.matched)


class TimeTriggerTests(unittest.TestCase):
    def test_timer_due_at_is_created_at_plus_minutes(self) -> None:
        trigger = normalize_trigger({"kind": "timer", "after_minutes": 30})
        created = _ts("2026-10-18T10:00:00")
        due_map = initial_due_map(trigger, created)
        self.assertEqual(due_map, {"0": created + 1800})
        state = {"due": due_map}
        waiting = evaluate_trigger(trigger, {}, now_ts=created + 60, edge_state=state)
        due = evaluate_trigger(trigger, {}, now_ts=created + 1801, edge_state=state)
        self.assertFalse(waiting.matched)
        self.assertTrue(due.matched)

    def test_daily_clock_rolls_to_tomorrow(self) -> None:
        trigger = normalize_trigger({"kind": "clock", "at": "22:30", "repeat": "daily"})
        created = _ts("2026-10-18T10:00:00")
        due_at = initial_due_at(trigger, created)
        self.assertEqual(datetime.fromtimestamp(due_at).strftime("%Y-%m-%d %H:%M"), "2026-10-18 22:30")
        result = evaluate_trigger(
            trigger, {}, now_ts=due_at + 1, edge_state={"due": initial_due_map(trigger, created)}
        )
        self.assertTrue(result.matched)
        advanced = advance_schedule(trigger, initial_due_map(trigger, created), due_at + 1)
        self.assertEqual(
            datetime.fromtimestamp(earliest_due(advanced)).strftime("%Y-%m-%d %H:%M"),
            "2026-10-19 22:30",
        )

    def test_clock_after_its_time_moves_to_next_day(self) -> None:
        trigger = normalize_trigger({"kind": "clock", "at": "08:00", "repeat": "daily"})
        created = _ts("2026-10-18T10:00:00")
        self.assertEqual(
            datetime.fromtimestamp(initial_due_at(trigger, created)).strftime("%Y-%m-%d %H:%M"),
            "2026-10-19 08:00",
        )

    def test_date_trigger_fires_once_per_day(self) -> None:
        trigger = normalize_trigger({"kind": "date", "month": 3, "day": 9})
        moment = _ts("2027-03-09T12:00:00")
        self.assertTrue(evaluate_trigger(trigger, {}, now_ts=moment).matched)
        self.assertFalse(
            evaluate_trigger(trigger, {}, now_ts=moment, last_fired_at=moment - 3600).matched
        )
        other_day = _ts("2027-03-10T12:00:00")
        self.assertFalse(evaluate_trigger(trigger, {}, now_ts=other_day).matched)

    def test_timer_inside_all_keeps_its_own_due_time(self) -> None:
        trigger = normalize_trigger(
            {
                "kind": "all",
                "of": [
                    {"kind": "timer", "after_minutes": 1},
                    {"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
                ],
            }
        )
        created = _ts("2026-10-18T10:00:00")
        due_map = initial_due_map(trigger, created)
        self.assertEqual(due_map, {"0.0": created + 60})
        state = {"due": due_map}
        early = evaluate_trigger(trigger, {"hunger": 20}, now_ts=created + 30, edge_state=state)
        self.assertFalse(early.matched)
        late = evaluate_trigger(trigger, {"hunger": 20}, now_ts=created + 3600, edge_state=state)
        self.assertTrue(late.matched)


class InitiativeStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self._temp.name))
        self.now = _ts("2026-10-18T10:00:00")

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _create(self, *, rule_id: str, session: str = "qq_pri_1", **overrides):
        payload = {
            "rule_id": rule_id,
            "profile_user_id": "owner",
            "session_id": session,
            "character_pack_id": "cecilia",
            "channel": "qq_private",
            "trigger": {"kind": "timer", "after_minutes": 30},
            "reason": "想问他晚饭吃了没",
            "intent": "",
            "persistence": "once",
            "due_at": self.now + 1800,
            "due_map": {"0": self.now + 1800},
            "now_ts": self.now,
        }
        payload.update(overrides)
        return self.store.create_initiative_rule(**payload)

    def _rule(self, rule_id: str, **overrides):
        payload = {
            "profile_user_id": "owner",
            "session_id": "qq_pri_1",
            "character_pack_id": "cecilia",
            "channel": "qq_private",
            "rule_id": rule_id,
        }
        payload.update(overrides)
        return self.store.get_initiative_rule(**payload)

    def _list(self, **overrides):
        payload = {
            "profile_user_id": "owner",
            "session_id": "qq_pri_1",
            "character_pack_id": "cecilia",
            "channel": "qq_private",
        }
        payload.update(overrides)
        return self.store.list_initiative_rules(**payload)

    def test_create_list_and_scope_isolation(self) -> None:
        self._create(rule_id="init::a")
        self._create(rule_id="init::b", session="qq_pri_2")
        mine = self._list()
        other = self._list(session_id="qq_pri_2")
        self.assertEqual([rule["rule_id"] for rule in mine], ["init::a"])
        self.assertEqual([rule["rule_id"] for rule in other], ["init::b"])
        self.assertIsNone(self._rule("init::a", session_id="qq_pri_2"))

    def test_channel_and_character_never_mix(self) -> None:
        self._create(rule_id="init::qq")
        self._create(rule_id="init::desktop", channel="desktop_pet")
        self._create(rule_id="init::other_char", character_pack_id="other")
        listed = self._list()
        self.assertEqual([rule["rule_id"] for rule in listed], ["init::qq"])
        self.assertIsNone(self._rule("init::desktop"))
        self.assertIsNone(self._rule("init::other_char"))
        self.assertFalse(
            self.store.delete_initiative_rule(
                profile_user_id="owner",
                session_id="qq_pri_1",
                rule_id="init::other_char",
                character_pack_id="cecilia",
                channel="qq_private",
            )
        )
        scopes = self.store.list_initiative_scopes()
        self.assertEqual(
            {(scope["channel"], scope["character_pack_id"]) for scope in scopes},
            {("qq_private", "cecilia"), ("desktop_pet", "cecilia"), ("qq_private", "other")},
        )

    def test_cancel_and_delete(self) -> None:
        self._create(rule_id="init::a")
        cancelled = self.store.cancel_initiative_rule(
            profile_user_id="owner",
            session_id="qq_pri_1",
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id="init::a",
            now_ts=self.now,
        )
        self.assertEqual(cancelled["state"], "cancelled")
        armed = self._list(states=["armed"])
        self.assertEqual(armed, [])
        delete_args = {
            "profile_user_id": "owner",
            "session_id": "qq_pri_1",
            "character_pack_id": "cecilia",
            "channel": "qq_private",
            "rule_id": "init::a",
        }
        self.assertTrue(self.store.delete_initiative_rule(**delete_args))
        self.assertFalse(self.store.delete_initiative_rule(**delete_args))

    def test_fire_bookkeeping_and_edge_persistence(self) -> None:
        self._create(rule_id="init::a")
        fired = self.store.mark_initiative_rule_fired(
            profile_user_id="owner",
            session_id="qq_pri_1",
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id="init::a",
            next_due_at=0,
            state="fired",
            edge_state={"latched": {"0": True}},
            now_ts=self.now + 1801,
        )
        self.assertEqual(fired["state"], "fired")
        self.assertEqual(fired["fire_count"], 1)
        self.assertEqual(fired["edge_state"], {"latched": {"0": True}})
        self.assertEqual(fired["last_fired_at"], self.now + 1801)

    def test_update_refuses_to_cross_sessions(self) -> None:
        self._create(rule_id="init::a")
        patched = self.store.update_initiative_rule(
            profile_user_id="owner",
            session_id="qq_pri_2",
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id="init::a",
            reason="改掉",
            now_ts=self.now,
        )
        self.assertIsNone(patched)
        unchanged = self._rule("init::a")
        self.assertEqual(unchanged["reason"], "想问他晚饭吃了没")

    def test_every_edit_bumps_revision(self) -> None:
        self._create(rule_id="init::a")
        before = self._rule("init::a")
        after = self.store.update_initiative_rule(
            profile_user_id="owner",
            session_id="qq_pri_1",
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id="init::a",
            reason="换个说法",
            now_ts=self.now + 5,
        )
        self.assertEqual(after["revision"], before["revision"] + 1)

    def test_rules_beyond_the_first_page_still_list_and_run(self) -> None:
        for index in range(25):
            self._create(rule_id=f"init::{index:02d}", now_ts=self.now + index)
        first = self._list(limit=20)
        self.assertEqual(len(first), 20)
        last = first[-1]
        second = self._list(after=(last["created_at"], last["rule_id"]), limit=20)
        self.assertEqual(len(second), 5)
        service = InitiativeRuleService(store=self.store)
        page = service.list_rules(
            profile_user_id="owner",
            session_id="qq_pri_1",
            character_pack_id="cecilia",
            channel="qq_private",
            states=None,
            limit=20,
            offset=20,
        )
        self.assertEqual(len(page), 5)

    def test_expired_rules_leave_the_armed_set(self) -> None:
        self._create(rule_id="init::a", expires_at=self.now + 60)
        expired = self.store.expire_initiative_rules(now_ts=self.now + 61)
        self.assertEqual(expired, 1)
        record = self._rule("init::a")
        self.assertEqual(record["state"], "expired")
        self.assertEqual(self._list(states=["armed"]), [])

    def test_switch_is_per_channel(self) -> None:
        self.store.set_initiative_enabled(
            profile_user_id="owner",
            session_id="master",
            character_pack_id="cecilia",
            channel="desktop_pet",
            enabled=True,
            now_ts=self.now,
        )
        self.assertTrue(
            self.store.get_initiative_enabled(
                profile_user_id="owner",
                session_id="master",
                character_pack_id="cecilia",
                channel="desktop_pet",
            )
        )
        self.assertFalse(
            self.store.get_initiative_enabled(
                profile_user_id="owner",
                session_id="master",
                character_pack_id="cecilia",
                channel="qq_private",
            )
        )


if __name__ == "__main__":
    unittest.main()
