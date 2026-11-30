"""End-to-end orchestration projection boundary tests.

Verifies the real outer ``capability_exec`` dispatch path through
``AkaneMemoryEngine._execute_and_record_tool_batch`` -> MemCore
``record_tool_batch`` / ``build_open_turn_projection`` /
``build_context_projection`` -> ``_prepare_generation_request`` ->
``LLMRuntime._build_completion_kwargs`` provider wire payload.

Assertions ensure the model wire only receives the program's filtered return
value, bounded console summary, subcall/task ledger, and metadata-only
workspace notice—never raw child tool payloads or duplicate child exchanges.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from memcore import ChatContextSnapshot

import config
from companion_v01.bots.bindings.jobs import REFERENCE_STORE_TOOLS
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.model_runtime.contracts import ModelBundle, ModelExecutionTarget
from companion_v01.prompts.contracts import ContextRequest
from companion_v01.tools.exposure.projection import route_invocation
from companion_v01.tools.protocol.invocation import (
    NATIVE_OPENAI,
    TOOL_CAPABILITY_SELECTION_FIELD,
    TOOL_INVOCATION_ID_FIELD,
    TOOL_MODEL_ARGUMENTS_FIELD,
    TOOL_MODEL_NAME_FIELD,
    TOOL_SOURCE_FIELD,
)


RAW_FILLER_TOKEN = "SUBCALL_RAW_FILLER_TOKEN"
SECRET_RAW_CONTENT_TOKEN = "SECRET_RAW_SUBCALL_TEXT_DO_NOT_LEAK"
WORKSPACE_ONLY_TOKEN = "WS_PRIVATE_MARKER_3"


class _FakeClient:
    def __init__(self, protocol: str = "openai", *, base_url: str = "") -> None:
        self._akane_protocol = protocol
        self.base_url = base_url


class _SummaryLLM:
    def __init__(self) -> None:
        self.index = 0

    def call_aux_json(self, *, prompt_cache_key, **kwargs):
        if prompt_cache_key == "memcore:summary":
            idx = self.index
            self.index += 1
            return {
                "memory_title": f"needle card {idx}",
                "diary_summary": f"归档摘要 {idx}",
                "period_label": "历史",
                "event_type": "对话",
                "importance": 0.7,
                "key_events": ["needle"],
                "core_facts": ["needle"],
            }
        return {
            "semantic_summary": "长期 needle 主题",
            "importance": 0.8,
            "stable_facts": ["needle"],
            "recurring_topics": ["needle"],
            "important_people": [],
            "open_loops": [],
        }


def _desktop_client() -> ClientProtocolContext:
    return ClientProtocolContext(
        requested_mode=ClientMode.DESKTOP_PET,
        effective_mode=ClientMode.DESKTOP_PET,
    )


def _seed_compacted_needle_memories(engine: AkaneMemoryEngine, *, scope: dict[str, str]) -> None:
    summary_llm = _SummaryLLM()
    manager = engine.memcore_manager
    system = manager._get_system(**scope)
    profile = "openai_chat"
    with patch.object(engine.llm, "call_memcore_json", summary_llm.call_aux_json):
        # Each explicit receipt leaves the two newest completed rounds intact.
        # Three successive eligible prefixes yield three searchable cards.
        for index in range(5):
            ts = 1700000000 + index * 120
            evidence = index < 3
            opened = manager.begin_input_turn(
                {
                    "source_id": f"seed-user-{index}" if evidence else f"trailing-chat-{index}",
                    "content": (
                        f"needle evidence {index}; "
                        f"{SECRET_RAW_CONTENT_TOKEN}_{index}; "
                        + (f"{RAW_FILLER_TOKEN} " * 220)
                    ) if evidence else "日常寒暄：今天天气不错。",
                    "timestamp": ts,
                },
                **scope,
            )
            assert opened["ok"], opened
            completed = manager.complete_input_turn(
                turn_id=opened["turn_id"],
                assistant_record={
                    "source_id": f"seed-assistant-{index}",
                    "content": f"已记录历史片段 {index}。",
                    "timestamp": ts + 1,
                },
                provider_output_raw=f"已记录历史片段 {index}。",
                memory_metadata=None,
                **scope,
            )
            assert completed["ok"], completed
            if index < 2:
                continue
            projection = system.build_context_projection(provider_profile=profile)
            receipt = ChatContextSnapshot(
                profile, projection.payloads, tuple(item.source_ids for item in projection.messages), object(),
                projection_generations=(projection.compaction_generation, projection.projection_generation),
            )
            system.capture_chat_context(receipt)
            assert system.report_chat_input_usage(receipt, system.config.tool_card_input_token_trigger)
            compacted = manager.compact_due_sync(provider_profile=profile, **scope)
            assert compacted["ok"], compacted
            stats = compacted["stats"]
            assert (stats["status"], stats["compaction_stage"]) == ("compacted", "history"), stats
            assert f"seed-user-{index - 2}" in stats["summary_source_ids"], stats


class OrchestrationProjectionBoundaryTests(unittest.TestCase):
    def _build_engine(self, temp_dir: str) -> AkaneMemoryEngine:
        base = Path(temp_dir)
        engine_dir = base / "engine"
        engine_dir.mkdir(parents=True, exist_ok=True)
        engine = AkaneMemoryEngine(base_dir=engine_dir)
        job_store = HostJobStore(engine.store.db_path)
        conversation_refs = ConversationReferenceAuthority(
            base / "conversation.key",
            instance_id="test-orchestration-projection",
        )
        engine.job_store = job_store
        if engine.memcore_manager is not None:
            engine.memcore_manager.reference_store = job_store
        for name in REFERENCE_STORE_TOOLS:
            handler = engine.tool_handlers.get(name)
            if handler is not None:
                handler.reference_store = job_store
        engine.host_tool_jobs = HostToolJobRuntime(
            engine=engine,
            store=job_store,
            background_tasks=engine.background_tasks,
            conversation_ref_issuer=conversation_refs.issue,
        )
        return engine

    def _build_routed_capability_exec_call(
        self,
        engine: AkaneMemoryEngine,
        *,
        client_context: ClientProtocolContext,
        profile_user_id: str,
        session_id: str,
        code: str,
        call_id: str,
    ) -> dict:
        selection = engine._resolve_capability_selection(
            client_context=client_context,
            profile_user_id=profile_user_id,
            session_id=session_id,
        )
        native_args = {
            "capability_id": "capability_exec",
            "arguments": {"code": code},
        }
        raw_call = {
            "type": "capability_invoke",
            **native_args,
            TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: call_id,
            TOOL_MODEL_NAME_FIELD: "capability_invoke",
            TOOL_MODEL_ARGUMENTS_FIELD: native_args,
        }
        routed_call, routed_selection = route_invocation(raw_call, selection)
        self.assertEqual(routed_call.get("type"), "capability_exec")
        routed_call[TOOL_CAPABILITY_SELECTION_FIELD] = routed_selection
        return routed_call

    def test_capability_exec_dispatch_publishes_only_filtered_return_and_ledger_to_provider_wire(self) -> None:
        js_program = (
            "let args = { keywords: ['needle'], page_size: 1 };\n"
            "const digest = [];\n"
            "const fullNotes = [];\n"
            "let pages = 0;\n"
            "do {\n"
            "  const page = await tools.call('browse_memory', args);\n"
            "  if (page.kind !== 'ok') throw new Error(JSON.stringify(page));\n"
            "  pages++;\n"
            "  for (const card of page.data.cards) {\n"
            "    const opened = await tools.call('open_memory', { memory_id: card.memory_id, view: 'sources' });\n"
            "    if (opened.kind !== 'ok') throw new Error(JSON.stringify(opened));\n"
            "    const srcRef = opened.data.sources[0].source_id;\n"
            "    const expanded = await tools.call('read_memory_timeline', {\n"
            "      anchor_source_id: srcRef, before_turns: 1, after_turns: 1\n"
            "    });\n"
            "    if (expanded.kind !== 'ok') throw new Error(JSON.stringify(expanded));\n"
            "    digest.push({ memory_id: card.memory_id, source_id: srcRef, title: card.title });\n"
            "    fullNotes.push({ memory_id: card.memory_id, excerpt: expanded.data.text });\n"
            "  }\n"
            "  args = page.data.next_cursor ? { cursor: page.data.next_cursor } : null;\n"
            "} while (args && pages < 5);\n"
            "await workspace.set('filtered_memories', { marker: 'WS_' + 'PRIVATE_' + 'MARKER_' + digest.length, notes: fullNotes });\n"
            "console.log('filtered ' + digest.length + ' cards');\n"
            "return { pages, count: digest.length, items: digest };"
        )

        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch("config.DATA_DIR", temp_dir),
            patch("config.MEMORY_BACKEND", "memcore"),
            patch("config.MEMCORE_RETRIEVAL_MODE", "navigation"),
            patch("config.ENABLE_NATIVE_TOOL_DECISION", True),
            patch("config.MEMCORE_COMPACTION_REQUEST_MODE", "independent"),
            patch("config.EPISODIC_COMPACT_TRIGGER_COUNT", 99),
            patch.object(AkaneMemoryEngine, "_build_embedding_provider", return_value=None),
        ):
            engine = self._build_engine(temp_dir)
            try:
                scope = {
                    "profile_user_id": "alice",
                    "session_id": "orch-wire-1",
                    "character_pack_id": "cecilia",
                }
                _seed_compacted_needle_memories(engine, scope=scope)
                baseline = engine.memcore_manager.build_context_projection(
                    provider_profile=NATIVE_OPENAI,
                    **scope,
                )
                self.assertTrue(baseline["ok"], baseline)
                baseline_dump = json.dumps(baseline["payloads"], ensure_ascii=False)
                self.assertNotIn(RAW_FILLER_TOKEN, baseline_dump)
                self.assertNotIn(SECRET_RAW_CONTENT_TOKEN, baseline_dump)

                current_user_source_id = "user-orch-wire-1"
                opened = engine.memcore_manager.begin_input_turn(
                    {
                        "source_id": current_user_source_id,
                        "content": "帮我把 needle 相关记忆筛选整理出来",
                        "timestamp": 1700001000,
                    },
                    **scope,
                )
                self.assertTrue(opened["ok"], opened)
                turn_id = str(opened["turn_id"])

                client_context = _desktop_client()
                execution_target = ModelExecutionTarget(
                    role="chat",
                    bundle=ModelBundle(client=_FakeClient("openai"), model="gpt-test"),
                    model="gpt-test",
                    reason="test",
                )
                routed_call = self._build_routed_capability_exec_call(
                    engine,
                    client_context=client_context,
                    profile_user_id=scope["profile_user_id"],
                    session_id=scope["session_id"],
                    code=js_program,
                    call_id="call_orch_wire_1",
                )

                tool_history_turns: list[dict] = []
                excluded_source_ids: list[str] = []
                tool_results = []
                tool_followups: list[str] = []
                results, _events = engine._execute_and_record_tool_batch(
                    tool_calls=[routed_call],
                    final_output={"speech": "", "tool_call": None},
                    tool_results=tool_results,
                    tool_events=[],
                    tool_followups=tool_followups,
                    tool_turns=[],
                    recent_raw_for_turn=[],
                    profile_user_id=scope["profile_user_id"],
                    session_id=scope["session_id"],
                    character_pack_id=scope["character_pack_id"],
                    now_ts=1700001001,
                    current_user_source_id=current_user_source_id,
                    client_context=client_context,
                    memory_exclude_source_ids=[],
                    request_context={},
                    tool_history_turns=tool_history_turns,
                    prompt_exclude_source_ids=excluded_source_ids,
                    recorded_tool_call_ids=set(),
                    memcore_turn_id=turn_id,
                    execution_target=execution_target,
                )
                self.assertEqual(len(results), 1)
                self.assertEqual(results[0].tool_type, "capability_exec")
                self.assertEqual(tool_followups, [])
                # MemCore only recorded the single outer capability_exec pair (use + result).
                self.assertEqual(len(excluded_source_ids), 2)
                self.assertEqual([item["role"] for item in tool_history_turns], ["assistant", "tool"])

                req_projection_state = {"current_user_source_id": current_user_source_id}
                context_req = ContextRequest(
                    session_id=scope["session_id"],
                    profile_user_id=scope["profile_user_id"],
                    character_pack_id=scope["character_pack_id"],
                    user_message="帮我把 needle 相关记忆筛选整理出来",
                    recent_raw=[],
                    confirmed_snippets=[],
                    now_ts=1700001002,
                    client_context=client_context,
                    allow_tool_call=True,
                    enable_native_tools=True,
                    execution_target=execution_target,
                    prompt_exclude_source_ids=excluded_source_ids,
                    current_user_source_id=current_user_source_id,
                    request_projection_state=req_projection_state,
                    post_user_turns=tool_history_turns,
                )
                generation_req = engine._prepare_generation_request(inputs=context_req)
                self.assertIsNone(generation_req.failure_output, generation_req.failure_output)
                generation_context = generation_req.generation_context
                self.assertEqual(
                    [turn["role"] for turn in generation_context["post_user_turns"]],
                    ["assistant", "tool"],
                )
                req_kwargs = engine._build_generation_request_kwargs(
                    generation_context=generation_context,
                    request_projection_state=req_projection_state,
                    user_images=None,
                    chat_model_override="",
                    execution_target=execution_target,
                    prompt_cache_key=generation_context["prompt_cache_scope_hash"],
                    retry_note="",
                    request_observer=generation_req.request_observer,
                    allow_tool_call=True,
                )
                wire_payload = engine.llm._build_completion_kwargs(
                    bundle=execution_target.bundle,
                    system_prompt=req_kwargs["system_prompt"],
                    user_prompt=req_kwargs["user_prompt"],
                    temperature=req_kwargs["temperature"],
                    prompt_cache_key=req_kwargs["prompt_cache_key"],
                    user_images=req_kwargs["user_images"],
                    system_extra_blocks=req_kwargs["system_extra_blocks"],
                    history_turns=req_kwargs["history_turns"],
                    ephemeral_turns=req_kwargs["ephemeral_turns"],
                    post_user_turns=req_kwargs["post_user_turns"],
                    native_tools=req_kwargs["native_tools"],
                    native_tool_choice=req_kwargs["native_tool_choice"],
                )

                wire_messages = wire_payload["messages"]
                wire_dump = json.dumps(wire_messages, ensure_ascii=False)
                self.assertNotIn(RAW_FILLER_TOKEN, wire_dump)
                self.assertNotIn(SECRET_RAW_CONTENT_TOKEN, wire_dump)
                self.assertNotIn("seed-user-", wire_dump)
                self.assertNotIn(WORKSPACE_ONLY_TOKEN, wire_dump)

                # Metadata-only workspace index is present in ephemeral_turns -> wire.
                self.assertIn("filtered_memories", wire_dump)

                # Exactly one assistant tool_call and one tool result for capability_invoke -> capability_exec.
                tool_msgs = [msg for msg in wire_messages if msg.get("role") == "tool"]
                self.assertEqual(len(tool_msgs), 1)
                self.assertEqual(tool_msgs[0]["tool_call_id"], "call_orch_wire_1")

                tool_body = results[0].capability_result.value
                self.assertTrue(tool_body["ok"], tool_body)
                feedback = tool_msgs[0]["content"]
                self.assertIn("脚本 completed", feedback)
                self.assertIn('"pages":3', feedback)
                self.assertIn('"count":3', feedback)
                self.assertIn("log | filtered 3 cards", feedback)
                self.assertNotIn('"workspace":', feedback)
                self.assertNotIn('"diagnostics":', feedback)
                self.assertEqual(tool_body["value"]["pages"], 3)
                self.assertEqual(tool_body["value"]["count"], 3)
                self.assertEqual(len(tool_body["value"]["items"]), 3)
                for item in tool_body["value"]["items"]:
                    self.assertRegex(item["memory_id"], r"^memory\d+$")
                    self.assertRegex(item["source_id"], r"^source\d+$")

                self.assertEqual(tool_body["console"][0]["message"], "filtered 3 cards")
                self.assertEqual(len(tool_body["subcalls"]), 9)
                self.assertEqual(
                    [entry["tool_name"] for entry in tool_body["subcalls"]],
                    [
                        "browse_memory", "open_memory", "read_memory_timeline",
                        "browse_memory", "open_memory", "read_memory_timeline",
                        "browse_memory", "open_memory", "read_memory_timeline",
                    ],
                )
                self.assertTrue(all(entry["status"] == "succeeded" for entry in tool_body["subcalls"]))
                self.assertTrue(all(str(entry["task_ref"]).startswith("task") for entry in tool_body["subcalls"]))
                self.assertEqual(len(tool_body["reloadable_tasks"]), 9)
                self.assertEqual(tool_body["workspace"]["status"], "committed")
                for entry in tool_body["subcalls"]:
                    self.assertIn(f"{entry['tool_name']} · call · succeeded", feedback)
                    self.assertIn(f'read_task_output({{"task_ref":"{entry["task_ref"]}"}})', feedback)

                # Complete the turn and verify the original filtered exchange is still the projection.
                completed = engine.memcore_manager.complete_input_turn(
                    turn_id=turn_id,
                    assistant_record={
                        "source_id": "assistant-orch-wire-1",
                        "content": "已为你筛选整理好 3 条 needle 记忆。",
                        "timestamp": 1700001005,
                    },
                    memory_metadata={},
                    provider_output_raw="已为你筛选整理好 3 条 needle 记忆。",
                    profile_user_id=scope["profile_user_id"],
                    session_id=scope["session_id"],
                    character_pack_id=scope["character_pack_id"],
                    provider_profile=NATIVE_OPENAI,
                    provider_projection={"role": "assistant", "content": "已为你筛选整理好 3 条 needle 记忆。"},
                )
                self.assertTrue(completed["ok"], completed)

                closed_projection = engine.memcore_manager.build_context_projection(
                    provider_profile=NATIVE_OPENAI,
                    **scope,
                )
                self.assertTrue(closed_projection["ok"], closed_projection)
                self.assertEqual([p for p in closed_projection["payloads"] if p.get("role") == "tool"], tool_msgs)
                closed_dump = json.dumps(closed_projection["payloads"], ensure_ascii=False)
                self.assertNotIn(RAW_FILLER_TOKEN, closed_dump)
                self.assertNotIn(SECRET_RAW_CONTENT_TOKEN, closed_dump)
                self.assertNotIn("seed-user-", closed_dump)
                self.assertNotIn(WORKSPACE_ONLY_TOKEN, closed_dump)

                # Next turn prompt/wire projection also sees only the outer capability_exec history
                # plus the metadata-only workspace index.
                next_turn_source = "user-orch-wire-2"
                next_open = engine.memcore_manager.begin_input_turn(
                    {
                        "source_id": next_turn_source,
                        "content": "继续说下一条",
                        "timestamp": 1700001010,
                    },
                    **scope,
                )
                self.assertTrue(next_open["ok"], next_open)
                next_req_state = {"current_user_source_id": next_turn_source}
                next_gen_req = engine._prepare_generation_request(
                    inputs=ContextRequest(
                        session_id=scope["session_id"],
                        profile_user_id=scope["profile_user_id"],
                        character_pack_id=scope["character_pack_id"],
                        user_message="继续说下一条",
                        recent_raw=[],
                        confirmed_snippets=[],
                        now_ts=1700001011,
                        client_context=client_context,
                        allow_tool_call=True,
                        enable_native_tools=True,
                        execution_target=execution_target,
                        current_user_source_id=next_turn_source,
                        request_projection_state=next_req_state,
                    )
                )
                self.assertIsNone(next_gen_req.failure_output, next_gen_req.failure_output)
                next_ctx = next_gen_req.generation_context
                next_req_kwargs = engine._build_generation_request_kwargs(
                    generation_context=next_ctx,
                    request_projection_state=next_req_state,
                    user_images=None,
                    chat_model_override="",
                    execution_target=execution_target,
                    prompt_cache_key=next_ctx["prompt_cache_scope_hash"],
                    retry_note="",
                    request_observer=next_gen_req.request_observer,
                    allow_tool_call=True,
                )
                next_wire = engine.llm._build_completion_kwargs(
                    bundle=execution_target.bundle,
                    system_prompt=next_req_kwargs["system_prompt"],
                    user_prompt=next_req_kwargs["user_prompt"],
                    temperature=next_req_kwargs["temperature"],
                    prompt_cache_key=next_req_kwargs["prompt_cache_key"],
                    user_images=next_req_kwargs["user_images"],
                    system_extra_blocks=next_req_kwargs["system_extra_blocks"],
                    history_turns=next_req_kwargs["history_turns"],
                    ephemeral_turns=next_req_kwargs["ephemeral_turns"],
                    post_user_turns=next_req_kwargs["post_user_turns"],
                    native_tools=next_req_kwargs["native_tools"],
                    native_tool_choice=next_req_kwargs["native_tool_choice"],
                )
                next_wire_dump = json.dumps(next_wire["messages"], ensure_ascii=False)
                self.assertNotIn(RAW_FILLER_TOKEN, next_wire_dump)
                self.assertNotIn(SECRET_RAW_CONTENT_TOKEN, next_wire_dump)
                self.assertNotIn("seed-user-", next_wire_dump)
                self.assertNotIn(WORKSPACE_ONLY_TOKEN, next_wire_dump)
                self.assertIn("filtered_memories", next_wire_dump)
                self.assertEqual([p for p in next_wire["messages"] if p.get("role") == "tool"], tool_msgs)

                # And any individual child raw output remains recoverable on demand
                # via the outer reloadable task_ref without polluting the default wire.
                first_task_ref = tool_body["reloadable_tasks"][-1]["task_ref"]
                read_back_results, _ = engine._execute_and_record_tool_batch(
                    tool_calls=[
                        {
                            "type": "read_task_output",
                            "task_ref": first_task_ref,
                            "output_view": "since",
                            TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                            TOOL_INVOCATION_ID_FIELD: "call_orch_read_task_1",
                            TOOL_MODEL_NAME_FIELD: "read_task_output",
                            TOOL_MODEL_ARGUMENTS_FIELD: {
                                "task_ref": first_task_ref,
                                "output_view": "since",
                            },
                        }
                    ],
                    final_output={"speech": "", "tool_call": None},
                    tool_results=[],
                    tool_events=[],
                    tool_followups=[],
                    tool_turns=[],
                    recent_raw_for_turn=[],
                    profile_user_id=scope["profile_user_id"],
                    session_id=scope["session_id"],
                    character_pack_id=scope["character_pack_id"],
                    now_ts=1700001012,
                    current_user_source_id=next_turn_source,
                    client_context=client_context,
                    memory_exclude_source_ids=[],
                    request_context={},
                    tool_history_turns=[],
                    prompt_exclude_source_ids=[],
                    recorded_tool_call_ids=set(),
                    memcore_turn_id=str(next_open["turn_id"]),
                    execution_target=execution_target,
                )
                self.assertEqual(len(read_back_results), 1)
                self.assertIn(RAW_FILLER_TOKEN, read_back_results[0].followup_context)
            finally:
                engine.close()


if __name__ == "__main__":
    unittest.main()
