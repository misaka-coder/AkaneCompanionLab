"""Role activities reuse real Jobs, common Agent turns and the memory outbox."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests.fixtures.program_capabilities import program_caller
from companion_v01.activities.service import RoleActivityService
from companion_v01.agent.subagents.providers import InProcessSubagentProvider, SubagentProviderRegistry
from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.handlers.memory_notes import RememberExperienceToolHandler
from companion_v01.tools.protocol.invocation import NATIVE_OPENAI, NATIVE_TOOL_CALL_FIELD, TOOL_INVOCATION_ID_FIELD, TOOL_SOURCE_FIELD
from tests import test_subagent_engine as fixtures

response = fixtures.response


class QueuedTasks:
    def __init__(self):
        self.tasks = []

    def submit(self, **kwargs):
        self.tasks.append(kwargs)
        return SimpleNamespace()

    def drain(self):
        while self.tasks:
            task = self.tasks.pop(0)
            task["fn"](*task.get("args", ()), **task.get("kwargs", {}))


class RoleActivityTests(unittest.TestCase):
    def setUp(self, *, extra_targets=()):
        fixtures.SubagentEngineTests.setUp(self)
        self.engine.owner_private_policy = SimpleNamespace(master_qq="12345",
            resolve=lambda payload, *, character: SimpleNamespace(memory_identity=(
                str(payload.get("real_user_id") or payload.get("user_id") or ""),
                str(payload.get("user_id") or ""))))
        self.engine._resolve_turn_speaker_identity = Mock(return_value={"assistant_name": "塞西莉亚"})
        self.engine._build_desktop_pet_character_pack_prompt_context = Mock(return_value={
            "system_context": "你是塞西莉亚，喜欢电车和樱花。", "reference_context": ""})
        self.engine.memcore_manager.note_store = self.engine.store
        self.engine.tool_handlers["remember_experience"] = RememberExperienceToolHandler(manager=self.engine.memcore_manager)
        self.jobs = HostJobStore(self.engine.store.db_path)
        self.engine.job_store = self.jobs
        self.tasks = QueuedTasks()
        providers = SubagentProviderRegistry()
        providers.register(InProcessSubagentProvider(self.driver))
        self.runtime = HostSubagentJobRuntime(store=self.jobs, providers=providers, provider_name="in_process",
            background_tasks=self.tasks, task_controller=self.driver.control)
        self.engine.host_subagent_jobs = self.runtime
        references = ConversationReferenceAuthority(self.root / "references.key", instance_id="test")
        with patch.object(RoleActivityService, "check_available", return_value=None):
            self.service = RoleActivityService(engine=self.engine, caller=program_caller(self.engine), store=self.jobs, runtime=self.runtime,
                                               reference_issuer=references.issue, extra_targets=extra_targets)
        self.engine.role_activities = self.service
        self.engine.initiative_targets = self.service.targets
        from companion_v01.conversation.intents import HostTurnResult
        from companion_v01.conversation.agent_messages import AgentMessageService
        self.engine.agent_messages = AgentMessageService(engine=self.engine, subagent_jobs=self.runtime)
        self.engine.agent_messages.submit_host_turn = Mock(
            return_value=HostTurnResult(True, "accepted", item_id="wake1"))
        self.calls = []
        def plugin(character, name, arguments, **_kwargs):
            self.calls.append((character, name, arguments))
            if name == "bilibili_account":
                return {"status": "authenticated", "uid": "42"}
            return {"source_ids": [], "unread_source_ids": [], "next_cursor": {}}
        self.service.call_plugin = Mock(side_effect=plugin)

    def run_character(self, *, task="过去的你想逛 B 站，现在自行决定。", options=None, fire=None, rule_id=""):
        payload = {"user_id": "master", "real_user_id": "master", "character_pack_id": "cecilia",
            "client_mode": "qq_text", "message": task, "turn_kind": "qq_initiative",
            "transient_user_message": True, "actor_stable_id": "qq:12345", "actor_profile_user_id": "master",
            "authorization_profile_user_id": "master", "initiative_rule_id": rule_id,
            "initiative_fire": fire or {"target": "bilibili_browse", "options": options or {}},
            "plugin_external_event": {"event_type": "host.initiative.fired", "source": "host.initiative",
                                      "data": {"reason": "自己想逛"}}}
        events = list(self.engine._process_turn_stream_inner(payload))
        finals = [event["payload"] for event in events if event.get("type") == "final"]
        self.assertTrue(finals, events[-3:])
        self.assertFalse(finals[-1].get("_transient_final_failure"), finals[-1])
        return finals[-1]

    def main_entries(self):
        system = self.engine.memcore_manager._get_system(profile_user_id="master", session_id="master",
                                                       character_pack_id="cecilia")
        return [entry for bundle in system.store.list_compaction_bundles(namespace=system.namespace)
                for entry in bundle.entries]

    def test_manual_run_queues_the_original_conversation_without_registering_an_agent(self):
        first = self.service.start("cecilia", request_id="owner-click", task="去看看草莓蛋糕。")
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["item_id"], "wake1")
        self.assertEqual(first["execution_mode"], "conversation")
        intent = self.engine.agent_messages.submit_host_turn.call_args.args[0]
        self.assertTrue(intent.requires_queue)
        self.assertEqual(intent.turn_kind, "qq_initiative")
        self.assertEqual(intent.initiative_fire["target"], "bilibili_browse")
        self.assertIn("去看看草莓蛋糕", intent.message)
        self.assertIn("继续陪他聊天", intent.message)
        self.service.start("cecilia", request_id="owner-click", task="去看看草莓蛋糕。")
        self.assertEqual(self.engine.agent_messages.submit_host_turn.call_args.args[0].idempotency_key,
                         intent.idempotency_key)
        self.assertEqual(self.tasks.tasks, [])
        self.assertIsNone(self.jobs.role_activity(owner=HostJobOwner("master", "master"), character_pack_id="cecilia"))

    def test_account_metadata_no_longer_registers_a_working_session(self):
        row = self.service.ensure("cecilia")
        self.assertEqual(row["agent_id"], "")
        self.assertEqual(row["account_uid"], "42")
        self.assertEqual(self.tasks.tasks, [])
        self.assertEqual(self.service.status("cecilia")["execution_mode"], "conversation")

    def test_character_writes_tools_and_silent_experience_into_its_existing_memory(self):
        manager = self.engine.memcore_manager
        coordinates = dict(profile_user_id="master", session_id="master", character_pack_id="cecilia")
        previous = manager.begin_input_turn({"source_id": "before-browsing", "content": "我们刚才一起聊草莓蛋糕和木座椅。",
                                            "timestamp": int(time.time()) - 2}, **coordinates)
        manager.complete_input_turn(**coordinates, turn_id=previous["turn_id"],
            assistant_record={"source_id": "before-reply", "content": "记得，我们想找蛋糕配方。", "timestamp": int(time.time())-1},
            memory_metadata=None)
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "remember_experience", "content": "延续刚才的聊天，我读了草莓蛋糕配方，想和他一起试试。",
            "sources": ["https://www.bilibili.com/video/BV1xx411c7mD"], "finish_turn": True,
            TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "same-character-note"}})]
        self.run_character()
        self.assertEqual(len(self.engine.llm.requests), 1)
        request = self.engine.llm.requests[0]
        self.assertIn("草莓蛋糕", json.dumps(request, ensure_ascii=False, default=str))
        entries = self.main_entries()
        notes = [entry for entry in entries if entry.kind == "memory.experience"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].payload["author"]["agent_id"], "")
        self.assertNotIn("origin_memory_coordinates", notes[0].payload)
        self.assertIn("一起试试", notes[0].payload["text"])
        self.assertTrue(any(entry.kind == "tool.remember_experience.call" for entry in entries))
        self.assertTrue(any(entry.kind == "tool.remember_experience.result" for entry in entries))
        self.assertEqual(self.tasks.tasks, [])

    def test_elapsed_reminder_keeps_prefix_tools_pairs_and_allows_more_work(self):
        now = [time.time()]
        def note(index):
            return response({NATIVE_TOOL_CALL_FIELD: {"type": "remember_experience",
                "content": "樱花电车的观察 " + str(index), "finish_turn": False,
                TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "note" + str(index)}})
        def passed_time(_request):
            now[0] += 61
            return note(1)
        self.engine.llm.responses = [passed_time, note(2), response({"speech": "收尾完成。"})]
        with patch("companion_v01.initiative.activity_execution.time", SimpleNamespace(time=lambda: now[0])):
            self.run_character(options={"wrap_up_after_minutes": 1})
        first, reminded, later = self.engine.llm.requests
        for request in (reminded, later):
            for key in ("system_prompt", "user_prompt", "native_tools"):
                self.assertEqual(first[key], request[key])
            tail = json.dumps(request["post_user_turns"], ensure_ascii=False)
            self.assertEqual(tail.count("这次 B 站活动已到预期收尾时间"), 1, tail)
        self.assertNotIn("这次 B 站活动已到预期收尾时间", str(first["post_user_turns"]))
        self.assertEqual([item["tool_call_id"] for item in later["post_user_turns"] if item["role"] == "tool"],
                         ["note1", "note2"])
        self.assertEqual(later["post_user_turns"][:len(reminded["post_user_turns"])], reminded["post_user_turns"])

    def test_read_only_ceiling_is_local_to_the_real_character_turn(self):
        handler = self.engine.tool_handlers["web_search"]
        with patch.object(handler, "execute", wraps=handler.execute) as execution:
            for index, read_only in enumerate((True, False, True)):
                execution.reset_mock()
                self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
                    "type": "web_search", "query": "test", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                    TOOL_INVOCATION_ID_FIELD: "outside-trial-" + str(index)}}), response({"speech": "结束。"})]
                self.run_character(options={"read_only": read_only})
                self.assertEqual(execution.called, not read_only)

    def test_explicit_settings_do_not_enable_a_schedule_or_create_an_agent(self):
        status = self.service.configure("cecilia", settings={"read_only": True, "wrap_up_after_minutes": 3})
        self.assertEqual(status["settings"], {"read_only": True, "wrap_up_after_minutes": 3})
        self.assertFalse(self.engine.store.get_initiative_enabled(profile_user_id="master", session_id="master",
            character_pack_id="cecilia", channel="qq_private"))
        self.assertEqual(self.tasks.tasks, [])

    def test_old_activity_messages_cannot_restart_the_old_agent(self):
        from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope
        owner = HostJobOwner("master", "master")
        old = self.runtime.register(owner=owner, label="历史 B站活动", character_pack_id="cecilia",
            channel="qq_text", actor_id="qq:12345", idempotency_key="old-registration", conversation_ref="old-ref")
        self.jobs.register_role_activity(owner=owner, character_pack_id="cecilia", kind="bilibili",
            agent_id=old["agent_id"], account_uid="42", conversation_ref="old-ref", settings={})
        result = self.engine.agent_messages.send(AgentMessageRequest(message_id="old-message", sender="human",
            sender_id="qq:12345", recipient="subagent", recipient_agent_id=old["agent_id"], body="继续逛 B 站。",
            scope=AgentMessageScope("master", "master", "cecilia", channel="qq_text")))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "activity_background_retired_use_conversation")
        self.assertEqual(self.tasks.tasks, [])

    def test_old_queued_activity_recovery_rejects_it_before_any_provider_executes(self):
        from dataclasses import replace
        from companion_v01.agent.subagents.jobs import _request_payload
        for index, (origin, metadata) in enumerate((
                ("activity", {"activity_id": "activity1", "activity_read_only": "false",
                              "activity_duration_seconds": "300", "initiative_decision_id": "old-decision"}),
                ("activity", {}), ("delegation", {"activity_kind": "bilibili"}))):
            with self.subTest(origin=origin, metadata=metadata):
                request = replace(self.request, execution_context={**self.request.execution_context, **metadata})
                payload = {**_request_payload(request), "origin": origin}
                old = self.jobs.create(owner=HostJobOwner("master", "master"), capability_source="subagent",
                    capability_id="role_activity", payload=payload, idempotency_key=f"old-queued-{index}",
                    argument_fingerprint=f"old-queued-{index}", character_pack_id="cecilia", channel="qq_text",
                    completion_mode="silent", memory_mode="current_turn")
                with patch.object(self.runtime.providers, "execute") as provider:
                    self.assertEqual(self.runtime.recover(), 1)
                    self.tasks.drain()
                provider.assert_not_called()
                saved = self.jobs.get(old["job_id"], owner=HostJobOwner("master", "master"))
                self.assertEqual(saved.status, "failed")
                self.assertEqual(saved.last_error, "activity_background_retired_use_conversation")
                self.assertEqual(saved.payload, payload)
        self.assertEqual(self.engine.llm.requests, [])

    def test_old_late_tool_result_is_preserved_without_restarting_or_claiming_model_consumption(self):
        from dataclasses import asdict
        from companion_v01.agent.contracts import AgentSessionScope
        from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
        scope = AgentSessionScope(self.request.child_session_id, "历史 B站活动", "master", "master", "cecilia",
                                  activity_kind="bilibili")
        owner = HostJobOwner("master", "master")
        job = self.jobs.create(owner=owner, capability_source="tool", capability_id="old-background",
            payload={"agent_session": asdict(scope)}, idempotency_key="old-background",
            argument_fingerprint="old-background", character_pack_id="cecilia", channel="qq_text",
            completion_mode="agent", memory_mode="current_turn")
        claim = self.jobs.claim(job["job_id"], worker_id="test-worker")
        self.assertTrue(claim["ok"], claim)
        claimed = self.jobs.get(job["job_id"], owner=owner)
        self.jobs.succeed(claimed.job_id, claim_token=claimed.claim_token, result_summary="旧工具确实完成。")
        terminal = self.jobs.get(job["job_id"], owner=owner)
        result = asyncio.run(_dispatch_host_job_completion(self.engine, None, terminal))
        self.assertTrue(result.ok, result)
        self.assertEqual(self.tasks.tasks, [])
        self.assertEqual(self.engine.llm.requests, [])
        self.assertEqual(self.jobs.get(job["job_id"], owner=owner).model_consumed_by, "")
        old = self.engine.memcore_manager._get_system(**scope.memory_coordinates)
        entries = [entry for bundle in old.store.list_compaction_bundles(namespace=old.namespace) for entry in bundle.entries]
        self.assertTrue(any(entry.kind == "event.job.succeeded" for entry in entries))

    def test_delayed_queue_time_does_not_use_up_the_wrap_up_interval(self):
        from companion_v01.initiative.activity_execution import prepare_activity_context
        request = SimpleNamespace(payload={"initiative_fire": {"target": "bilibili_browse",
            "options": {"wrap_up_after_minutes": 2}}}, now_ts=100)
        with patch("companion_v01.initiative.activity_execution.time", SimpleNamespace(time=lambda: 1000)):
            activity = prepare_activity_context(request, SimpleNamespace(turn_id="actual-turn"), self.service.targets,
                scope={"profile_user_id": "master", "session_id": "master", "character_pack_id": "cecilia", "channel": "qq_private"})
        self.assertEqual(activity["wrap_up_at"], 1120)

    def test_elapsed_time_does_not_force_an_extra_request_after_a_silent_note(self):
        now = [time.time()]
        def done(_request):
            now[0] += 70
            return response({NATIVE_TOOL_CALL_FIELD: {"type": "remember_experience", "content": "这次想记住的猫咪趣事。",
                "finish_turn": True, TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "silent-after-time"}})
        self.engine.llm.responses = [done]
        with patch("companion_v01.initiative.activity_execution.time", SimpleNamespace(time=lambda: now[0])):
            self.run_character(options={"wrap_up_after_minutes": 1})
        self.assertEqual(len(self.engine.llm.requests), 1)
        self.assertEqual(sum(entry.kind == "memory.experience" for entry in self.main_entries()), 1)

    def test_program_account_check_uses_the_real_plugin_bridge_and_same_binding(self):
        import json
        from pathlib import Path
        from companion_v01.plugins.host.runtime import PluginHost
        from companion_v01.instances.profiles import PluginSelection
        from companion_v01.plugins.contributions.policy import TrustedStatefulPluginContributionPolicy
        from companion_v01.plugins.host_services.storage import InstancePluginStorageService
        from companion_v01.tools.handlers.plugins import PluginCapabilityToolBridge
        from tests.support.plugin_host import FakeDistribution, FakeEntryPoint
        from tests.test_bilibili_plugin import FakeClient, _build_plugin, BilibiliStore
        async def check():
            plugin = _build_plugin(client_factory=FakeClient)
            storage = InstancePluginStorageService(Path(self.root), "test")
            host = PluginHost((PluginSelection("akane.bilibili", True),),
                contribution_policy=TrustedStatefulPluginContributionPolicy(),
                entry_points_provider=lambda: (FakeEntryPoint("akane.bilibili", lambda: plugin,
                    distribution=FakeDistribution(version=plugin.manifest.plugin_version)),))
            host.bind_plugin_storage_service(storage)
            host.bind_resource_provider(SimpleNamespace(open=lambda *args, **kwargs: None))
            try:
                self.assertEqual((await host.start())["status"], "active")
                store = BilibiliStore(storage.get_plugin_data_dir("akane.bilibili"))
                store.save_account(json.dumps(["master", "cecilia"]), "42", "账号", {"sessdata": "PRIVATE"})
                handlers = PluginCapabilityToolBridge(host, config_base_dir=self.root).build_tool_handlers()
                self.engine._resolve_capability_selection = Mock(return_value=SimpleNamespace(
                    tool_names=tuple(handlers), resolved_handlers=handlers, execution_allowlist=None))
                result = await asyncio.to_thread(RoleActivityService.call_plugin, self.service,
                    "cecilia", "bilibili_account", {"action": "status"})
                self.assertEqual(result["status"], "authenticated")
                self.assertEqual(result["uid"], "42")
            finally:
                await host.stop()
        asyncio.run(check())

    def test_disabled_plugin_is_unavailable_without_a_platform_request_or_model_fallback(self):
        from companion_v01.activities.targets import bilibili_targets
        from companion_v01.initiative.targets import ActivityTargets
        from unittest.mock import Mock
        targets = ActivityTargets(bilibili_targets(self.service))
        selection = SimpleNamespace(resolved_handlers={}, execution_allowlist=None)
        self.engine._resolve_capability_selection = Mock(return_value=selection)
        scope = {"profile_user_id": "master", "session_id": "master", "character_pack_id": "cecilia", "channel": "qq_private"}
        record = {"target": "bilibili_browse", "execution": {}}
        with self.assertRaisesRegex(ValueError, "activity_bilibili_unavailable"):
            targets.prepare(scope=scope, record=record, decision_id="disabled-plugin")
        bridge = Mock()
        selection.resolved_handlers = {"akane.bilibili.bilibili_account": bridge}
        selection.execution_allowlist = frozenset()
        with self.assertRaisesRegex(ValueError, "activity_bilibili_unavailable"):
            targets.prepare(scope=scope, record=record, decision_id="denied-plugin")
        selection.execution_allowlist = None
        self.assertTrue(targets.prepare(scope=scope, record=record, decision_id="enabled-plugin")[0].wake)
        bridge.execute.assert_not_called()
        self.assertEqual(self.engine.llm.requests, [])

    def test_shared_scheduler_close_waits_for_inflight_tick(self):
        from companion_v01.initiative.scheduler import InitiativeScheduler
        import threading
        entered, release = threading.Event(), threading.Event()
        def blocked():
            entered.set()
            release.wait(5)
        async def check():
            scheduler = InitiativeScheduler(engine=self.engine, store=self.engine.store, service=None,
                turn_requests=None, conversation_refs=None, qq_gateway=None, interval_seconds=100)
            async def tick():
                await asyncio.to_thread(blocked)
            scheduler.tick = tick
            scheduler.start()
            self.assertTrue(await asyncio.to_thread(entered.wait, 3))
            self.assertEqual((await scheduler.close(timeout=0.01))["status"], "draining")
            release.set()
            self.assertEqual((await scheduler.close())["status"], "stopped")
        asyncio.run(check())
