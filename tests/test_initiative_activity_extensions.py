"""A second activity exercises the shared path without site-specific host branches."""
import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from capcore import validate_tool_spec_args

from companion_v01.initiative.targets import (
    ActivityPreparation, ActivityTarget, ActivityTargets, activity_options_schema,
)
from companion_v01.initiative.rules import InitiativeRuleError
from companion_v01.tools.protocol.invocation import (
    NATIVE_OPENAI, NATIVE_TOOL_CALL_FIELD, TOOL_INVOCATION_ID_FIELD, TOOL_SOURCE_FIELD,
)
from tests import test_initiative_activities as initiative_fixtures
from tests import test_role_activities as fixtures


class ActivityExtensionTests(unittest.TestCase):
    scope = initiative_fixtures.InitiativeActivityTests.scope

    def setUp(self):
        self.preparations = []
        self.prepared = ActivityPreparation(context="待阅读来源：local:notes/one")
        self.failure = None
        definition = ActivityTarget(target="test_reading", description="阅读自己的研究笔记",
            guidance=lambda options: "看看研究笔记，资料集：" + options.get("shelf", "notes"),
            wrap_up_message="研究笔记活动该收尾了，工具仍可使用。",
            read_only_tools=frozenset({"remember_experience"}), prepare=self.prepare_sources,
            options_schema=activity_options_schema({"shelf": {"type": "string", "enum": ["notes", "code"]}}))
        initiative_fixtures.InitiativeActivityTests.setUp(self, extra_targets=(definition,))

    def prepare_sources(self, *, scope, options, decision_id):
        self.preparations.append((scope, options, decision_id))
        if self.failure:
            raise ValueError(self.failure)
        return self.prepared

    def add(self, **options):
        record = self.rules.add_rule(**self.scope, target="test_reading", execution=options,
            trigger={"kind": "timer", "after_minutes": 1}, reason="想继续读研究笔记", now_ts=self.now)
        self.rules.set_enabled(**self.scope, enabled=True, now_ts=self.now)
        return record

    def test_registration_drives_schema_validation_manual_queue_and_scheduled_sources(self):
        options = {"shelf": "code", "read_only": True, "wrap_up_after_minutes": 2}
        spec = self.handler.tool_spec()
        self.assertIn("test_reading", spec.input_schema["properties"]["target"]["enum"])
        self.assertIn("阅读自己的研究笔记", spec.description)
        self.assertTrue(validate_tool_spec_args(spec, {"action": "run", "target": "test_reading", "execution": options}).ok)
        record = self.add(**options)
        result = self.handler.execute(call={"action": "run", "target": "test_reading", "execution": options},
                                      context=self.context)
        self.assertIn('"execution_mode": "conversation"', result.followup_context)
        manual = self.engine.agent_messages.submit_host_turn.call_args.args[0]
        self.assertEqual(manual.initiative_fire, {"target": "test_reading", "options": options})
        self.assertIn("资料集：code", manual.message)
        self.assertNotIn("B站", manual.message)
        self.assertTrue(manual.requires_queue)
        outcome = asyncio.run(self.scheduler.tick(now_ts=self.now + 61))
        self.assertEqual(outcome["fired"], 1)
        scheduled = self.requests.intents[-1]
        self.assertEqual(scheduled.initiative_rule_id, record["rule_id"])
        self.assertIn("local:notes/one", scheduled.message)
        self.assertIn("资料集：code", scheduled.message)
        self.assertEqual(self.preparations[0][1], options)
        self.assertEqual(scheduled.initiative_fire["options"], options)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.tasks.tasks, [])

    def test_target_specific_options_are_not_accepted_by_other_targets(self):
        for target, options in (("bilibili_browse", {"shelf": "code"}), ("test_reading", {"shelf": "unknown"}),
                                ("test_reading", {"wrap_up_after_minutes": 1.0}), ("chat", {"read_only": True})):
            with self.subTest(target=target, options=options), self.assertRaisesRegex(
                    InitiativeRuleError, "initiative_execution_options_invalid"):
                self.rules.targets.normalize_execution(target, options)
        with self.assertRaisesRegex(InitiativeRuleError, "initiative_activity_unavailable"):
            self.rules.targets.normalize_execution("unregistered")

    def test_resolved_public_contract_uses_the_same_catalog_and_stable_hash(self):
        from companion_v01.tools.exposure.contracts import contract_snapshot
        client = self.engine._resolve_client_protocol_context({"client_mode": "qq_text"})
        selection = self.engine._resolve_capability_selection(client_context=client,
            profile_user_id="master", session_id="master", authorization_profile_user_id="master",
            character_pack_id="cecilia")
        handler = selection.resolved_handlers["initiative_rule"]
        first = contract_snapshot(handler, scope="activity-test")
        self.assertIn("test_reading", first["spec"]["input_schema"]["properties"]["target"]["enum"])
        self.assertEqual(first, contract_snapshot(handler, scope="activity-test"))
        self.assertEqual(handler.tool_metadata().input_schema, first["spec"]["input_schema"])
        first["spec"]["input_schema"]["properties"]["target"]["enum"].append("mutated-copy")
        self.assertNotIn("mutated-copy", handler.tool_spec().input_schema["properties"]["target"]["enum"])

    def test_empty_sources_settle_without_a_model_or_a_queue_item(self):
        self.prepared = ActivityPreparation(wake=False, silent_note="研究笔记没有更新。")
        record = self.add(shelf="notes")
        self.assertEqual(asyncio.run(self.scheduler.tick(now_ts=self.now + 61))["fired"], 1)
        self.assertEqual(self.requests.intents, [])
        self.assertEqual(self.engine.llm.requests, [])
        saved = self.engine.store.get_initiative_rule(**self.scope, rule_id=record["rule_id"])
        self.assertEqual((saved["state"], saved["fire_count"]), ("fired", 1))
        self.assertEqual(self.rules.history(**self.scope)[0]["note"], "研究笔记没有更新。")

    def test_source_failure_does_not_consume_the_rule_and_can_retry(self):
        self.failure = "research_source_unavailable"
        record = self.add()
        first = asyncio.run(self.scheduler.tick(now_ts=self.now + 61))
        self.assertEqual(first["failed"], 1)
        saved = self.engine.store.get_initiative_rule(**self.scope, rule_id=record["rule_id"])
        self.assertEqual((saved["state"], saved["fire_count"]), ("armed", 0))
        asyncio.run(self.scheduler.tick(now_ts=self.now + 62))
        self.assertEqual(len(self.preparations), 1)
        self.failure = None
        self.assertEqual(asyncio.run(self.scheduler.tick(now_ts=self.now + 362))["fired"], 1)
        self.assertEqual(len(self.requests.intents), 1)
        self.assertEqual(self.requests.intents[0].initiative_fire["target"], "test_reading")

    def test_removed_target_keeps_rule_history_and_never_falls_back_to_chat(self):
        record = self.add()
        self.rules.targets = ActivityTargets()
        self.engine.initiative_targets = self.rules.targets
        self.assertNotIn("test_reading", self.handler.tool_spec().input_schema["properties"]["target"]["enum"])
        self.assertEqual(asyncio.run(self.scheduler.tick(now_ts=self.now + 61))["failed"], 1)
        self.assertEqual(self.requests.intents, [])
        self.assertEqual(self.rules.list_rules(**self.scope)[0]["target"], "test_reading")
        self.assertEqual(self.rules.history(**self.scope)[0]["note"], "initiative_activity_unavailable")
        result = self.handler.execute(call={"action": "remove", "rule_id": record["rule_id"]}, context=self.context)
        self.assertTrue(json.loads(result.followup_context.splitlines()[0])["ok"])

    def test_read_only_policy_uses_this_targets_tools_and_preserves_silent_experience(self):
        handler = self.engine.tool_handlers["web_search"]
        with patch.object(handler, "execute", wraps=handler.execute) as execution:
            self.engine.llm.responses = [fixtures.response({NATIVE_TOOL_CALL_FIELD: {
                "type": "web_search", "query": "outside target policy", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "research-blocked"}}), fixtures.response({"speech": "继续看笔记。"})]
            fixtures.RoleActivityTests.run_character(self, fire={"target": "test_reading", "options": {"read_only": True}})
            execution.assert_not_called()
        self.engine.llm.responses = [fixtures.response({NATIVE_TOOL_CALL_FIELD: {
            "type": "remember_experience", "content": "研究笔记里看到了有趣的思路。", "finish_turn": True,
            TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "research-note"}})]
        fixtures.RoleActivityTests.run_character(self, fire={"target": "test_reading", "options": {"read_only": True}})
        notes = [entry for entry in fixtures.RoleActivityTests.main_entries(self) if entry.kind == "memory.experience"]
        self.assertEqual(len(notes), 1)
        self.assertIn("研究笔记", notes[0].payload["text"])

    def test_target_reminder_is_frozen_and_appended_once_with_native_pairs_intact(self):
        now = [float(self.now)]
        def note(index):
            return fixtures.response({NATIVE_TOOL_CALL_FIELD: {"type": "remember_experience", "content": "笔记观察 " + str(index),
                "finish_turn": False, TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "research" + str(index)}})
        def passed_time(_request):
            now[0] += 70
            self.engine.initiative_targets = ActivityTargets()
            return note(1)
        self.engine.llm.responses = [passed_time, note(2), fixtures.response({"speech": "读完笔记了。"})]
        with patch("companion_v01.initiative.activity_execution.time", SimpleNamespace(time=lambda: now[0])):
            fixtures.RoleActivityTests.run_character(self, fire={"target": "test_reading", "options": {"wrap_up_after_minutes": 1}})
        first, reminded, last = self.engine.llm.requests
        for request in (reminded, last):
            for key in ("system_prompt", "user_prompt", "native_tools"):
                self.assertEqual(first[key], request[key])
            self.assertEqual(json.dumps(request["post_user_turns"], ensure_ascii=False).count("研究笔记活动该收尾了"), 1)
        self.assertEqual([item["tool_call_id"] for item in last["post_user_turns"] if item["role"] == "tool"],
                         ["research1", "research2"])
        self.assertEqual(last["post_user_turns"][:len(reminded["post_user_turns"])], reminded["post_user_turns"])
