from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from tests.fixtures.program_capabilities import program_caller
from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.model_runtime.contracts import (
    ChatAgentResult,
    ChatJSONResult,
    ModelBundle,
    ModelExecutionTarget,
)
from companion_v01.model_runtime.failures import provider_failure_fact, provider_failure_text
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.agent.subagents.driver import EngineSubagentDriver
from companion_v01.agent.subagents.model_route import model_route_fingerprint
from companion_v01.agent.subagents.contracts import SubagentStartRequest
from companion_v01.agent.subagents.providers import (
    InProcessSubagentProvider,
    SubagentProviderRegistry,
)
from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.conversation.job_completions import host_job_completion_request as _host_job_completion_request
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.store import MemoryStore
from companion_v01.tools.handlers.project_workspace import (
    ProjectInspectToolHandler,
    WorkspaceWriteToolHandler,
)
from companion_v01.tools.handlers.project_workspace import ManageProjectWorkspaceToolHandler
from companion_v01.tools.handlers.subagent import SpawnSubagentToolHandler
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.tools.protocol.invocation import TOOL_CAPABILITY_SELECTION_FIELD
from companion_v01.tools.protocol.invocation import (
    NATIVE_OPENAI,
    NATIVE_TOOL_CALL_FIELD,
    NATIVE_TOOL_CALLS_FIELD,
    TOOL_SOURCE_FIELD,
    TOOL_INVOCATION_ID_FIELD,
)
from tests.test_capability_adapter_mcp_orchestration import build_engine
from tests.test_memcore_retention_anchor_slice import _manager


class ScriptedModel:
    def __init__(self):
        self.settings = BotSettingsView(llm_reasoning_effort="low")
        self.target = ModelExecutionTarget(
            role="chat", bundle=ModelBundle(SimpleNamespace(base_url="http://test", _akane_protocol="openai_chat"), "test"),
            model="test", reason="test",
        )
        self.requests = []
        self.responses = []

    def _settings_view(self):
        return self.settings

    def _configured_reasoning_effort(self, _bundle):
        return self.settings.llm_chat_reasoning_effort or self.settings.llm_reasoning_effort

    def chat_supports_native_tools(self, **_kwargs):
        return True

    def chat_provider_protocol(self, **_kwargs):
        return self.target.protocol

    def resolve_turn_execution_target(self, *, chat_model_override="", **_kwargs):
        if chat_model_override:
            return replace(self.target, model=chat_model_override,
                bundle=ModelBundle(self.target.bundle.client, chat_model_override))
        return self.target

    def call_chat_json_result(self, **kwargs):
        self.requests.append({**kwargs, "post_user_turns": list(kwargs.get("post_user_turns") or []), "settings": self.settings})
        result = self.responses.pop(0)
        return result(kwargs) if callable(result) else result

    def call_chat_agent_result(self, **kwargs):
        """The real child loop reads ordinary text plus native calls."""

        self.requests.append({**kwargs, "post_user_turns": list(kwargs.get("post_user_turns") or []), "settings": self.settings})
        result = self.responses.pop(0)
        return agent_result(result(kwargs) if callable(result) else result)

    def stream_chat_json(self, *, plain_output=False, **kwargs):
        from companion_v01.model_runtime.contracts import ChatJSONStreamResult
        from companion_v01.agent.generation.text import call_text_result
        from companion_v01.model_runtime.retry import current_request_budget
        budget = current_request_budget()
        if budget is not None:
            budget.admit()
        result = call_text_result(self, kwargs) if plain_output else self.call_chat_json_result(**kwargs)
        if budget is not None and result.failure is not None:
            budget.record_failure(result.failure)
        text = str((result.parsed or {}).get("speech") or "")
        if text:
            yield {"type": "speech_chunk", "text": text}
            yield {"type": "speech_segment", "text": text}
        return ChatJSONStreamResult(parsed=result.parsed, raw_text=result.raw_text,
            elapsed_ms=0, latest_emotion="", latest_speech=text,
            error=result.error, failure=result.failure, fallback_used=result.fallback_used,
            finish_reason=result.finish_reason, native_finish_reason=result.native_finish_reason)


def agent_result(result: ChatJSONResult) -> ChatAgentResult:
    """Translate one scripted structured response into the ordinary-text shape.

    The provider fact is unchanged: text becomes the assistant body and native
    carriers stay tool calls. Only the host-side reading of the answer differs,
    which is exactly what the child loop now does.
    """

    parsed = dict(result.parsed or {})
    native = parsed.pop(NATIVE_TOOL_CALLS_FIELD, None) if isinstance(
        parsed.get(NATIVE_TOOL_CALLS_FIELD), list) else None
    single = parsed.get(NATIVE_TOOL_CALL_FIELD)
    calls = [dict(item) for item in native or [] if isinstance(item, dict) and item]
    if not calls and isinstance(single, dict) and single:
        calls = [dict(single)]
    if calls:
        text = str(parsed.get("speech") or "").strip()
    else:
        text = str(parsed.get("summary") or parsed.get("speech") or parsed.get("text") or "").strip()
        if not text and not parsed:
            raw = str(result.raw_text or "").strip()
            if raw and not raw.startswith("{"):
                text = raw
    return ChatAgentResult(
        text=text,
        raw_text=text if not result.error else str(result.raw_text or ""),
        native_tool_calls=calls,
        reasoning_content=str(parsed.get("_native_reasoning_content") or ""),
        continuation=dict(parsed.get("_native_provider_continuation") or {}),
        error=str(result.error or ""),
        failure=result.failure,
        finish_reason=str(result.finish_reason or ""),
        native_finish_reason=str(result.native_finish_reason or ""),
        request_attempts=int(result.request_attempts or 1),
        truncated=str(result.error or "") == "response_truncated",
    )


def response(output, *, error="", fallback=False):
    return ChatJSONResult(parsed=output, raw_text=json.dumps(output), error=error, fallback_used=fallback)


def provider_failure(exc):
    """The real call boundary's result for one failed provider request."""

    return ChatJSONResult(parsed={}, raw_text="", error=provider_failure_text(exc), failure=provider_failure_fact(exc), fallback_used=True)


