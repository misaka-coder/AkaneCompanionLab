"""Bilibili reminders use the character's real conversation and delivery ledger."""
import asyncio
from dataclasses import replace
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from companion_v01.initiative.scheduler import InitiativeScheduler, INFLIGHT_TTL_SECONDS
from companion_v01.initiative.service import InitiativeRuleService
from companion_v01.tools.handlers.initiative import InitiativeRuleToolHandler
from companion_v01.tools.contracts import ToolExecutionContext
from tests import test_role_activities as fixtures
from tests.test_initiative_scheduler import _FakeTurnRequests, _FakeRefs, _FakeInbox


class InitiativeActivityTests(unittest.TestCase):
    scope = dict(profile_user_id="master", session_id="master", character_pack_id="cecilia", channel="qq_private")

    def setUp(self, *, extra_targets=()):
        fixtures.RoleActivityTests.setUp(self, extra_targets=extra_targets)
        self.now = int(time.time())
        self.rules = InitiativeRuleService(store=self.engine.store)
        self.requests = _FakeTurnRequests()
        self.inbox = _FakeInbox({"item_1": "queued"})
        self.references = _FakeRefs()
        self.scheduler = InitiativeScheduler(engine=self.engine, store=self.engine.store, service=self.rules,
            turn_requests=self.requests, conversation_refs=self.references, qq_gateway=SimpleNamespace(master_qq="12345"),
            inbox_store=self.inbox, activity_adapter=self.service.rule_adapter)
        self.engine.initiative_scheduler = self.scheduler
        self.handler = InitiativeRuleToolHandler(service=self.rules)
        self.handler.bind_activities(engine=self.engine, activities=self.service)
        self.engine.tool_handlers["initiative_rule"] = self.handler
        self.context = ToolExecutionContext("master", "master", self.now, {}, client_mode="qq_text",
            character_pack_id="cecilia", invocation_id="owner-call", request_context={"actor_stable_id": "qq:12345",
                "actor_profile_user_id": "master", "qq_delivery_context": {"user_id": 12345, "is_group": False, "group_id": 0}})

    def add(self, *, target="bilibili_browse", persistence="once", **kwargs):
        record = self.rules.add_rule(**self.scope, trigger={"kind": "timer", "after_minutes": 1},
            reason="想继续了解草莓蛋糕", intent="有空时读一点资料，记下感兴趣的经历。", target=target,
            persistence=persistence, now_ts=self.now, **kwargs)
        self.rules.set_enabled(**self.scope, enabled=True, now_ts=self.now)
        return record

    def tick(self, after=61):
        return asyncio.run(self.scheduler.tick(now_ts=self.now + after))

    def stored(self, record):
        return self.engine.store.get_initiative_rule(**self.scope, rule_id=record["rule_id"])

    def deliver(self, intent=None, *, silent=False, failed=False, after=62):
        intent = intent or self.requests.intents[-1]
        return self.engine._note_initiative_turn_outcome(payload={"initiative_rule_id": intent.initiative_rule_id,
            "initiative_fire": intent.initiative_fire}, delivery={"frame": {}, "send_result": {"ok": not failed},
            "reply_messages": [] if silent else ["现在想继续陪你聊。"], "final_frame_received": True},
            profile_user_id="master", session_id="master", character_pack_id="cecilia", now_ts=self.now + after)

    def notification_page(self):
        def call(character, name, arguments, **_kwargs):
            if name == "bilibili_account":
                return {"status": "authenticated", "uid": "42"}
            return {"source_ids": ["notice:replies:one"], "unread_source_ids": ["notice:replies:one"],
                    "next_cursor": {"cursor": 12}}
        self.service.call_plugin = Mock(side_effect=call)

    def test_browsing_enters_original_queue_and_chatting_normally_finishes_the_rule(self):
        record = self.add()
        self.assertEqual(self.tick()["fired"], 1)
        intent = self.requests.intents[-1]
        self.assertTrue(intent.requires_queue)
        self.assertEqual(intent.turn_kind, "qq_initiative")
        self.assertEqual(self.references.calls[-1]["session_id"], "master")
        self.assertEqual(intent.initiative_fire["target"], "bilibili_browse")
        self.assertIn("继续陪他聊天", intent.message)
        self.assertNotIn("独立活动上下文", intent.message)
        self.assertEqual(self.stored(record)["fire_count"], 0)
        self.assertEqual(self.tick(62)["fired"], 0)
        self.assertEqual(self.tasks.tasks, [])
        self.assertEqual(self.calls, [])
        self.engine.llm.responses = [fixtures.response({"speech": "现在想继续陪你聊。"})]
        fixtures.RoleActivityTests.run_character(self, task=intent.message, fire=intent.initiative_fire,
                                                rule_id=intent.initiative_rule_id)
        self.assertTrue(self.deliver()["ok"])
        self.assertEqual((self.stored(record)["state"], self.stored(record)["fire_count"]), ("fired", 1))
        self.assertEqual(self.rules.history(**self.scope)[0]["outcome"], "spoke")
        self.assertEqual(self.tasks.tasks, [])

    def test_deliberate_silence_is_success_without_browsing_or_retry(self):
        record = self.add()
        self.tick()
        intent = self.requests.intents[-1]
        self.engine.llm.responses = [fixtures.response({"utterances": []})]
        fixtures.RoleActivityTests.run_character(self, task=intent.message, fire=intent.initiative_fire,
                                                rule_id=intent.initiative_rule_id)
        self.assertEqual(len(self.engine.llm.requests), 1)
        self.assertEqual(self.deliver(silent=True)["outcome"], "silent")
        self.assertEqual(self.stored(record)["state"], "fired")
        self.assertEqual(self.tick(362)["fired"], 0)

    def test_empty_notifications_advance_timer_without_model_queue_or_agent(self):
        record = self.add(target="bilibili_notifications", persistence="persistent")
        self.assertEqual(self.tick()["fired"], 1)
        self.assertEqual(self.requests.intents, [])
        self.assertEqual(self.engine.llm.requests, [])
        self.assertEqual(self.tasks.tasks, [])
        self.assertEqual((self.stored(record)["state"], self.stored(record)["fire_count"]), ("armed", 1))
        self.assertEqual(self.stored(record)["due_at"], self.now + 121)
        self.assertEqual(self.rules.history(**self.scope)[0]["outcome"], "silent")
        self.assertEqual(self.tick(120)["fired"], 0)
        self.assertEqual(self.tick(122)["fired"], 1)

    def test_notifications_are_handed_to_the_original_model_once_even_after_reopen(self):
        self.notification_page()
        record = self.add(target="bilibili_notifications", persistence="persistent")
        self.tick()
        self.assertIn("notice:replies:one", self.requests.intents[-1].message)
        self.assertEqual(self.deliver(silent=True)["outcome"], "silent")
        from companion_v01.jobs.store.service import HostJobStore
        self.service.store = HostJobStore(self.engine.store.db_path)
        self.assertEqual(self.tick(122)["fired"], 1)
        self.assertEqual(len(self.requests.intents), 1)
        self.assertEqual(self.stored(record)["fire_count"], 2)
        self.assertEqual(self.tasks.tasks, [])

    def test_failed_notification_wake_can_reuse_its_sources_after_backoff(self):
        self.notification_page()
        record = self.add(target="bilibili_notifications")
        self.tick()
        self.assertEqual(self.deliver(failed=True)["outcome"], "failed")
        self.assertEqual(self.stored(record)["fire_count"], 0)
        self.assertEqual(self.tick(63)["fired"], 0)
        self.assertEqual(self.tick(363)["fired"], 1)
        self.assertIn("notice:replies:one", self.requests.intents[-1].message)
        self.assertEqual(len(self.requests.intents), 2)

    def test_notification_account_change_is_a_real_failure_not_empty_success(self):
        self.service.ensure("cecilia")
        record = self.add(target="bilibili_notifications")
        self.service.call_plugin = Mock(return_value={"status": "authenticated", "uid": "different"})
        self.assertEqual(self.tick()["failed"], 1)
        self.assertEqual(self.stored(record)["fire_count"], 0)
        self.assertEqual(self.rules.history(**self.scope)[0]["note"], "activity_account_changed")
        self.assertEqual(self.requests.intents, [])

    def test_current_wake_is_revoked_by_edit_delete_disable_or_expiry(self):
        for operation in ("update", "remove", "disable", "expire"):
            with self.subTest(operation=operation):
                record = self.add(**({"expires_in_minutes": 2} if operation == "expire" else {}))
                self.tick()
                intent = self.requests.intents[-1]
                if operation == "update":
                    self.rules.update_rule(**self.scope, rule_id=record["rule_id"], intent="先陪主人聊天。")
                elif operation == "remove":
                    self.rules.remove_rule(**self.scope, rule_id=record["rule_id"])
                elif operation == "disable":
                    self.rules.set_enabled(**self.scope, enabled=False)
                result = self.engine.initiative_wake_is_current(payload={"initiative_rule_id": record["rule_id"],
                    "initiative_fire": intent.initiative_fire}, profile_user_id="master", session_id="master",
                    character_pack_id="cecilia", now_ts=self.now + 123)
                self.assertFalse(result["ok"])
                if operation == "expire":
                    self.assertEqual(result["reason"], "initiative_rule_expired")
                self.assertEqual(self.rules.history(**self.scope)[0]["outcome"], "superseded")
                self.rules.remove_rule(**self.scope, rule_id=record["rule_id"])

    def test_disable_during_empty_notification_probe_does_not_consume_the_rule(self):
        record = self.add(target="bilibili_notifications")
        original = self.service.call_plugin.side_effect
        def disabled_during_read(character, name, arguments, **kwargs):
            if name == "bilibili_notifications" and arguments["kind"] == "mentions":
                self.rules.set_enabled(**self.scope, enabled=False)
            return original(character, name, arguments, **kwargs)
        self.service.call_plugin.side_effect = disabled_during_read
        self.assertEqual(self.tick()["fired"], 0)
        self.assertEqual(self.stored(record)["fire_count"], 0)
        self.assertEqual(self.stored(record)["state"], "armed")
        self.assertEqual(self.rules.history(**self.scope)[0]["outcome"], "superseded")
        self.assertEqual(self.requests.intents, [])

    def test_long_queue_wait_is_not_misidentified_as_an_old_background_activity(self):
        record = self.add()
        self.tick()
        self.assertEqual(self.tick(INFLIGHT_TTL_SECONDS + 100)["fired"], 0)
        self.assertEqual(len(self.requests.intents), 1)
        self.assertEqual(self.engine.store.pending_initiative_activities(), [])
        self.inbox.statuses["item_1"] = "failed"
        self.assertEqual(self.tick(INFLIGHT_TTL_SECONDS + 200)["fired"], 1)
        self.assertEqual(len(self.requests.intents), 2)
        self.assertEqual(self.stored(record)["fire_count"], 0)

    def test_pre_upgrade_pending_activity_is_retired_without_restarting_a_child(self):
        record = self.add()
        decision = self.engine.store.record_initiative_decision(**self.scope, rule_id=record["rule_id"],
            outcome="pending", reason="旧后台决定", execution={"target": record["target"], "revision": 1}, now_ts=self.now)
        self.assertEqual(self.tick()["fired"], 1)
        old = self.engine.store.get_initiative_decision(decision["decision_id"], **self.scope)
        self.assertEqual(old["outcome"], "superseded")
        self.assertEqual(len(self.requests.intents), 1)
        self.assertEqual(self.tasks.tasks, [])

    def test_execution_options_survive_and_manual_run_uses_the_same_conversation(self):
        record = self.add(execution={"read_only": True, "wrap_up_after_minutes": 2})
        self.tick()
        self.assertEqual(self.requests.intents[-1].initiative_fire["options"], record["execution"])
        result = self.handler.execute(call={"action": "run", "target": "bilibili_browse", "intent": "看看蛋糕"}, context=self.context)
        self.assertIn('"execution_mode": "conversation"', result.followup_context)
        self.assertEqual(self.tasks.tasks, [])
        for value in ([], [["read_only", True]], {"read_only": "true"}, {"wrap_up_after_minutes": True}):
            result = self.handler.execute(call={"action": "update", "rule_id": record["rule_id"], "execution": value}, context=self.context)
            self.assertIn("initiative_execution_options_invalid", result.followup_context)

    def test_non_owner_or_group_cannot_schedule_an_owner_account(self):
        for context, reason in ((replace(self.context, request_context={"actor_stable_id": "qq:999"}), "activity_owner_required"),
                                (replace(self.context, session_id="qq_group_shared_87"), "initiative_private_only")):
            result = self.handler.execute(call={"action": "run", "target": "bilibili_browse"}, context=context)
            self.assertIn(reason, result.followup_context)
        self.assertEqual(self.tasks.tasks, [])

    def test_manual_activity_keeps_saved_defaults_and_explicit_overrides(self):
        self.service.configure("cecilia", settings={"read_only": True, "wrap_up_after_minutes": 3})
        for execution, expected in (({}, True), ({"read_only": False}, False)):
            result = self.handler.execute(call={"action": "run", "target": "bilibili_browse", "execution": execution},
                                          context=self.context)
            self.assertIn('"execution_mode": "conversation"', result.followup_context)
            intent = self.engine.agent_messages.submit_host_turn.call_args.args[0]
            self.assertEqual(intent.initiative_fire["options"], {"read_only": expected, "wrap_up_after_minutes": 3})
