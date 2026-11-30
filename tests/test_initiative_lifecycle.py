"""Exercise complete initiative transitions, not just one successful wake-up."""
from __future__ import annotations

import asyncio
from datetime import datetime
import sqlite3
import unittest
from unittest.mock import patch

from tests import test_initiative_scheduler as fixtures
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.initiative import InitiativeRuleToolHandler

NOW = fixtures.NOW
SESSION = fixtures.SESSION


class InitiativeLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = fixtures.InitiativeSchedulerTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.scope = dict(profile_user_id="master", session_id=SESSION,
                          character_pack_id="cecilia", channel="qq_private")
        self.fixture._enable()

    def tick(self, now: int) -> dict:
        return asyncio.run(self.fixture.scheduler.tick(now_ts=now))

    def deliver(self, intent, *, now: int, silent: bool = False, failed: bool = False) -> dict:
        return self.fixture._deliver(intent, {
            "frame": {"_deliberate_silence": silent},
            "send_result": {"ok": not failed, "reason": "fixture_failed" if failed else ""},
            "reply_messages": [] if silent or failed else ["fixture reply"],
            "final_frame_received": True,
        }, now_ts=now)

    def guard(self, intent, now: int) -> dict:
        return self.fixture.engine.initiative_wake_is_current(
            payload={"initiative_rule_id": intent.initiative_rule_id,
                     "initiative_fire": intent.initiative_fire},
            profile_user_id="master", session_id=SESSION, character_pack_id="cecilia", now_ts=now,
        )

    def test_decide_note_waits_for_delivery_and_once_rule_settles_exactly_once(self) -> None:
        f = self.fixture
        rule = f._add_rule()
        intent = f._fire_once()
        decision = f.service.decide(**self.scope, rule_id=rule["rule_id"], note="fixture reason", now_ts=NOW + 1)
        self.assertEqual(decision["outcome"], "pending")
        self.assertTrue(self.deliver(intent, now=NOW + 2, silent=True)["ok"])
        saved = f._rule(rule["rule_id"])
        self.assertEqual((saved["state"], saved["fire_count"]), ("fired", 1))
        self.assertEqual(f._decisions()[0]["note"], "fixture reason")
        self.deliver(intent, now=NOW + 3, silent=True)
        self.assertEqual(f._rule(rule["rule_id"])["fire_count"], 1)

    def test_a_note_does_not_turn_a_later_transport_failure_into_silence(self) -> None:
        f = self.fixture
        rule = f._add_rule()
        intent = f._fire_once()
        f.service.decide(**self.scope, rule_id=rule["rule_id"], note="fixture reason", now_ts=NOW + 1)
        result = self.deliver(intent, now=NOW + 2, failed=True)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(f._decisions()[0]["outcome"], "failed")
        self.assertEqual(f._rule(rule["rule_id"])["fire_count"], 0)
        self.assertEqual(self.tick(NOW + 303)["fired"], 1)

    def test_one_minute_persistent_timer_repeats_without_an_intermediate_poll(self) -> None:
        f = self.fixture
        rule = f._add_rule(trigger={"kind": "timer", "after_minutes": 1}, persistence="persistent", now_ts=NOW)
        for occurrence in range(1, 4):
            moment = NOW + occurrence * 60
            self.assertEqual(self.tick(moment)["fired"], 1)
            self.deliver(f.requests.intents[-1], now=moment + 1)
        self.assertEqual(f._rule(rule["rule_id"])["fire_count"], 3)

    def test_daily_clock_respects_its_first_due_and_repeats_after_an_offline_day(self) -> None:
        f = self.fixture
        created = int(datetime(2026, 10, 18, 10, 0).timestamp())
        rule = f._add_rule(trigger={"kind": "clock", "at": "09:00", "repeat": "daily"},
                           persistence="persistent", now_ts=created)
        self.assertEqual(self.tick(created + 60)["fired"], 0)
        due = rule["due_at"]
        self.assertEqual(self.tick(due + 1)["fired"], 1)
        self.deliver(f.requests.intents[-1], now=due + 2)
        self.assertEqual(self.tick(due + 86400 + 1)["fired"], 1)

    def test_all_timer_repeats_while_its_condition_stays_true(self) -> None:
        f = self.fixture
        f._add_rule(trigger={"kind": "all", "of": [
            {"kind": "timer", "after_minutes": 1},
            {"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
        ]}, persistence="persistent", now_ts=NOW)
        self.assertEqual(self.tick(NOW + 60)["fired"], 1)
        self.deliver(f.requests.intents[-1], now=NOW + 61)
        self.assertEqual(self.tick(NOW + 120)["fired"], 1)

    def test_any_timer_can_fire_without_repeating_the_held_condition(self) -> None:
        f = self.fixture
        f._add_rule(trigger={"kind": "any", "of": [
            {"kind": "timer", "after_minutes": 5},
            {"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
        ]}, persistence="persistent", now_ts=NOW)
        self.assertEqual(self.tick(NOW)["fired"], 1)
        self.deliver(f.requests.intents[-1], now=NOW + 1)
        self.assertEqual(self.tick(NOW + 60)["fired"], 0)
        self.assertEqual(self.tick(NOW + 300)["fired"], 1)

    def test_old_delivery_does_not_overwrite_a_rule_edited_during_the_turn(self) -> None:
        f = self.fixture
        rule = f._add_rule()
        intent = f._fire_once()
        self.assertTrue(self.guard(intent, NOW + 1)["ok"])
        f.service.update_rule(**self.scope, rule_id=rule["rule_id"],
            trigger={"kind": "timer", "after_minutes": 60}, persistence="persistent", now_ts=NOW + 2)
        before = f._rule(rule["rule_id"])
        self.assertTrue(self.deliver(intent, now=NOW + 3)["ok"])
        after = f._rule(rule["rule_id"])
        self.assertEqual(after, before)
        self.assertEqual(f._decisions()[0]["outcome"], "spoke")

    def test_switching_back_on_releases_a_superseded_undelivered_edge(self) -> None:
        f = self.fixture
        f._add_rule()
        intent = f._fire_once()
        f.service.set_enabled(**self.scope, enabled=False, now_ts=NOW + 1)
        self.assertFalse(self.guard(intent, NOW + 2)["ok"])
        f.service.set_enabled(**self.scope, enabled=True, now_ts=NOW + 3)
        self.assertEqual(self.tick(NOW + 60)["fired"], 1)

    def test_reason_only_edit_does_not_consume_the_pending_crossing(self) -> None:
        f = self.fixture
        rule = f._add_rule()
        intent = f._fire_once()
        f.service.update_rule(**self.scope, rule_id=rule["rule_id"], reason="updated", now_ts=NOW + 1)
        self.assertFalse(self.guard(intent, NOW + 2)["ok"])
        self.assertEqual(self.tick(NOW + 60)["fired"], 1)

    def test_unreadable_switch_never_defaults_to_enabled(self) -> None:
        f = self.fixture
        f._add_rule()
        intent = f._fire_once()
        with patch.object(f.store, "get_initiative_enabled", side_effect=sqlite3.OperationalError("fixture locked")):
            result = self.guard(intent, NOW + 1)
        self.assertFalse(result["ok"])
        self.assertEqual(f._decisions(), [])

    def test_decide_targets_this_turn_even_when_another_wake_was_queued_later(self) -> None:
        f = self.fixture
        rule = f._add_rule()
        intent = f._fire_once()
        other = f._add_rule(now_ts=NOW + 1)
        f.store.record_initiative_decision(
            **self.scope, rule_id=other["rule_id"], outcome="pending", now_ts=NOW + 2
        )
        handler = InitiativeRuleToolHandler(service=f.service)
        context = ToolExecutionContext(
            profile_user_id="master", session_id=SESSION, character_pack_id="cecilia",
            client_mode="qq_text", now_ts=NOW + 3, visual_payload={},
            request_context={"initiative_rule_id": rule["rule_id"], "initiative_fire": intent.initiative_fire},
        )
        handler.execute(call={"type": "initiative_rule", "action": "decide", "note": "this wake"}, context=context)
        rows = f.store.list_initiative_decisions(**self.scope, include_pending=True)
        self.assertEqual({row["rule_id"]: row["note"] for row in rows},
                         {rule["rule_id"]: "this wake", other["rule_id"]: ""})
        self.assertTrue(all(row["outcome"] == "pending" for row in rows))

    def test_old_failure_does_not_delay_or_unlatch_the_edited_rule(self) -> None:
        f = self.fixture
        rule = f._add_rule()
        old = f._fire_once()
        f.service.update_rule(**self.scope, rule_id=rule["rule_id"], reason="updated", now_ts=NOW + 1)
        before = f._rule(rule["rule_id"])
        self.deliver(old, now=NOW + 2, failed=True)
        self.assertEqual(f._rule(rule["rule_id"]), before)
        self.assertEqual(self.tick(NOW + 60)["fired"], 1)
        new = f.requests.intents[-1]
        before = f._rule(rule["rule_id"])
        self.deliver(old, now=NOW + 61, failed=True)
        self.assertEqual(f._rule(rule["rule_id"]), before)
        self.assertTrue(self.deliver(new, now=NOW + 62)["ok"])

    def test_pending_read_error_never_becomes_an_empty_queue(self) -> None:
        f = self.fixture
        f._add_rule()
        f._fire_once()
        with patch.object(f.store, "list_initiative_pending_fires", side_effect=sqlite3.OperationalError("locked")):
            with self.assertRaises(sqlite3.OperationalError):
                self.tick(NOW + 1)
        self.assertEqual(len(f.requests.intents), 1)

    def test_unreadable_inbox_is_not_a_lost_wake(self) -> None:
        f = self.fixture
        f._add_rule()
        f._fire_once()
        with patch.object(f.inbox, "get", side_effect=sqlite3.OperationalError("locked")):
            self.assertEqual(self.tick(NOW + 5000)["fired"], 0)
        self.assertEqual(len(f.store.list_initiative_pending_fires(**self.scope)), 1)
        self.assertEqual(len(f.requests.intents), 1)

    def test_edge_write_from_an_old_revision_cannot_replace_an_edit(self) -> None:
        f = self.fixture
        rule = f._add_rule()
        before = f._rule(rule["rule_id"])
        f.service.update_rule(**self.scope, rule_id=rule["rule_id"],
                              trigger={"kind": "timer", "after_minutes": 60}, now_ts=NOW + 1)
        edited = f._rule(rule["rule_id"])
        self.assertFalse(f.store.save_initiative_rule_edge(
            **self.scope, rule_id=rule["rule_id"], expected_revision=before["revision"],
            edge_state={"latched": {"0": True}}, due_at=0, now_ts=NOW + 2,
        ))
        self.assertEqual(f._rule(rule["rule_id"]), edited)

    def test_failed_reference_issuance_does_not_consume_the_condition(self) -> None:
        f = self.fixture
        f._add_rule()
        with patch.object(f.refs, "issue_qq", side_effect=RuntimeError("fixture unavailable")):
            self.assertEqual(self.tick(NOW)["failed"], 1)
        self.assertEqual(self.tick(NOW + 301)["fired"], 1)

    def test_any_can_observe_a_new_condition_while_another_is_held(self) -> None:
        f = self.fixture
        f._add_rule(trigger={"kind": "any", "of": [
            {"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
            {"kind": "condition", "fact": "energy", "op": "below", "value": 30},
        ]}, persistence="persistent")
        self.assertEqual(self.tick(NOW)["fired"], 1)
        self.deliver(f.requests.intents[-1], now=NOW + 1)
        f.engine._module.runtime._snapshot["energy"] = 20
        self.assertEqual(self.tick(NOW + 60)["fired"], 1)
        self.deliver(f.requests.intents[-1], now=NOW + 61)
        self.assertEqual(self.tick(NOW + 120)["fired"], 0)

    def test_finishing_a_scope_during_a_tick_does_not_skip_the_next_page(self) -> None:
        f = self.fixture
        rule_scopes = {}
        for index in range(3):
            character = f"character_{index}"
            rule = f._add_rule(character_pack_id=character)
            scope = {**self.scope, "character_pack_id": character}
            f.service.set_enabled(**scope, enabled=True, now_ts=NOW - 1)
            rule_scopes[rule["rule_id"]] = scope

        async def finish_during_submit(intent):
            fire = intent.initiative_fire
            f.store.settle_initiative_fire(
                **rule_scopes[intent.initiative_rule_id], rule_id=intent.initiative_rule_id,
                decision_id=fire["decision_id"], expected_revision=fire["revision"],
                outcome="silent", rule_state="fired", now_ts=NOW + 1,
            )
            return fixtures.HostTurnResult(True, "accepted", "", "queued", "fixture item")

        with patch("companion_v01.initiative.scheduler.SCOPE_PAGE_SIZE", 2), \
             patch.object(f.requests, "submit", side_effect=finish_during_submit):
            self.assertEqual(self.tick(NOW)["fired"], 3)

    def test_persistent_timer_with_a_silence_note_still_advances(self) -> None:
        f = self.fixture
        rule = f._add_rule(trigger={"kind": "timer", "after_minutes": 1},
                           persistence="persistent", now_ts=NOW)
        self.assertEqual(self.tick(NOW + 60)["fired"], 1)
        intent = f.requests.intents[-1]
        f.service.decide(**self.scope, rule_id=rule["rule_id"], note="later", now_ts=NOW + 61)
        self.deliver(intent, now=NOW + 62, silent=True)
        saved = f._rule(rule["rule_id"])
        self.assertEqual((saved["fire_count"], saved["due_at"]), (1, NOW + 120))
        self.assertEqual(self.tick(NOW + 120)["fired"], 1)

    def test_legacy_root_latch_does_not_repeat_or_hide_a_rearmed_child(self) -> None:
        f = self.fixture
        rule = f._add_rule(trigger={"kind": "any", "of": [
            {"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
            {"kind": "condition", "fact": "energy", "op": "below", "value": 30},
        ]}, persistence="persistent")
        f.store.save_initiative_rule_edge(
            **self.scope, rule_id=rule["rule_id"], expected_revision=rule["revision"],
            edge_state={"latched": {"0": True}}, now_ts=NOW - 1,
        )
        self.assertEqual(self.tick(NOW)["fired"], 0)
        f.engine._module.runtime._snapshot["energy"] = 20
        self.assertEqual(self.tick(NOW + 60)["fired"], 1)

    def test_a_rule_write_failure_rolls_back_the_decision_settlement_too(self) -> None:
        f = self.fixture
        rule = f._add_rule()
        intent = f._fire_once()
        with f.store._connect() as conn:
            conn.execute("""CREATE TRIGGER fixture_settlement_failure
                BEFORE UPDATE OF fire_count ON initiative_rules
                BEGIN SELECT RAISE(ABORT, 'fixture failure'); END""")
        self.assertFalse(self.deliver(intent, now=NOW + 1)["ok"])
        self.assertEqual(f._decisions(), [])
        self.assertEqual(len(f.store.list_initiative_pending_fires(**self.scope)), 1)
        self.assertEqual(f._rule(rule["rule_id"])["fire_count"], 0)
        with f.store._connect() as conn:
            conn.execute("DROP TRIGGER fixture_settlement_failure")
        self.assertTrue(self.deliver(intent, now=NOW + 2)["ok"])
        self.assertEqual(f._rule(rule["rule_id"])["fire_count"], 1)

    def test_rule_501_is_reachable_after_500_nonmatching_rules(self) -> None:
        f = self.fixture
        for index in range(500):
            f._add_rule(trigger={"kind": "condition", "fact": "hunger", "op": "above", "value": 99},
                        now_ts=NOW + index)
        f._add_rule(trigger={"kind": "timer", "after_minutes": 1}, now_ts=NOW + 500)
        self.assertEqual(self.tick(NOW + 600)["fired"], 1)


if __name__ == "__main__":
    unittest.main()