def http_completion(payload, message, *, index=1, usage=None):
    """A real OpenAI wire response, including SSE for the shared stream path."""
    finish = "tool_calls" if message.get("tool_calls") else "stop"
    if not payload.get("stream"):
        return httpx.Response(200, json={"id": f"response-{index}", "object": "chat.completion", "created": 1,
            "model": payload["model"], "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            **({"usage": usage} if usage else {})})
    delta = dict(message)
    if delta.get("tool_calls"):
        delta["tool_calls"] = [{**call, "index": i} for i, call in enumerate(delta["tool_calls"])]
    chunks = [{"index": 0, "delta": delta, "finish_reason": None},
              {"index": 0, "delta": {}, "finish_reason": finish}]
    events = [{"id": f"response-{index}", "object": "chat.completion.chunk", "created": 1,
               "model": payload["model"], "choices": [choice]} for choice in chunks]
    if usage:
        events.append({"id": f"response-{index}", "object": "chat.completion.chunk", "created": 1,
            "model": payload["model"], "choices": [], "usage": usage})
    data = "".join("data: " + json.dumps(event) + "\n\n" for event in events) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=data.encode())


class SubagentEngineTests(unittest.TestCase):
    def setUp(self):
        waiting = patch("companion_v01.agent.generation.retry.wait_for_retry")
        waiting.start()
        self.addCleanup(waiting.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        mode = patch("config.MEMCORE_COMPACTION_REQUEST_MODE", "independent")
        mode.start()
        self.addCleanup(mode.stop)
        configuration = patch("config.DATA_DIR", self.temp.name)
        configuration.start()
        self.addCleanup(configuration.stop)
        self.engine = build_engine(self.root)
        from companion_v01.agent.controls.coordinator import TurnCoordinator
        self.engine.turn_coordinator = TurnCoordinator()
        self.engine.memcore_manager = _manager(self.temp.name)
        self.addCleanup(self.engine.memcore_manager.close)
        self.engine.executor_broker = ExecutorBroker(None)
        self.engine.program_capabilities = program_caller(self.engine)
        self.engine.llm = ScriptedModel()
        self.engine.store = MemoryStore(self.root / "store")
        self.engine.resource_manifest = None
        self.engine.vision_service = None
        self.engine.base_dir = self.root
        self.engine.workspace_root = self.root / "workspace"
        self.driver = EngineSubagentDriver(self.engine)
        self.request = SubagentStartRequest(
            task="Run a search and report the result.", child_session_id="subagent_" + "b" * 32,
            parent_profile_user_id="alice", parent_session_id="parent",
            working_directory=str(self.root), allowed_tools=("web_search",), model="test", reasoning_effort="high",
            execution_context={"client_mode": "desktop_pet", "model_role": "chat", "thinking_mode": "enabled",
                               "route_fingerprint": model_route_fingerprint(self.engine.llm.target)},
        )

    def test_native_tool_runs_through_host_broker_and_real_memcore_projection(self):
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "web_search", "query": "test", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "call_child_search",
        }}), response({"status": "succeeded", "summary": "Search returned ok."})]
        result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(len(self.engine.llm.requests), 2)
        first, second = self.engine.llm.requests
        self.assertEqual(first["post_user_turns"], [])
        self.assertEqual(first["settings"].llm_chat_reasoning_effort, "high")
        self.assertEqual(self.engine.llm.settings.llm_reasoning_effort, "low")
        history = second["post_user_turns"]
        self.assertEqual([item["role"] for item in history], ["assistant", "tool"])
        self.assertEqual(history[1]["tool_call_id"], "call_child_search")
        self.assertIn("ok", history[1]["content"])
        self.assertEqual(first["system_prompt"], second["system_prompt"])
        from companion_v01.tools.scheduling.policy import tool_parallel_prompt
        from companion_v01.prompts.builder import INTERNAL_DISCLOSURE_RULES
        from companion_v01.prompts.harness import load_harness_prompt
        harness = load_harness_prompt()
        execution_guidance = harness.tool_execution if harness is not None else tool_parallel_prompt()
        self.assertEqual(first["system_prompt"].count(execution_guidance), 1)
        confidentiality = (INTERNAL_DISCLOSURE_RULES if harness is None
                           else INTERNAL_DISCLOSURE_RULES.split("\n", 1)[1])
        self.assertIn(confidentiality.strip(), first["system_prompt"])
        self.assertNotIn("compatibility JSON section", first["system_prompt"])
        parent = self.engine.memcore_manager.build_context_projection(
            provider_profile="openai_chat", profile_user_id="alice", session_id="parent", character_pack_id="",
        )
        self.assertNotIn("Search returned", str(parent))

    def test_desktop_working_agent_keeps_management_permissions_through_shared_loop(self):
        from unittest.mock import Mock
        from companion_v01.tools.handlers.extensions import ManageExtensionToolHandler

        service = Mock()
        service.execute_sync.return_value = {"ok": True, "status": "active", "plugins": []}
        handler = ManageExtensionToolHandler(service=service)
        self.engine.tool_handlers["manage_extension"] = handler
        request = replace(self.request, allowed_tools=("capability_invoke", "manage_extension"), sender_kind="human",
            sender_id="desktop:alice", input_record={"actor_stable_id": "desktop:alice"},
            reply_delivery={"channel": "desktop_workbench", "context": {
                "profile": "alice", "session": "parent", "agent_id": self.request.child_session_id}},
            execution_context={**self.request.execution_context, "actor_stable_id": "desktop:alice",
                "actor_profile_user_id": "alice", "authorization_profile_user_id": "alice"})
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "capability_invoke", "capability_id": "manage_extension", "arguments": {"action": "list"},
            TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "call_child_manage"}}), response({"text": "Plugins checked."})]
        with patch.object(handler, "execute", wraps=handler.execute) as executed:
            result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        service.execute_sync.assert_called_once_with(
            action="list", plugin_id="", path="", stage_id="", approved_permissions=())
        context = executed.call_args.kwargs["context"]
        self.assertEqual(context.client_mode, "desktop_pet")
        self.assertEqual((context.profile_user_id, context.session_id), ("alice", "parent"))
        self.assertEqual(context.request_context["actor_profile_user_id"], "alice")
        self.assertNotIn("qq_delivery_context", context.request_context)
        self.assertEqual(context.agent_session.agent_id, request.child_session_id)
        history = self.engine.llm.requests[-1]["post_user_turns"]
        self.assertEqual(history[-1]["tool_call_id"], "call_child_manage")
        self.assertIn('"ok":true', history[-1]["content"])

    def test_desktop_working_agent_management_mutation_reaches_existing_approval(self):
        from unittest.mock import Mock
        from companion_v01.capabilities.authorization.requests import CapabilityApprovalStore
        from companion_v01.tools.handlers.extensions import ManageExtensionToolHandler

        service = Mock()
        approvals = CapabilityApprovalStore()
        self.engine.tool_handlers["manage_extension"] = ManageExtensionToolHandler(
            service=service, approval_store=approvals, config_base_dir=self.root)
        request = replace(self.request, allowed_tools=("capability_invoke", "manage_extension"), sender_kind="human",
            sender_id="desktop:alice", execution_context={**self.request.execution_context,
                "actor_stable_id": "desktop:alice", "actor_profile_user_id": "alice"},
            reply_delivery={"channel": "desktop_workbench", "context": {"session": "parent"}})
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "capability_invoke", "capability_id": "manage_extension", "arguments": {
                "action": "install", "stage_id": "reviewed-stage", "approved_permissions": []},
            TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "call_child_install"}}), response({"text": "Waiting for approval."})]
        result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        service.execute_sync.assert_not_called()
        pending = approvals.list_requests(profile_user_id="alice", include_resolved=False)["approvalRequests"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["actionId"], "manage_extension.install")
        history = self.engine.llm.requests[-1]["post_user_turns"]
        self.assertIn("需要主人批准", history[-1]["content"])
        self.assertNotIn("extension_management_requires_owner", history[-1]["content"])

    def test_rich_human_input_and_steer_use_memcore_rendering_in_both_modes(self):
        manager = self.engine.memcore_manager
        for mode, suffix in (("independent", "c"), ("chat_prefix", "d")):
            with self.subTest(mode=mode):
                manager._memory_config = replace(manager._memory_config, compaction_request_mode=mode)
                child = "subagent_" + suffix * 32
                request = replace(self.request, child_session_id=child,
                    execution_context={**self.request.execution_context, "client_mode": "qq_text",
                        "actor_stable_id": "qq:101", "actor_profile_user_id": "qq_101"})
                record = {"content": "看看引用和转发中的材料", "timestamp": 1770000000,
                    "source_message_id": "qq-first", "channel": "qq_group",
                    "actor_stable_id": "qq:101", "actor_display_name": "小明",
                    "message_addressing": {"mode": "current_request", "addressed_to_assistant": True,
                        "mentions": [{"actor_id": "assistant", "display_name": "助手", "is_assistant": True}],
                        "reply_reference": {"message_id": "qq-quoted", "actor_id": "qq:202",
                                            "actor_display_name": "小红", "excerpt": "待确认的方案"}},
                    "forward_references": [{"forward_id": "f-1", "source_message_id": "qq-first",
                                             "nodes": [{"text": "转发中的要求", "actor_id": "qq:303"}]}],
                    "memory_metadata": {"current_attachment_ids": ["att-fixture"]}}
                self.engine.llm.responses = [response({"text": "已看过引用与转发。"})]
                with patch.object(manager, "begin_input_turn", wraps=manager.begin_input_turn) as opened:
                    result = self.driver(replace(request, task="task body", input_record=record,
                        message_id="first", artifacts=({"handle": "attachment:fixture"},)), cancelled=lambda: False)
                self.assertEqual(result.status, "succeeded", result)
                self.assertEqual(opened.call_args.kwargs["actor_stable_id"], "qq:101")
                self.assertEqual(opened.call_args.args[0]["memory_metadata"]["current_attachment_ids"], ["att-fixture"])
                initial = self.engine.llm.requests[-1]["user_prompt"]
                for token in ("qq-first", "小明", "qq:101", "assistant", "qq-quoted", "转发中的要求",
                              "看看引用和转发中的材料", "attachment:fixture"):
                    self.assertIn(token, initial)
                self.engine.llm.responses = [response({"text": "# 检查结论\n\n已确认，无需修改。"})]
                result = self.driver(replace(request, task="别忘了回归测试", message_id="second",
                    execution_context={**request.execution_context,
                        "actor_stable_id": "qq:202", "actor_profile_user_id": "qq_202"},
                    input_record={"content": "别忘了回归测试", "actor_stable_id": "qq:202",
                        "actor_display_name": "小红", "timestamp": 1770000060, "source_message_id": "qq-steer",
                        "channel": "qq_group"}), cancelled=lambda: False)
                self.assertEqual(result.status, "succeeded", result)
                tail = str(self.engine.llm.requests[-1])
                self.assertIn("小红", tail)
                self.assertIn("qq-steer", tail)
                self.assertIn("别忘了回归测试", tail)
                answer = "# 检查结论\n\n已确认，无需修改。"
                projection = manager.build_context_projection(provider_profile="openai_chat",
                    profile_user_id=child, session_id=child, character_pack_id="")
                self.assertTrue(any(p.get("content") == answer for p in projection["payloads"]))
                self.assertIn("小明", str(projection))
                self.assertIn("小红", str(projection))

    def test_changed_route_fails_before_model_or_tools(self):
        request = replace(self.request, execution_context={**self.request.execution_context, "route_fingerprint": "changed"})
        result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.reason, "subagent_model_route_changed")
        self.assertEqual(self.engine.llm.requests, [])

    def test_child_prompt_uses_own_name_and_parent_pack_identity_without_parent_persona(self):
        from charpack_core.character_resources import DesktopPetCharacterResourceService

        characters = self.root / "characters"
        self.engine.desktop_pet_character_resources = DesktopPetCharacterResourceService(characters_dir=characters)
        for mode, pack_id, parent_name in (("qq_text", "cecilia", "塞西莉亚"),
                                          ("desktop_pet", "reimu", "灵梦")):
            with self.subTest(mode=mode):
                pack = characters / pack_id
                pack.mkdir(parents=True)
                (pack / "character.json").write_text(json.dumps({
                    "identity": {"id": pack_id, "name": parent_name}}, ensure_ascii=False), encoding="utf-8")
                (pack / "persona.md").write_text("PARENT_PERSONA_MUST_NOT_BE_INHERITED", encoding="utf-8")
                content = f"@{parent_name} 让{parent_name}推首歌来"
                record = {"content": content, "timestamp": 1770000000,
                    "source_message_id": "identity-" + mode, "actor_stable_id": "qq:101",
                    "message_addressing": {"mode": "current_request", "addressed_to_assistant": True,
                        "mentions": [{"actor_id": "assistant", "display_name": parent_name, "is_assistant": True}]}}
                request = replace(self.request, label="001", task=content,
                    child_session_id=self.request.child_session_id + "_" + pack_id, input_record=record,
                    execution_context={**self.request.execution_context, "client_mode": mode, "character_pack_id": pack_id})
                self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
                    "type": "web_search", "query": "test", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                    TOOL_INVOCATION_ID_FIELD: "identity-search"}}), response({"text": "Checked."})]
                with patch.object(self.engine, "_resolve_capability_selection",
                                  wraps=self.engine._resolve_capability_selection) as selected:
                    result = self.driver(request, cancelled=lambda: False)
                self.assertEqual(selected.call_args_list[0].kwargs["character_pack_id"], pack_id)
                self.assertEqual(result.status, "succeeded", result)
                first, second = self.engine.llm.requests[-2:]
                identity = json.loads(next(line.removeprefix("Host identity: ")
                    for line in first["system_prompt"].splitlines() if line.startswith("Host identity: ")))
                self.assertEqual(identity, {"child_name": "001", "child_agent_id": request.child_session_id,
                    "parent_name": parent_name, "parent_character_pack_id": pack_id})
                self.assertIn(f"You are 001, a working agent of {parent_name}.", first["system_prompt"])
                self.assertNotIn("PARENT_PERSONA_MUST_NOT_BE_INHERITED", first["system_prompt"])
                self.assertNotIn("shared Bot account", first["system_prompt"])
                self.assertLess(first["system_prompt"].index("Host identity:"),
                                first["system_prompt"].index("[CURRENT REQUEST]"))
                from companion_v01.agent.subagents.preferences import QQ_REPLY_GUIDANCE, PARENT_MESSAGE_GUIDANCE
                self.assertEqual(first["system_prompt"].count(QQ_REPLY_GUIDANCE), 1 if mode == "qq_text" else 0)
                # This child is admitted only for web_search, not agent_message.
                self.assertEqual(first["system_prompt"].count(PARENT_MESSAGE_GUIDANCE), 0)
                self.assertNotIn('{"speech":""}', first["system_prompt"])
                self.assertIn(content, first["user_prompt"])
                self.assertIn(parent_name, first["user_prompt"])
                self.assertEqual(first["system_prompt"], second["system_prompt"])
                self.assertNotIn("send_file(path=...)", first["system_prompt"])
                self.assertNotIn('recipient="parent_model"', first["system_prompt"])

    def test_optional_followup_uses_the_common_silent_finish_contract(self):
        handler = self.engine.tool_handlers["web_search"]
        original = handler.execute
        def execute(**kwargs):
            result = original(**kwargs)
            from companion_v01.tools.results.continuation import resolve_followup
            result.followup = resolve_followup(default="none")
            return result
        with patch.object(handler, "execute", side_effect=execute):
            self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
                "type": "web_search", "query": "test", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "final-action",
            }}), response({"status": "succeeded", "summary": "Parent still gets the final report."})]
            result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(result.summary, "")
        self.assertEqual(len(self.engine.llm.requests), 1)

    def test_fifty_ordinary_rounds_keep_prompt_schema_and_paired_history_stable(self):
        self.engine._max_tool_rounds = lambda **_kwargs: 60
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "web_search", "query": str(index), TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "search_" + str(index)}}) for index in range(50)]
        self.engine.llm.responses.append(response({"status": "succeeded", "summary": "All completed."}))
        result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        first = self.engine.llm.requests[0]
        for item in self.engine.llm.requests[1:]:
            for key in ("system_prompt", "user_prompt", "native_tools"):
                self.assertEqual(first[key], item[key])
        history = self.engine.llm.requests[-1]["post_user_turns"]
        self.assertEqual(len(history), 100)
        self.assertEqual([m["tool_call_id"] for m in history if m["role"] == "tool"],
                         ["search_" + str(index) for index in range(50)])

    def test_child_deferred_mcp_load_and_invoke_keep_native_tools_stable(self):
        from tests.test_capability_adapter_mcp_orchestration import write_profile_config
        write_profile_config(self.root, "alice", prompt_exposed=False, allowlist=["echo"])
        request = replace(self.request, allowed_tools=("capability_list", "capability_load", "capability_invoke", "mcp.demo.echo"))
        def invoke_after_load(kwargs):
            messages = kwargs["post_user_turns"]
            result = next(message["content"] for message in messages if message.get("tool_call_id") == "load")
            receipt = json.loads(result.split("\n",1)[1])
            self.assertEqual(receipt["accepted_ids"], ["mcp.demo.echo"])
            self.assertTrue(any(message.get("role") == "user" and "mcp.demo.echo" in str(message.get("content"))
                                for message in messages))
            return response({NATIVE_TOOL_CALL_FIELD:{"type":"capability_invoke",
                "capability_id":"mcp.demo.echo", "arguments":{"text":"child"},
                TOOL_SOURCE_FIELD:NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD:"invoke"}})
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD:{"type":"capability_load",
            "capability_ids":["mcp.demo.echo"],TOOL_SOURCE_FIELD:NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD:"load"}}),
            invoke_after_load, response({"status":"succeeded","summary":"Called MCP."})]
        observed = []
        async def caller(_self, *, server, tool_name, arguments):
            observed.append((tool_name,arguments))
            return {"content":[{"type":"text","text":"child complete"}],"isError":False}
        with patch("companion_v01.mcp.transport.dispatch.McpToolCaller.__call__",caller):
            result = self.driver(request,cancelled=lambda:False)
        self.assertEqual(result.status,"succeeded",result)
        self.assertEqual(observed,[("echo",{"text":"child"})])
        first,loaded,later = self.engine.llm.requests
        self.assertIn("mcp.demo.echo", str(first))
        self.assertIn(request.task, first["user_prompt"])
        self.assertIn("time:", first["user_prompt"])
        self.assertNotIn("mcp_demo_echo",str(first["native_tools"]))
        self.assertEqual(first["native_tools"],loaded["native_tools"])
        self.assertEqual(first["native_tools"],later["native_tools"])
        self.assertEqual(first["user_prompt"],later["user_prompt"])
        self.assertIn("child complete",str(later["post_user_turns"]))

    def install_local_skill_loader(self):
        from companion_v01.skills.registry import SkillRegistry
        from companion_v01.tools.handlers.skills import LoadSkillToolHandler

        bundled = self.root / "bundled" / "demo"
        bundled.mkdir(parents=True)
        (bundled / "SKILL.md").write_text("---\nname: demo\ndescription: Local demo.\n---\n\nVerified skill body.", encoding="utf-8")
        registry = SkillRegistry(bundled_root=bundled.parent, managed_root=self.root / "managed",
            execution_workspace_root=self.root / "workspace")
        self.engine.tool_handlers["load_skill"] = LoadSkillToolHandler(registry=registry)

    def test_parent_resident_skill_loader_stays_directly_callable_in_child(self):
        self.install_local_skill_loader()
        request = replace(self.request, allowed_tools=("load_skill", "capability_invoke"))
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "load_skill", "name": "demo", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "direct-skill"}}), response({"text": "Manual read."})]
        result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        first, second = self.engine.llm.requests[-2:]
        self.assertIn("load_skill", {spec["function"]["name"] for spec in first["native_tools"]})
        self.assertIn("Verified skill body.", second["post_user_turns"][-1]["content"])
        self.assertNotIn("tool_not_declared", str(second["post_user_turns"]))

    def test_bad_tool_arguments_return_paired_feedback_and_allow_correction(self):
        self.install_local_skill_loader()
        request = replace(self.request, allowed_tools=("load_skill", "capability_invoke"))
        invalid = {"type": "load_skill", "name": "",
            TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "bad-skill"}
        corrected = {"type": "load_skill", "name": "demo", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "corrected-skill"}
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: invalid}),
            response({NATIVE_TOOL_CALL_FIELD: corrected}), response({"text": "Corrected and verified."})]
        handler = self.engine.tool_handlers["load_skill"]
        with patch.object(handler, "execute", wraps=handler.execute) as execute:
            result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(execute.call_count, 1)
        feedback = self.engine.llm.requests[1]["post_user_turns"][-1]
        self.assertEqual(feedback["tool_call_id"], "bad-skill")
        self.assertIn("name", feedback["content"])
        paired = [m["tool_call_id"] for m in self.engine.llm.requests[-1]["post_user_turns"] if m["role"] == "tool"]
        self.assertEqual(paired, ["bad-skill", "corrected-skill"])
        self.assertIn("Verified skill body.", self.engine.llm.requests[-1]["post_user_turns"][-1]["content"])

    def test_long_tool_returns_id_and_resumes_child_without_parent_delivery(self):
        import threading
        from companion_v01.tools.definitions.browser import WEB_SEARCH_TOOL_SPEC
        from companion_v01.tools.contracts import ToolMetadata
        handler = self.engine.tool_handlers["web_search"]
        handler.tool_spec = lambda: replace(WEB_SEARCH_TOOL_SPEC, execution_class="long_task")
        handler.tool_metadata = lambda: ToolMetadata(operation="write")
        release, started = threading.Event(), threading.Event()
        background = BackgroundTaskRunner({"host-jobs": 2})
        self.addCleanup(background.close)
        self.addCleanup(release.set)
        store = HostJobStore(self.root / "nested-jobs.db")
        parent_deliveries = []
        self.engine.host_tool_jobs = HostToolJobRuntime(engine=self.engine, store=store, background_tasks=background,
            conversation_ref_issuer=lambda ctx: "parent-ref", terminal_callback=lambda job: parent_deliveries.append(job) or True)
        def execute(*, call, context):
            self.assertEqual(context.agent_session.agent_id, self.request.child_session_id)
            self.assertEqual(context.agent_session.working_directory, self.request.working_directory)
            if call["query"] == "slow":
                started.set()
                if not release.wait(4):
                    raise RuntimeError("independent_work_never_started")
            else:
                self.assertTrue(started.wait(2))
                release.set()
            return ToolExecutionResult(tool_type="web_search", followup_context="finished:" + call["query"])
        handler.execute = execute
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "web_search", "query": word, "background": word == "slow", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: word}}) for word in ("slow", "independent")]
        def final_after_completion(_kwargs):
            self.assertTrue(background.wait_idle(lane="host-jobs", timeout=2))
            self.assertTrue(background.wait_idle(lane="host-job-completions", timeout=2))
            return response({NATIVE_TOOL_CALL_FIELD: {
                "type": "web_search", "query": "verify", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "verify"}})
        self.engine.llm.responses.append(final_after_completion)
        self.engine.llm.responses.extend([response({"status": "succeeded", "summary": "Both verified."}) for _ in range(4)])
        result = self.driver(replace(self.request, conversation_ref="parent-ref"), cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertTrue(release.is_set())
        self.assertRegex(self.engine.llm.requests[1]["post_user_turns"][-1]["content"], r"^task_ref=task\d+; status=(?:queued|running)$")
        self.assertIn("finished:slow", str(self.engine.llm.requests[-1]["post_user_turns"]))
        self.assertIn("task.work.completed", str(self.engine.llm.requests[-1]["post_user_turns"]))
        self.assertEqual(parent_deliveries, [])
        self.assertEqual(store.pending_completions(), [])
        self.assertEqual(self.engine.llm.requests[0]["system_prompt"], self.engine.llm.requests[-1]["system_prompt"])
        self.assertEqual(self.engine.llm.requests[0]["native_tools"], self.engine.llm.requests[-1]["native_tools"])

    def test_normal_final_does_not_wait_for_or_cancel_background_work(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from companion_v01.tools.definitions.browser import WEB_SEARCH_TOOL_SPEC
        release = threading.Event()
        waiting = threading.Event()
        background = BackgroundTaskRunner({"host-jobs": 1})
        self.addCleanup(background.close)
        self.addCleanup(release.set)
        store = HostJobStore(self.root / "unfinished-jobs.db")
        delivered = []
        self.engine.host_tool_jobs = HostToolJobRuntime(engine=self.engine, store=store, background_tasks=background,
            conversation_ref_issuer=lambda ctx: "parent-ref", terminal_callback=lambda job: delivered.append(job) or True)
        handler = self.engine.tool_handlers["web_search"]
        handler.tool_spec = lambda: replace(WEB_SEARCH_TOOL_SPEC, execution_class="long_task")
        def execute(**_kwargs):
            release.wait(4)
            return ToolExecutionResult(tool_type="web_search", followup_context="Actual late result")
        handler.execute = execute
        def while_working(_kwargs):
            waiting.set()
            return response({"text": "Still waiting for the actual result."})
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "web_search", "query": "slow", "background": True, TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "unfinished"}}), while_working,
            response({"text": "Verified after the actual result."})]
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(self.driver, replace(self.request, conversation_ref="parent-ref"), cancelled=lambda: False)
            try:
                self.assertTrue(waiting.wait(3))
                result = future.result(timeout=2)
                self.assertEqual(result.status, "succeeded", result)
                self.assertEqual(len(self.engine.llm.requests), 2)
            finally:
                release.set()
            result = future.result(timeout=4)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(len(self.engine.llm.requests), 2)
        self.assertTrue(background.wait_idle(lane="host-jobs", timeout=3))
        self.assertTrue(background.wait_idle(lane="host-job-completions", timeout=3))
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0].payload["agent_session"]["agent_id"], self.request.child_session_id)
        self.assertEqual(delivered[0].result_summary, "Actual late result")

    def test_child_parallel_reads_use_shared_scheduler_and_paired_history(self):
        import threading
        from companion_v01.tools.contracts import ToolMetadata
        from companion_v01.tools.protocol.invocation import NATIVE_TOOL_CALLS_FIELD
        barrier = threading.Barrier(2)
        handler = self.engine.tool_handlers["web_search"]
        handler.tool_metadata = lambda: ToolMetadata(operation="read")
        def execute(*, call, context):
            barrier.wait(timeout=3)
            return ToolExecutionResult(tool_type="web_search", followup_context=call["query"])
        handler.execute = execute
        self.engine.llm.responses = [response({NATIVE_TOOL_CALLS_FIELD: [
            {"type": "web_search", "query": word, TOOL_SOURCE_FIELD: NATIVE_OPENAI,
             TOOL_INVOCATION_ID_FIELD: "search_" + word} for word in ("one", "two")
        ]}), response({"status": "succeeded", "summary": "Both searches completed."})]
        result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        history = self.engine.llm.requests[-1]["post_user_turns"]
        self.assertEqual([m["tool_call_id"] for m in history if m["role"] == "tool"], ["search_one", "search_two"])
        self.assertEqual([m["content"] for m in history if m["role"] == "tool"], ["one", "two"])

    def test_invalid_tool_request_gets_host_feedback_then_can_be_corrected(self):
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "not_a_real_tool", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "bad_tool",
        }}), response({NATIVE_TOOL_CALL_FIELD: {
            "type": "web_search", "query": "corrected", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "good_tool",
        }}), response({"status": "succeeded", "summary": "Corrected request, search completed."})]
        result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        feedback = self.engine.llm.requests[1]["post_user_turns"][-1]["content"]
        self.assertIn("not_a_real_tool", feedback)
        self.assertIn('"executed":false', feedback)
        history = self.engine.llm.requests[2]["post_user_turns"]
        self.assertEqual([m["role"] for m in history], ["assistant", "tool", "assistant", "tool"])
        self.assertEqual([m["tool_call_id"] for m in history if m["role"] == "tool"], ["bad_tool", "good_tool"])

    def test_tool_images_and_verified_artifact_receipts_reach_child_and_parent(self):
        image = {"attachment_id": "sample-image", "attachment_handle": "img_sample",
                 "mime_type": "image/png", "data_url": "data:image/png;base64,AAAA"}
        handler = self.engine.tool_handlers["web_search"]
        handler.execute = lambda **kwargs: ToolExecutionResult(tool_type="web_search",
            followup_context="Image loaded.", model_image_inputs=[image],
            state_updates={"generated_handles": ["gen_actual"]})
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "web_search", "query": "sample", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "image_search",
        }}), response({"status": "succeeded", "summary": "Image inspected.",
                       "artifact_handles": ["gen_model_invented"]})]
        result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual([item["handle"] for item in result.artifacts], ["gen_actual"])
        second = self.engine.llm.requests[1]
        history = second["post_user_turns"]
        image_messages = [m for m in history if isinstance(m.get("content"), list)]
        self.assertTrue(image_messages, history)
        self.assertIn("img_sample", str(image_messages))

    def test_real_llm_adapter_preserves_multi_round_native_calls_and_reasoning(self):
        import httpx
        from openai import OpenAI
        requests = []
        def respond(request):
            payload = json.loads(request.content)
            requests.append(payload)
            index = len(requests)
            if index <= 2:
                message = {"role": "assistant", "content": None, "reasoning_content": f"reasoning-{index}",
                    "tool_calls": [{"id": f"call_{index}", "type": "function", "function": {
                        "name": "web_search", "arguments": json.dumps({"query": f"query-{index}"})}}]}
            else:
                message = {"role": "assistant", "content": "Two searches verified."}
            return http_completion(payload, message, index=index)
        client = OpenAI(api_key="test-key-not-a-secret", base_url="http://test.invalid/v1",
                        http_client=httpx.Client(transport=httpx.MockTransport(respond)))
        self.addCleanup(client.close)
        client._akane_protocol = "openai"
        bundle = ModelBundle(client, "deepseek-test")
        with patch.object(LLMRuntime, "_build_chat_bundle", return_value=bundle), \
             patch.object(LLMRuntime, "_build_aux_bundle", return_value=bundle), \
             patch.object(LLMRuntime, "_build_memcore_summary_bundle", return_value=bundle), \
             patch.object(LLMRuntime, "_build_vision_bundle", return_value=None):
            self.engine.llm = LLMRuntime(settings=BotSettingsView(), log_dir=self.root / "llm-logs")
        target = self.engine.llm.resolve_turn_execution_target(has_real_images=False)
        request = replace(self.request, model=target.model, execution_context={**self.request.execution_context,
            "route_fingerprint": model_route_fingerprint(target)})
        result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(len(requests), 3)
        tool_messages = [m for m in requests[-1]["messages"] if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in tool_messages], ["call_1", "call_2"])
        assistants = [m for m in requests[-1]["messages"] if m["role"] == "assistant"]
        self.assertEqual([m["reasoning_content"] for m in assistants], ["reasoning-1", "reasoning-2"])
        self.assertEqual(requests[0]["tools"], requests[-1]["tools"])
        self.assertEqual(requests[0]["messages"][0], requests[-1]["messages"][0])

    def test_real_file_task_finishes_in_the_bound_human_channel_without_parent_model_input(self):
        store = MemoryStore(self.root / "legacy")
        service = ProjectWorkspaceService(store=store, execution_workspace_root=self.root / "execution")
        provider = TrustedLocalExecutor(workspace_root=self.root / "execution", run_log_dir=self.root / "runlogs")
        project = self.root / "project"
        project.mkdir()
        (project / "source.py").write_text("answer = 42\n", encoding="utf-8")
        self.engine.store = store
        self.engine.execution_provider = provider
        self.engine.tool_handlers = {
            "project_inspect": ProjectInspectToolHandler(service=service, execution_provider=provider),
            "write_file": WorkspaceWriteToolHandler(service=service, execution_provider=provider),
        }
        self.engine.llm.responses = [
            response({NATIVE_TOOL_CALL_FIELD: {"type": "project_inspect", "action": "read", "path": "source.py",
                TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "read_source"}}),
            response({NATIVE_TOOL_CALL_FIELD: {"type": "write_file", "path": "audit.md", "content": "Verified answer = 42.\n",
                TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "write_report"}}),
            response({"status": "succeeded", "summary": "Read source.py and wrote audit.md in the shared project."}),
        ]
        jobs = HostJobStore(self.root / "jobs.db")
        background = BackgroundTaskRunner({"subagents": 1})
        self.addCleanup(background.close)
        delivered = []
        completions = HostToolJobRuntime(engine=self.engine, store=jobs, background_tasks=background,
            terminal_callback=lambda job: delivered.append(_host_job_completion_request(job)) or True)
        registry = SubagentProviderRegistry()
        registry.register(InProcessSubagentProvider(self.driver))
        runtime = HostSubagentJobRuntime(store=jobs, background_tasks=background, providers=registry,
            provider_name="in_process", completion_publisher=completions.publish_completion)
        from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
        from companion_v01.conversation.agent_messages import AgentReplySenders
        import asyncio
        self.engine.host_subagent_jobs = runtime
        self.engine.host_tool_jobs = completions
        self.engine.job_store = jobs
        self.engine.agent_reply_senders = AgentReplySenders()
        self.engine.agent_reply_senders.register("desktop_pet", lambda **kwargs: delivered.append(kwargs) or {"ok": True, "status": "sent"})
        completions.terminal_callback = lambda job: asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
        owner = HostJobOwner("alice", "parent")
        result = runtime.submit(owner=owner, task="Read source.py and write an audit report.",
            working_directory=str(project), allowed_tools=("project_inspect", "write_file"),
            model="test", reasoning_effort="high", execution_context=dict(self.request.execution_context),
            conversation_ref="parent-ref", channel="desktop_pet", character_pack_id="reimu", tool_call_id="spawn-test",
            reply_delivery={"channel": "desktop_pet", "context": {"session_id": "parent"}})
        self.assertTrue(result["ok"], result)
        self.assertTrue(background.wait_idle(lane="subagents", timeout=5))
        self.assertTrue(background.wait_idle(lane="host-job-completions", timeout=5))
        job = jobs.get(result["job_id"], owner=owner)
        self.assertEqual(job.status, "succeeded", job)
        self.assertTrue((project / "audit.md").exists(), self.engine.llm.requests[-1]["post_user_turns"])
        self.assertEqual((project / "audit.md").read_text(), "Verified answer = 42.\n")
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]["delivery_context"]["session_id"], "parent")
        self.assertIn("audit.md", delivered[0]["text"])
        self.assertEqual(job.completion_status, "delivered")

    def test_fallback_truncation_and_empty_final_are_not_success(self):
        for payload in (response({}, fallback=True), response({}, error="response_truncated"), response({"status": "succeeded"})):
            with self.subTest(payload=payload):
                # Each child has a distinct audit stream.
                import uuid
                request = replace(self.request, child_session_id="subagent_" + uuid.uuid4().hex)
                self.engine.llm.responses = [payload] * 3
                result = self.driver(request, cancelled=lambda: False)
                self.assertEqual(result.status, "failed")

    def test_parent_native_spawn_uses_current_project_and_returns_before_child(self):
        self._check_parent_spawn(inherit=False)

    def test_native_snapshot_child_first_sdk_request_is_frozen_before_batch(self):
        self._check_parent_spawn(inherit=True)

    def _check_parent_spawn(self, *, inherit):
        import threading
        from companion_v01.tools.handlers.mcp_management import InvokeMcpToolHandler
        from tests.test_capability_adapter_mcp_orchestration import write_profile_config
        write_profile_config(self.root, "alice", prompt_exposed=False, allowlist=["echo"])
        self.engine.tool_handlers["invoke_mcp"] = InvokeMcpToolHandler()
        store = MemoryStore(self.root / "parent-store")
        service = ProjectWorkspaceService(store=store, execution_workspace_root=self.root / "execution")
        provider = TrustedLocalExecutor(workspace_root=self.root / "execution", run_log_dir=self.root / "runlogs")
        project_scope = service.scope_for(profile_user_id="alice", session_id="parent", client_mode="desktop_pet")
        project = service.create(scope=project_scope, display_name="Parent project")
        self.engine.store = store
        self.engine.execution_provider = provider
        self.engine.tool_handlers["manage_project_workspace"] = ManageProjectWorkspaceToolHandler(service=service, execution_provider=provider)
        background = BackgroundTaskRunner({"subagents": 1})
        release = threading.Event()
        self.addCleanup(background.close)
        self.addCleanup(release.set)
        background.submit(lane="subagents", name="hold", fn=release.wait, args=(10,))
        jobs = HostJobStore(self.root / "spawn-jobs.db")
        registry = SubagentProviderRegistry()
        registry.register(InProcessSubagentProvider(self.driver))
        runtime = HostSubagentJobRuntime(store=jobs, providers=registry, provider_name="in_process", background_tasks=background)
        authority = ConversationReferenceAuthority(self.root / "conversation.key", instance_id="test")
        requests = []
        if inherit:
            from openai import OpenAI
            from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy
            self.engine.owner_private_policy = OwnerPrivateSessionPolicy(enabled=False, master_qq="", references=authority,
                manager=self.engine.memcore_manager)
            def respond(req):
                payload = json.loads(req.content)
                requests.append(payload)
                return http_completion(payload, {"role": "assistant", "content": "child-only-answer"})
            sdk = OpenAI(api_key="test-only", base_url="http://test.invalid/v1", http_client=httpx.Client(transport=httpx.MockTransport(respond)))
            self.addCleanup(sdk.close)
            sdk._akane_protocol = "openai"
            bundle = ModelBundle(sdk, "test-chat")
            with patch.object(LLMRuntime, "_build_chat_bundle", return_value=bundle), patch.object(LLMRuntime, "_build_aux_bundle", return_value=bundle), patch.object(LLMRuntime, "_build_memcore_summary_bundle", return_value=bundle), patch.object(LLMRuntime, "_build_vision_bundle", return_value=None):
                self.engine.llm = LLMRuntime(settings=BotSettingsView(), log_dir=self.root / "logs")
        target = self.engine.llm.resolve_turn_execution_target(has_real_images=False)
        from companion_v01.conversation.agent_messages import AgentMessageService
        self.engine.host_subagent_jobs = runtime
        self.engine.agent_messages = AgentMessageService(engine=self.engine, subagent_jobs=runtime,
            conversation_ref_issuer=authority.issue)
        self.engine.tool_handlers["spawn_subagent"] = SpawnSubagentToolHandler(
            engine=self.engine, runtime=runtime, conversation_ref_issuer=authority.issue)
        client = self.engine._resolve_client_protocol_context({"client_mode": "desktop_pet"})
        selection = self.engine._resolve_capability_selection(client_context=client, profile_user_id="alice", session_id="parent")
        self.assertIn("spawn_subagent", selection.schema_tool_names)
        spawn = {"type": "spawn_subagent", "task": "Summarize the task scope.",
                 **({"inherit_context": True} if inherit else {}),
                 TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "parent_spawn"}
        native = ({NATIVE_TOOL_CALLS_FIELD: [spawn, {"type": "spawn_subagent", "label": "sibling-only-label",
                  TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "sibling-spawn"}]}
                  if inherit else {NATIVE_TOOL_CALL_FIELD: spawn})
        output, calls, rejected = self.engine._prepare_tool_round_decisions(
            final_output={**native,
                TOOL_CAPABILITY_SELECTION_FIELD: selection},
            user_message="delegate", client_context=client, profile_user_id="alice", session_id="parent")
        self.assertEqual(rejected, [])
        record = {"source_id": "parent-input", "role": "user", "content": "parent-fenced-content", "timestamp": 1}
        opened = self.engine.memcore_manager.begin_input_turn(record, profile_user_id="alice", session_id="parent",
                                                              character_pack_id="reimu")
        if inherit:
            stored = self.engine.memcore_manager.record_tool_batch(turn_id=opened['turn_id'], profile_user_id='alice',
                session_id='parent', character_pack_id='reimu', exchanges=[{'tool_name':'parent_only_archived_tool',
                'tool_input':{'query':'historical'}, 'tool_call_id':'prior-call', 'result':'verified-before-dispatch',
                'timestamp':1, 'source_id_prefix':'prior-trace', 'result_status':'success'}])
            self.assertTrue(stored['ok'], stored)
        if not inherit:
            self.engine.llm.responses = [response({"status": "succeeded", "summary": "Task scope reviewed."})]
        latest = service.create(scope=project_scope, display_name="Selected after parent started")
        results, _events = self.engine._execute_and_record_tool_batch(
            tool_calls=calls, final_output=output, tool_results=[], tool_events=[], tool_followups=[], tool_turns=[],
            recent_raw_for_turn=[], profile_user_id="alice", session_id="parent", character_pack_id="reimu", now_ts=1,
            current_user_source_id="parent-input", client_context=client, memory_exclude_source_ids=[],
            request_context={"_turn_working_directory": project["working_directory"],
                "_memory_desktop_ref": authority.issue_desktop(profile_user_id="alice", session_id="parent", character_pack_id="reimu")},
            tool_history_turns=[], memcore_turn_id=opened["turn_id"], execution_target=target)
        accepted = results[0].stream_events[0]
        self.assertEqual(accepted["status"], "accepted", results[0])
        job = jobs.get(accepted["job_id"], owner=HostJobOwner("alice", "parent"))
        self.assertEqual(job.status, "queued")
        self.assertEqual(authority.resolve(job.delivery_target)["character"], "reimu")
        self.assertEqual(job.payload["working_directory"], latest["working_directory"])
        self.assertIn("spawn_subagent", job.payload["allowed_tools"])
        self.assertIn("manage_project_workspace", job.payload["allowed_tools"])
        self.assertIn("mcp.demo.echo", job.payload["allowed_tools"])
        self.assertNotIn("mcp.demo.echo", selection.schema_tool_names)
        self.assertEqual(job.payload["execution_context"]["route_fingerprint"], model_route_fingerprint(target))
        self.assertEqual(requests if inherit else self.engine.llm.requests, [])
        if inherit:
            self.assertEqual(results[1].capability_result.value['status'], 'registered')
            parent = self.engine.memcore_manager._get_system(profile_user_id='alice', session_id='parent', character_pack_id='reimu')
            from memcore import EntryOrigin, TimelineEntryInput, TurnRole
            parent.append_entry(TimelineEntryInput(source_id='late-input', kind='message.user', origin=EntryOrigin.USER,
                turn_role=TurnRole.INTERMEDIATE, semantic_text='late-parent-text', payload={'text':'late-parent-text'}),
                turn_id=opened['turn_id'])
        release.set()
        self.assertTrue(background.wait_idle(lane="subagents", timeout=5))
        self.assertEqual(jobs.get(job.job_id, owner=job.owner).status, "succeeded")
        if inherit:
            self.assertEqual(len(requests), 1)
            history = requests[0]['messages']
            self.assertIn('parent-fenced-content', str(history))
            self.assertIn('Summarize the task scope.', str(history))
            self.assertIn('verified-before-dispatch', str(history))
            self.assertNotIn('parent_only_archived_tool', {t['function']['name'] for t in requests[0]['tools']})
            self.assertNotIn('parent_spawn', str(history))
            self.assertNotIn('sibling-only-label', str(history))
            self.assertNotIn('late-parent-text', str(history))
            self.assertNotIn(job.delivery_target, str(history))
            self.assertNotIn('child-only-answer', str(self.engine.memcore_manager.build_context_projection(
                provider_profile='openai_chat', profile_user_id='alice', session_id='parent', character_pack_id='reimu')))

    def test_slow_agent_and_its_stop_do_not_block_or_cancel_another_agent(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading

        entered = threading.Event()
        release = threading.Event()

        def slow_response(_kwargs):
            entered.set()
            if not release.wait(12):
                raise TimeoutError("slow-agent fixture was not released")
            return response({"status": "succeeded", "summary": "Late slow reply"})

        self.engine.llm.responses = [slow_response,
            response({"status": "succeeded", "summary": "Independent reply before stop"}),
            response({"status": "succeeded", "summary": "Independent reply after stop"})]
        other = replace(self.request, child_session_id="subagent_" + "c" * 32)
        with ThreadPoolExecutor(max_workers=2) as pool:
            slow = pool.submit(self.driver, self.request, cancelled=lambda: False)
            try:
                self.assertTrue(entered.wait(5))
                fast = pool.submit(self.driver, other, cancelled=lambda: False)
                first = fast.result(timeout=5)
                self.assertEqual(first.status, "succeeded", first)
                self.assertEqual(first.reply_text, "Independent reply before stop")
                self.assertFalse(slow.done())

                self.assertTrue(self.driver.control(self.request.child_session_id, "stop")["ok"])
                following = pool.submit(self.driver, other, cancelled=lambda: False)
                second = following.result(timeout=5)
                self.assertEqual(second.status, "succeeded", second)
                self.assertEqual(second.reply_text, "Independent reply after stop")
                self.assertFalse(slow.done())
            finally:
                release.set()
            self.assertEqual(slow.result(timeout=5).status, "cancelled")

    def test_cancel_mid_batch_records_all_pairs_and_preserves_actual_artifacts(self):
        import threading
        from companion_v01.tools.contracts import ToolMetadata
        from companion_v01.tools.definitions.browser import WEB_SEARCH_TOOL_SPEC
        from companion_v01.tools.protocol.invocation import NATIVE_TOOL_CALLS_FIELD
        cancelled = threading.Event()
        handler = self.engine.tool_handlers["web_search"]
        # The fixture creates a file, so its canonical spec must be effectful.
        # Metadata alone cannot override read-only scheduling; that made this
        # serial-cancellation assertion race a legitimately parallel batch.
        handler.tool_spec = lambda: replace(WEB_SEARCH_TOOL_SPEC, idempotency="effectful")
        handler.tool_metadata = lambda: ToolMetadata(operation="write")
        def execute(**kwargs):
            cancelled.set()
            return ToolExecutionResult(tool_type="web_search", followup_context="Created report.",
                                       state_updates={"generated_handles": ["gen_verified"]})
        handler.execute = execute
        self.engine.llm.responses = [response({NATIVE_TOOL_CALLS_FIELD: [
            {"type": "web_search", "query": str(n), TOOL_SOURCE_FIELD: NATIVE_OPENAI,
             TOOL_INVOCATION_ID_FIELD: "call_" + str(n)} for n in range(2)
        ]})]
        with patch.object(self.engine, "_record_memcore_tool_batch", wraps=self.engine._record_memcore_tool_batch) as record:
            result = self.driver(self.request, cancelled=cancelled.is_set)
        self.assertEqual(result.status, "cancelled", result)
        self.assertEqual([item["handle"] for item in result.artifacts], ["gen_verified"])
        items = record.call_args.kwargs["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1][1].stream_events[0]["status"], "cancelled")

    def test_cancel_before_request_never_calls_model(self):
        result = self.driver(self.request, cancelled=lambda: True)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(self.engine.llm.requests, [])

    def test_silent_timeout_fails_after_only_one_additional_model_request(self):
        self.engine.llm.responses = [provider_failure(httpx.ReadTimeout("")), provider_failure(httpx.ReadTimeout(""))]
        result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "failed", result)
        self.assertEqual(result.reason, "provider_timeout")
        self.assertEqual(len(self.engine.llm.requests), 2)

    def test_silent_transient_failure_recovers_once_and_runs_the_tool_once(self):
        self.engine.llm.responses = [
            provider_failure(httpx.ConnectError("")),
            response({NATIVE_TOOL_CALL_FIELD: {
                "type": "web_search", "query": "after-retry", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "call_after_retry",
            }}),
            response({"status": "succeeded", "summary": "Retried once and finished."}),
        ]
        result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(len(self.engine.llm.requests), 3)
        executed = [item["tool_call_id"] for item in self.engine.llm.requests[-1]["post_user_turns"]
                    if item["role"] == "tool"]
        self.assertEqual(executed, ["call_after_retry"])


if __name__ == "__main__":
    unittest.main()
