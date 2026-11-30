"""Initiative tool handler: scope, channel isolation, validation and real writes."""

from __future__ import annotations

import json
from dataclasses import replace
import tempfile
import unittest
from pathlib import Path

from companion_v01.initiative.service import InitiativeRuleService
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.initiative import InitiativeRuleToolHandler
from companion_v01.tools.protocol.invocation import ToolInvocation
from companion_v01.tools.results.envelopes import tool_execution_result_to_envelope


class InitiativeRuleToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self._temp.name))
        self.service = InitiativeRuleService(store=self.store)
        self.handler = InitiativeRuleToolHandler(service=self.service)
        self.now = 1_792_290_000

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _context(
        self, *, session: str = "qq_pri_1", client_mode: str = "qq_text"
    ) -> ToolExecutionContext:
        return ToolExecutionContext(
            profile_user_id="owner",
            session_id=session,
            now_ts=self.now,
            visual_payload={},
            character_pack_id="cecilia",
            client_mode=client_mode,
        )

    def _call(self, *, context: ToolExecutionContext | None = None, **payload):
        return self.handler.execute(
            call={"type": "initiative_rule", **payload}, context=context or self._context()
        )

    @staticmethod
    def _body(result) -> dict:
        return json.loads(result.followup_context.splitlines()[0])

    def _stored(self, rule_id: str, *, session: str = "qq_pri_1", channel: str = "qq_private"):
        return self.store.get_initiative_rule(
            profile_user_id="owner",
            session_id=session,
            character_pack_id="cecilia",
            channel=channel,
            rule_id=rule_id,
        )

    def test_add_list_update_remove_round_trip(self) -> None:
        added = self._call(
            action="add",
            trigger={"kind": "timer", "after_minutes": 30},
            reason="想问问他晚饭吃了没",
            persistence="once",
        )
        body = self._body(added)
        self.assertTrue(body["ok"])
        rule_id = body["rule"]["rule_id"]
        self.assertIn("30", body["rule"]["trigger_text"])

        listed = self._body(self._call(action="list"))
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["rules"][0]["rule_id"], rule_id)

        updated = self._body(
            self._call(action="update", rule_id=rule_id, reason="换成想问他要不要一起吃饭")
        )
        self.assertTrue(updated["ok"])
        self.assertEqual(self._stored(rule_id)["reason"], "换成想问他要不要一起吃饭")

        removed = self._body(self._call(action="remove", rule_id=rule_id))
        self.assertTrue(removed["ok"])
        self.assertIsNone(self._stored(rule_id))

    def test_invalid_trigger_is_rejected_without_writing(self) -> None:
        result = self._call(
            action="add",
            trigger={"kind": "condition", "fact": "money", "op": "below", "value": 10},
            reason="想买东西",
        )
        self.assertIn("initiative_fact_invalid", result.followup_context)
        self.assertEqual(self._body(self._call(action="list"))["count"], 0)

    def test_rule_references_roundtrip_known_fields_history_and_final_hint(self):
        self.handler.reference_store = HostJobStore(Path(self._temp.name) / "references.db")
        added = self._call(action="add", trigger={"kind": "timer", "after_minutes": 1}, reason="rule1 原话")
        raw_id = added.state_updates["initiative_rule"]["rule_id"]
        self.assertEqual(self._body(added)["rule"]["rule_id"], "rule1")
        self.assertNotEqual(raw_id, "rule1")
        self.assertEqual(self._body(added)["rule"]["reason"], "rule1 原话")
        envelope = tool_execution_result_to_envelope(invocation=ToolInvocation(name="initiative_rule"), result=added)
        self.assertEqual(envelope.model_feedback, added.followup_context)
        self.assertIn("规则已写好，到条件满足时再叫你。", envelope.model_feedback)
        self.assertNotIn(raw_id, envelope.model_feedback)
        # Reopening the store preserves references; no text replacement in notes.
        self.handler.reference_store = HostJobStore(Path(self._temp.name) / "references.db")
        updated = self._body(self._call(action="update", rule_id="rule1", intent=raw_id))
        self.assertEqual(updated["rule"]["intent"], raw_id)
        decided = self._body(self._call(action="decide", rule_id="rule1", note=raw_id))
        self.assertEqual(decided["decision"]["rule_id"], "rule1")
        self.assertEqual(decided["decision"]["note"], raw_id)
        for action, key in (("list", "rules"), ("status", "rules"), ("history", "decisions"),
                            ("status", "recent_decisions")):
            with self.subTest(action=action, key=key):
                self.assertEqual(self._body(self._call(action=action))[key][0]["rule_id"], "rule1")
        # Old domain IDs and host-default decide still reach the same object.
        default_context = replace(self._context(), request_context={"initiative_rule_id": raw_id})
        self.assertEqual(self._body(self._call(action="decide", context=default_context))["decision"]["rule_id"], "rule1")
        self.assertTrue(self._body(self._call(action="update", rule_id=raw_id, intent="旧 ID"))["ok"])
        removed = self._body(self._call(action="remove", rule_id="rule1"))
        self.assertEqual(removed["rule_id"], "rule1")
        self.assertIsNone(self._stored(raw_id))

    def test_unknown_rule_references_reject_before_reads_or_writes_across_scopes(self):
        self.handler.reference_store = HostJobStore(Path(self._temp.name) / "references.db")
        self._call(action="add", trigger={"kind": "timer", "after_minutes": 1}, reason="原 scope")
        contexts = [self._context(session="another"), self._context(client_mode="desktop_pet"),
                    replace(self._context(), character_pack_id="another"),
                    replace(self._context(), profile_user_id="another")]
        from unittest.mock import patch
        for context in contexts + [self._context()]:
            reference = "rule99" if context == self._context() else "rule1"
            for action in ("update", "remove", "decide"):
                with self.subTest(context=context, action=action), patch.object(
                        self.service.store, "get_initiative_rule", side_effect=AssertionError("must not look up an alias")):
                    result = self._call(context=context, action=action, rule_id=reference)
                self.assertIn("initiative_rule_reference_unknown", result.followup_context)
                self.assertIn("list 或 status", result.followup_context)
        self.assertEqual(self._body(self._call(action="list"))["count"], 1)

    def test_rules_are_session_scoped(self) -> None:
        self._call(
            action="add",
            trigger={"kind": "clock", "at": "22:30", "repeat": "daily"},
            reason="晚上想跟他说说话",
            persistence="persistent",
        )
        other = self._call(action="list", context=self._context(session="qq_pri_2"))
        self.assertEqual(self._body(other)["count"], 0)

    def test_group_and_unknown_clients_cannot_write_rules(self) -> None:
        group = self._call(
            action="add",
            trigger={"kind": "timer", "after_minutes": 5},
            reason="群里说一句",
            context=self._context(session="qq_group_shared_2026"),
        )
        self.assertIn("initiative_private_only", group.followup_context)
        unknown = self._call(
            action="list", context=self._context(session="master", client_mode="cli")
        )
        self.assertIn("initiative_private_only", unknown.followup_context)

    def test_desktop_rules_never_appear_in_qq_and_vice_versa(self) -> None:
        desktop = self._call(
            action="add",
            trigger={"kind": "timer", "after_minutes": 45},
            reason="桌面上提醒自己",
            context=self._context(session="master", client_mode="desktop_pet"),
        )
        self.assertTrue(self._body(desktop)["ok"])
        self.assertEqual(self._body(self._call(action="list"))["count"], 0)

        self._call(
            action="add",
            trigger={"kind": "timer", "after_minutes": 15},
            reason="QQ 上提醒自己",
        )
        desktop_list = self._call(
            action="list", context=self._context(session="master", client_mode="desktop_pet")
        )
        desktop_body = self._body(desktop_list)
        self.assertEqual(desktop_body["count"], 1)
        self.assertEqual(desktop_body["rules"][0]["reason"], "桌面上提醒自己")

    def test_enable_disable_and_status(self) -> None:
        status = self._body(self._call(action="status"))
        self.assertFalse(status["enabled"])
        self.assertEqual(status["channel"], "qq_private")

        enabled = self._body(self._call(action="enable"))
        self.assertTrue(enabled["enabled"])
        self.assertTrue(self._body(self._call(action="status"))["enabled"])

        self._call(action="disable")
        self.assertFalse(self._body(self._call(action="status"))["enabled"])
        desktop = self._call(
            action="status", context=self._context(session="master", client_mode="desktop_pet")
        )
        self.assertFalse(self._body(desktop)["enabled"])

    def test_expiry_is_optional_and_bounded(self) -> None:
        added = self._body(
            self._call(
                action="add",
                trigger={"kind": "timer", "after_minutes": 10},
                reason="只在今晚有效",
                expires_in_minutes=120,
            )
        )
        self.assertEqual(added["rule"]["expires_at"], self.now + 120 * 60)

        cleared = self._body(
            self._call(
                action="update",
                rule_id=added["rule"]["rule_id"],
                expires_in_minutes=0,
            )
        )
        self.assertEqual(cleared["rule"]["expires_at"], 0)

        too_long = self._call(
            action="add",
            trigger={"kind": "timer", "after_minutes": 10},
            reason="太久了",
            expires_in_minutes=99999,
        )
        self.assertIn("initiative_expiry_invalid", too_long.followup_context)

    def test_list_pages_past_the_first_twenty(self) -> None:
        for index in range(23):
            self._call(
                action="add",
                trigger={"kind": "timer", "after_minutes": 10 + index},
                reason=f"第 {index} 条",
            )
        first = self._body(self._call(action="list"))
        self.assertEqual(first["count"], 20)
        self.assertTrue(first["has_more"])
        second = self._body(self._call(action="list", offset=20))
        self.assertEqual(second["count"], 3)
        self.assertFalse(second["has_more"])

    def test_decide_records_a_silent_decision(self) -> None:
        added = self._body(
            self._call(
                action="add",
                trigger={"kind": "timer", "after_minutes": 10},
                reason="想问他在做什么",
            )
        )
        rule_id = added["rule"]["rule_id"]
        decided = self._body(
            self._call(action="decide", rule_id=rule_id, note="他在忙，先不打扰")
        )
        self.assertEqual(decided["decision"]["outcome"], "silent")
        history = self._body(self._call(action="history"))
        self.assertEqual(history["count"], 1)
        self.assertEqual(history["decisions"][0]["note"], "他在忙，先不打扰")

    def test_missing_scope_is_refused(self) -> None:
        context = ToolExecutionContext(
            profile_user_id="", session_id="", now_ts=self.now, visual_payload={}
        )
        result = self._call(action="list", context=context)
        self.assertIn("initiative_scope_required", result.followup_context)

    def test_update_and_remove_need_existing_rule(self) -> None:
        updated = self._call(action="update", rule_id="init::missing", reason="改一下")
        self.assertIn("initiative_rule_not_found", updated.followup_context)
        removed = self._call(action="remove", rule_id="init::missing")
        self.assertIn("initiative_rule_not_found", removed.followup_context)


if __name__ == "__main__":
    unittest.main()
