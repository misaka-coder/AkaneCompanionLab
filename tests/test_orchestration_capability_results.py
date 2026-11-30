from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import jsonschema
from capcore import CapabilityResult, CapabilityToolSpec

import config
from companion_v01.execution.contracts import (
    EXEC_STATUS_CANCELLED,
    EXEC_STATUS_COMPLETED,
    EXEC_STATUS_FAILED,
    EXEC_STATUS_RUNNING,
    EXEC_STATUS_TIMED_OUT,
    EXEC_STATUS_UNAVAILABLE,
)
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.tools.contracts import (
    BaseToolHandler,
    ParentTaskScope,
    ToolExecutionContext,
    ToolExecutionResult,
)
from companion_v01.tools.definitions.execution import (
    EXEC_CANCEL_TOOL_SPEC,
    EXEC_INPUT_TOOL_SPEC,
    EXEC_RUN_TOOL_SPEC,
    EXEC_STATUS_TOOL_SPEC,
)
from companion_v01.tools.definitions.memory import (
    BROWSE_MEMORY_TOOL_SPEC,
    LIST_MEMORY_CONVERSATIONS_TOOL_SPEC,
    OPEN_MEMORY_TOOL_SPEC,
    READ_MEMORY_TIMELINE_TOOL_SPEC,
    RETRIEVE_MEMORY_TOOL_SPEC,
)
from companion_v01.tools.execution.dispatch import execute_tool_call, execute_tool_invocation
from companion_v01.tools.handlers.execution_runtime.control import (
    ExecCancelToolHandler,
    ExecInputToolHandler,
    ExecStatusToolHandler,
)
from companion_v01.tools.handlers.execution_runtime.receipts import ExecutionReceiptMixin
from companion_v01.tools.handlers.memory import (
    BrowseMemoryToolHandler,
    ListMemoryConversationsToolHandler,
    OpenMemoryToolHandler,
    ReadMemoryTimelineToolHandler,
)
from companion_v01.tools.handlers.memory_results import execute_retrieve_memory_tool
from companion_v01.tools.protocol.invocation import ToolInvocation
from companion_v01.tools.protocol.references import task_reference


def _context(*, result_consumer: str = "model", model_result_required: bool = False) -> ToolExecutionContext:
    return ToolExecutionContext(
        profile_user_id="alice",
        session_id="session-1",
        now_ts=1700000000,
        visual_payload={},
        character_pack_id="cecilia",
        current_user_source_id="src-cur",
        client_mode="desktop_pet",
        result_consumer=result_consumer,
        model_result_required=model_result_required,
    )


class _DummyExecutionHandler(ExecutionReceiptMixin):
    def __init__(self, tool_type: str, reference_store: HostJobStore | None) -> None:
        self.tool_type = tool_type
        self.reference_store = reference_store


class DispatchResultConsumerTests(unittest.TestCase):
    def test_execute_tool_invocation_passes_result_consumer_and_model_result_required(self) -> None:
        seen_contexts: list[ToolExecutionContext] = []

        class DemoHandler(BaseToolHandler):
            tool_type = "demo_echo"

            def tool_spec(self) -> CapabilityToolSpec:
                return CapabilityToolSpec(
                    capability_id=self.tool_type,
                    display_name="Demo Echo",
                    description="Echo",
                    input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
                    risk="low",
                    confirm="never",
                    effects=(),
                    visible_in=("desktop",),
                )

            def normalize_call(self, value):
                return {"type": self.tool_type, "text": str(value.get("text") or "")}

            def execute(self, *, call, context: ToolExecutionContext) -> ToolExecutionResult:
                seen_contexts.append(context)
                return ToolExecutionResult(
                    tool_type=self.tool_type,
                    capability_result=CapabilityResult(is_error=False, status="ok", value={"text": call["text"]}),
                    followup_context=call["text"],
                )

        handler = DemoHandler()
        engine = SimpleNamespace(_resolve_tool_handlers=lambda **_kw: {"demo_echo": handler})

        execute_tool_invocation(
            engine,
            invocation=ToolInvocation(name="demo_echo", arguments={"text": "default"}),
            profile_user_id="alice",
            session_id="session-1",
            visual_payload={},
            now_ts=100,
        )
        execute_tool_invocation(
            engine,
            invocation=ToolInvocation(name="demo_echo", arguments={"text": "prog"}),
            profile_user_id="alice",
            session_id="session-1",
            visual_payload={},
            now_ts=101,
            result_consumer="program",
            model_result_required=True,
        )
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[
            SimpleNamespace(id="call-native-prog", function=SimpleNamespace(
                name="demo_echo", arguments=json.dumps({"text": "call_prog"}))),
        ]))])
        native_wire_call, = LLMRuntime()._extract_native_tool_calls(response)
        execute_tool_call(
            engine,
            profile_user_id="alice",
            session_id="session-1",
            tool_call=native_wire_call,
            visual_payload={},
            now_ts=102,
            result_consumer="program",
        )
        execute_tool_invocation(
            engine,
            invocation=ToolInvocation(name="demo_echo", arguments={"text": "blank"}),
            profile_user_id="alice",
            session_id="session-1",
            visual_payload={},
            now_ts=103,
            result_consumer="  ",
        )

        self.assertEqual(len(seen_contexts), 4)
        self.assertEqual(seen_contexts[0].result_consumer, "model")
        self.assertFalse(seen_contexts[0].model_result_required)
        self.assertEqual(seen_contexts[1].result_consumer, "program")
        self.assertTrue(seen_contexts[1].model_result_required)
        self.assertEqual(seen_contexts[2].result_consumer, "program")
        self.assertFalse(seen_contexts[2].model_result_required)
        self.assertEqual(seen_contexts[3].result_consumer, "model")

    def test_execute_tool_invocation_and_call_pass_parent_task_scope(self) -> None:
        seen_contexts: list[ToolExecutionContext] = []

        class DemoHandler(BaseToolHandler):
            tool_type = "demo_scope"

            def tool_spec(self) -> CapabilityToolSpec:
                return CapabilityToolSpec(
                    capability_id=self.tool_type,
                    display_name="Demo Scope",
                    description="Scope",
                    input_schema={"type": "object", "properties": {}},
                    risk="low",
                    confirm="never",
                    effects=(),
                    visible_in=("desktop",),
                )

            def normalize_call(self, value):
                return {"type": self.tool_type}

            def execute(self, *, call, context: ToolExecutionContext) -> ToolExecutionResult:
                seen_contexts.append(context)
                return ToolExecutionResult(tool_type=self.tool_type, followup_context="ok")

        handler = DemoHandler()
        engine = SimpleNamespace(_resolve_tool_handlers=lambda **_kw: {"demo_scope": handler})
        explicit_scope = ParentTaskScope(task_id="parent-job-1", pending_work=object())
        req_scope = ParentTaskScope(task_id="parent-job-2", pending_work=object())

        execute_tool_invocation(
            engine,
            invocation=ToolInvocation(name="demo_scope", arguments={}),
            profile_user_id="alice",
            session_id="session-1",
            visual_payload={},
            now_ts=200,
            parent_task_scope=explicit_scope,
        )
        execute_tool_invocation(
            engine,
            invocation=ToolInvocation(name="demo_scope", arguments={}),
            profile_user_id="alice",
            session_id="session-1",
            visual_payload={},
            now_ts=201,
            request_context={"_parent_task_scope": req_scope},
        )
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[
            SimpleNamespace(id="call-scope", function=SimpleNamespace(name="demo_scope", arguments="{}")),
        ]))])
        native_wire_call, = LLMRuntime()._extract_native_tool_calls(response)
        execute_tool_call(
            engine,
            profile_user_id="alice",
            session_id="session-1",
            tool_call=native_wire_call,
            visual_payload={},
            now_ts=202,
            parent_task_scope=explicit_scope,
        )
        self.assertIs(seen_contexts[0].parent_task_scope, explicit_scope)
        self.assertIs(seen_contexts[1].parent_task_scope, req_scope)
        self.assertIs(seen_contexts[2].parent_task_scope, explicit_scope)


class MemoryCapabilityResultTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.store = HostJobStore(Path(self._tmpdir.name) / "jobs.db")

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_browse_open_timeline_conversations_populate_short_referenced_capability_result_for_program_only(self) -> None:
        timeline_service = SimpleNamespace(
            package_native_dispatch=True,
            browse_memory=Mock(
                return_value={
                    "ok": True,
                    "backend": "memcore",
                    "status": "ok",
                    "conversation": "current",
                    "page_complete": False,
                    "next_cursor": "raw-browse-cursor",
                    "cards": [
                        {
                            "memory_id": "ep_secret_raw_1",
                            "match_ref": "raw-match-ref-1",
                            "title": "Coffee chat",
                        }
                    ],
                    "matched_card_count": 2,
                    "returned_card_count": 1,
                    "remaining_card_count": 1,
                    "receipt": {"operation": "browse_memory"},
                    "raw_result_hash": "sha256:secret",
                }
            ),
            render_browse_memory_context=Mock(return_value="rendered browse"),
            open_memory=Mock(
                return_value={
                    "ok": True,
                    "backend": "memcore",
                    "status": "ok",
                    "view": "sources",
                    "conversation": "current",
                    "memory_id": "ep_secret_raw_1",
                    "page_complete": False,
                    "next_cursor": "raw-open-cursor",
                    "sources": [{"source_id": "turn:raw-src-1", "text": "hello"}],
                    "receipt": {"operation": "open_memory"},
                }
            ),
            render_open_memory_context=Mock(return_value="rendered open"),
            read=Mock(
                return_value={
                    "ok": True,
                    "backend": "memcore",
                    "status": "partial",
                    "conversation": "current",
                    "anchor_source_id": "turn:raw-src-1",
                    "coverage": {"complete": False, "next_cursor": "raw-tl-cursor"},
                    "_host_evidence": {
                        "keyword": False,
                        "timezone": "UTC",
                        "batch": False,
                        "blocks": [
                            {
                                "title": "",
                                "empty_text": "",
                                "rows": [
                                    {
                                        "source_id": "turn:raw-src-1",
                                        "content": "hi",
                                        "created_at": 1700000000,
                                        "sender": "alice",
                                    }
                                ],
                            }
                        ],
                    },
                    "receipt": {"operation": "read_memory_timeline"},
                }
            ),
            render_tool_context=Mock(return_value="rendered timeline"),
        )
        policy = SimpleNamespace(
            _private_scope=lambda _context: None,
            prepare=lambda *, context, call, tool: (
                SimpleNamespace(profile_user_id="alice", session_id="session-1", character_pack_id="cecilia", external=False),
                {key: value for key, value in call.items() if key != "type"},
                None,
            ),
            project=lambda *, context, target, tool, result: dict(result),
            list_conversations=lambda *, context, cursor="", limit=20: {
                "ok": True,
                "status": "ok",
                "conversations": [{"conversation": "current", "label": "Current"}],
                "next_cursor": "raw-conv-cursor",
                "receipt": {"operation": "list_memory_conversations"},
            },
        )

        browse = BrowseMemoryToolHandler(timeline_service=timeline_service, read_policy_provider=lambda: policy)
        browse.reference_store = self.store
        open_h = OpenMemoryToolHandler(timeline_service=timeline_service, read_policy_provider=lambda: policy)
        open_h.reference_store = self.store
        timeline_h = ReadMemoryTimelineToolHandler(timeline_service=timeline_service, read_policy_provider=lambda: policy)
        timeline_h.reference_store = self.store
        conv_h = ListMemoryConversationsToolHandler(read_policy_provider=lambda: policy)
        conv_h.reference_store = self.store

        # Model consumer keeps capability_result=None
        model_browse = browse.execute(call={"type": "browse_memory"}, context=_context(result_consumer="model"))
        self.assertIsNone(model_browse.capability_result)
        self.assertEqual(model_browse.followup_context, "rendered browse")

        # Program consumer gets short-referenced structured CapabilityResult
        prog_ctx = _context(result_consumer="program")
        prog_browse = browse.execute(call={"type": "browse_memory"}, context=prog_ctx)
        self.assertIsInstance(prog_browse.capability_result, CapabilityResult)
        self.assertFalse(prog_browse.capability_result.is_error)
        self.assertTrue(prog_browse.capability_result.has_value)
        browse_val = prog_browse.capability_result.value
        self.assertEqual(browse_val["cards"][0]["memory_id"], "memory1")
        self.assertEqual(browse_val["cards"][0]["match_ref"], "match1")
        self.assertEqual(browse_val["next_cursor"], "page1")
        self.assertNotIn("receipt", browse_val)
        self.assertNotIn("raw_result_hash", browse_val)
        self.assertNotIn("ep_secret_raw_1", json.dumps(browse_val))

        prog_open = open_h.execute(
            call={"type": "open_memory", "memory_id": "memory1", "view": "sources"},
            context=prog_ctx,
        )
        self.assertIsInstance(prog_open.capability_result, CapabilityResult)
        self.assertFalse(prog_open.capability_result.is_error)
        open_val = prog_open.capability_result.value
        self.assertEqual(open_val["memory_id"], "memory1")
        self.assertEqual(open_val["sources"][0]["source_id"], "source1")
        self.assertRegex(open_val["next_cursor"], r"^page[1-9][0-9]*$")
        self.assertNotIn("turn:raw-src-1", json.dumps(open_val))

        prog_tl = timeline_h.execute(
            call={"type": "read_memory_timeline", "anchor_source_id": "source1"},
            context=prog_ctx,
        )
        self.assertIsInstance(prog_tl.capability_result, CapabilityResult)
        self.assertFalse(prog_tl.capability_result.is_error)
        tl_val = prog_tl.capability_result.value
        self.assertEqual(tl_val["anchor_source_id"], "source1")
        self.assertRegex(tl_val["coverage"]["next_cursor"], r"^page[1-9][0-9]*$")
        self.assertNotIn("_host_evidence", tl_val)
        self.assertNotIn("turn:raw-src-1", json.dumps(tl_val))

        prog_conv = conv_h.execute(call={"type": "list_memory_conversations"}, context=prog_ctx)
        self.assertIsInstance(prog_conv.capability_result, CapabilityResult)
        self.assertFalse(prog_conv.capability_result.is_error)
        self.assertRegex(prog_conv.capability_result.value["next_cursor"], r"^page[1-9][0-9]*$")

    def test_memory_rejection_and_budget_error_populate_error_capability_result_for_program(self) -> None:
        oversized_text = "x" * 70000
        timeline_service = SimpleNamespace(
            package_native_dispatch=True,
            open_memory=Mock(
                return_value={
                    "ok": True,
                    "backend": "memcore",
                    "status": "ok",
                    "view": "sources",
                    "conversation": "current",
                    "memory_id": "ep_big_1",
                    "sources": [{"source_id": "turn:big-src"}],
                }
            ),
            render_open_memory_context=Mock(side_effect=[oversized_text, "budget exceeded"]),
        )
        open_h = OpenMemoryToolHandler(timeline_service=timeline_service, read_policy_provider=None)
        open_h.reference_store = self.store

        # Rejection on cross_conversation without policy
        rej = open_h.execute(
            call={"type": "open_memory", "memory_id": "ep_big_1", "conversation": "master"},
            context=_context(result_consumer="program"),
        )
        self.assertIsNotNone(rej.capability_result)
        self.assertTrue(rej.capability_result.is_error)
        self.assertEqual(rej.capability_result.status, "forbidden")

        # Model rejection keeps capability_result=None
        model_rej = open_h.execute(
            call={"type": "open_memory", "memory_id": "ep_big_1", "conversation": "master"},
            context=_context(result_consumer="model"),
        )
        self.assertIsNone(model_rej.capability_result)

        # Budget failure on sources view
        budget_fail = open_h.execute(
            call={"type": "open_memory", "memory_id": "ep_big_1", "view": "sources"},
            context=_context(result_consumer="program"),
        )
        self.assertIsNotNone(budget_fail.capability_result)
        self.assertTrue(budget_fail.capability_result.is_error)
        self.assertEqual(budget_fail.capability_result.status, "unavailable")
        self.assertEqual(budget_fail.capability_result.reason, "source_page_exceeds_host_byte_budget")
        self.assertEqual(budget_fail.capability_result.content["suggested_next_actions"][0]["memory_id"], "memory1")

    def test_retrieve_memory_populates_short_referenced_capability_result_without_leaking_raw_ids(self) -> None:
        raw_mem_id = "ep_raw_secret_99"
        raw_src_id = "turn:raw_src_88"
        id_trailer = 'memory_id: ' + json.dumps(raw_mem_id, ensure_ascii=False)
        engine = SimpleNamespace(
            job_store=self.store,
            store=SimpleNamespace(get_message_by_source_id=lambda _sid: None),
            memory_read_policy=None,
            memcore_manager=SimpleNamespace(
                enabled=True,
                available=True,
                retrieve_memory=Mock(
                    return_value={
                        "ok": True,
                        "status": "found",
                        "retrieval_status": "found",
                        "conversation": "current",
                        "source_label": "当前对话",
                        "snippets": [f"【摘要回忆】\n我们约好周末去看展\n{id_trailer}", "周六上午十点门口见"],
                        "navigation": [
                            {"match_index": 1, "layer": "summary", "memory_id": raw_mem_id},
                            {"match_index": 2, "layer": "raw", "source_id": raw_src_id, "turn_id": "secret_turn_77", "timestamp": 1700000000},
                        ],
                        "matches": [
                            {"source_id": raw_mem_id, "layer": "summary"},
                            {"source_id": raw_src_id, "layer": "raw", "turn_id": "secret_turn_77"},
                        ],
                        "candidate_counts": {"raw_effective": 1, "summary_effective": 1},
                        "truncated": False,
                        "omitted_match_count": 0,
                        "receipt": {"operation": "retrieve_memory"},
                        "raw_result_hash": "sha256:raw",
                    }
                ),
            ),
        )

        model_res = execute_retrieve_memory_tool(
            engine,
            call={"type": "retrieve_memory", "query": "周末看展"},
            context=_context(result_consumer="model"),
        )
        self.assertIsNone(model_res.capability_result)

        prog_res = execute_retrieve_memory_tool(
            engine,
            call={"type": "retrieve_memory", "query": "周末看展"},
            context=_context(result_consumer="program"),
        )
        cap = prog_res.capability_result
        self.assertIsInstance(cap, CapabilityResult)
        self.assertFalse(cap.is_error)
        self.assertTrue(cap.has_value)
        val = cap.value
        self.assertEqual(val["status"], "found")
        self.assertEqual(val["returned_match_count"], 2)
        self.assertEqual(val["hits"][0]["memory_id"], "memory1")
        self.assertEqual(val["hits"][0]["snippet"], "【摘要回忆】\n我们约好周末去看展")
        self.assertEqual(val["hits"][1]["source_id"], "source1")
        serialized = json.dumps(val, ensure_ascii=False)
        self.assertNotIn(raw_mem_id, serialized)
        self.assertNotIn(raw_src_id, serialized)
        self.assertNotIn("secret_turn_77", serialized)
        self.assertNotIn("raw_result_hash", serialized)

        # Unavailable memcore error for program
        engine_unavail = SimpleNamespace(
            job_store=self.store,
            store=SimpleNamespace(get_message_by_source_id=lambda _sid: None),
            memory_read_policy=None,
            memcore_manager=SimpleNamespace(enabled=False, available=False),
        )
        err_res = execute_retrieve_memory_tool(
            engine_unavail,
            call={"type": "retrieve_memory", "query": "周末看展"},
            context=_context(result_consumer="program"),
        )
        self.assertIsNotNone(err_res.capability_result)
        self.assertTrue(err_res.capability_result.is_error)
        self.assertEqual(err_res.capability_result.status, "unavailable")
        self.assertEqual(err_res.capability_result.reason, "memcore_manager_not_enabled")


class ExecutionReceiptCapabilityResultTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.store = HostJobStore(Path(self._tmpdir.name) / "jobs.db")

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_mapped_result_populates_short_referenced_capability_result_for_program_and_leaves_model_unchanged(self) -> None:
        run_handler = _DummyExecutionHandler("run_command", self.store)
        mapped_completed = SimpleNamespace(
            event_status=EXEC_STATUS_COMPLETED,
            reason="exit_0",
            model_feedback="done",
            event={"type": "capability_execution_result", "status": EXEC_STATUS_COMPLETED},
            data={
                "status": EXEC_STATUS_COMPLETED,
                "run_id": "execrun_secret_1",
                "exit_code": 0,
                "stdout": "hello\n",
                "stderr": "",
                "effective_cwd": "C:/fixtures/sample-project",
                "workspace_id": "",
                "generated_resources": [{"handle": "gen_1", "name": "out.txt"}],
                "artifact_status": "registered",
            },
        )
        model_res = run_handler._mapped_result(mapped_completed, context=_context(result_consumer="model"))
        self.assertIsNone(model_res.capability_result)

        prog_res = run_handler._mapped_result(mapped_completed, context=_context(result_consumer="program"))
        cap = prog_res.capability_result
        self.assertIsInstance(cap, CapabilityResult)
        self.assertFalse(cap.is_error)
        self.assertTrue(cap.has_value)
        self.assertEqual(cap.value["task_ref"], "cmd1")
        self.assertNotIn("run_id", cap.value)
        self.assertEqual(cap.value["exit_code"], 0)
        self.assertEqual(cap.value["stdout"], "hello\n")
        self.assertEqual(cap.value["generated_resources"], [{"handle": "gen_1", "name": "out.txt"}])

        # Running with pagination cursor -> short-referenced pageN and is_error=False
        status_handler = _DummyExecutionHandler("read_task_output", self.store)
        mapped_running = SimpleNamespace(
            event_status=EXEC_STATUS_RUNNING,
            reason="",
            model_feedback="running",
            event={"type": "capability_execution_result", "status": EXEC_STATUS_RUNNING},
            data={
                "status": EXEC_STATUS_RUNNING,
                "run_id": "execrun_secret_1",
                "output": "line1\n",
                "output_view": {
                    "output_view": "since",
                    "task_status": EXEC_STATUS_RUNNING,
                    "has_omitted_output": False,
                    "shown_log_lines": [[1, 1]],
                    "total_log_lines": 1,
                    "output_source": "command_log",
                },
                "next_cursor": "raw-exec-cursor-1",
            },
        )
        running_res = status_handler._mapped_result(mapped_running, context=_context(result_consumer="program"))
        self.assertIsInstance(running_res.capability_result, CapabilityResult)
        self.assertFalse(running_res.capability_result.is_error)
        self.assertTrue(running_res.capability_result.has_value)
        self.assertEqual(running_res.capability_result.value["task_ref"], "cmd1")
        self.assertEqual(running_res.capability_result.value["next_cursor"], "page1")
        self.assertNotIn("run_id", running_res.capability_result.value)

    def test_execution_errors_and_cancel_states_match_contract(self) -> None:
        prog_ctx = _context(result_consumer="program")
        run_handler = _DummyExecutionHandler("run_command", self.store)
        for status in (EXEC_STATUS_FAILED, EXEC_STATUS_TIMED_OUT, EXEC_STATUS_UNAVAILABLE):
            mapped = SimpleNamespace(
                event_status=status,
                reason=f"reason_{status}",
                model_feedback=status,
                event={"type": "capability_execution_result", "status": status},
                data={"status": status, "run_id": "execrun_secret_2", "exit_code": 1},
            )
            res = run_handler._mapped_result(mapped, context=prog_ctx)
            self.assertIsNotNone(res.capability_result)
            self.assertTrue(res.capability_result.is_error)
            self.assertFalse(res.capability_result.has_value)
            self.assertEqual(res.capability_result.status, status)
            self.assertEqual(res.capability_result.content["task_ref"], "cmd1")
            self.assertNotIn("run_id", res.capability_result.content)

        cancel_handler = _DummyExecutionHandler("cancel_task", self.store)
        for ok_status in (EXEC_STATUS_CANCELLED, "already_ended"):
            mapped = SimpleNamespace(
                event_status=ok_status,
                reason="confirmed" if ok_status == EXEC_STATUS_CANCELLED else "completed",
                model_feedback=ok_status,
                event={"type": "capability_execution_result", "status": ok_status},
                data={"ok": True, "status": ok_status, "run_id": "execrun_secret_2"},
            )
            res = cancel_handler._mapped_result(mapped, context=prog_ctx)
            self.assertIsNotNone(res.capability_result)
            self.assertFalse(res.capability_result.is_error)
            self.assertTrue(res.capability_result.has_value)
            self.assertTrue(res.capability_result.value["ok"])

        mapped_cancel_fail = SimpleNamespace(
            event_status="cancel_failed",
            reason="process_alive",
            model_feedback="failed",
            event={"type": "capability_execution_result", "status": "cancel_failed"},
            data={"ok": False, "status": "cancel_failed", "run_id": "execrun_secret_2"},
        )
        fail_res = cancel_handler._mapped_result(mapped_cancel_fail, context=prog_ctx)
        self.assertIsNotNone(fail_res.capability_result)
        self.assertTrue(fail_res.capability_result.is_error)

        # Rejection helpers populate CapabilityResult only when context has result_consumer="program"
        self.assertIsNone(run_handler._unavailable_result("execution_provider_unconfigured").capability_result)
        self.assertIsNone(
            run_handler._unavailable_result("execution_provider_unconfigured", context=_context(result_consumer="model")).capability_result
        )
        unavail_prog = run_handler._unavailable_result("execution_provider_unconfigured", context=prog_ctx)
        self.assertIsNotNone(unavail_prog.capability_result)
        self.assertTrue(unavail_prog.capability_result.is_error)
        self.assertEqual(unavail_prog.capability_result.status, "unavailable")

        blocked_prog = run_handler._blocked("policy_denied", context=prog_ctx)
        self.assertTrue(blocked_prog.capability_result.is_error)
        self.assertEqual(blocked_prog.capability_result.status, "blocked")


class RealMemcoreAndSchemaValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.tmp = Path(self._tmpdir.name)
        self.store = HostJobStore(self.tmp / "jobs.db")

    def test_real_memcore_flow_and_output_schemas(self) -> None:
        from dataclasses import replace
        from memcore import Actor
        from companion_v01.memcore_integration.retrieval.navigation import MemcoreTimelineToolService
        from companion_v01.memcore_integration.runtime import MemcoreManager

        mgr = MemcoreManager(
            backend="memcore",
            storage_path=self.tmp / "memcore.db",
            visible_scope="user",
            enable_flavor=False,
            shadow_compare=False,
            llm=object(),
            embedding_provider=None,
        )
        self.addCleanup(mgr.close)
        sys = mgr._get_system(profile_user_id="alice", session_id="session-1", character_pack_id="cecilia")
        sys.store.add_message(
            namespace=replace(sys.namespace, actor=Actor("qq:123", "Alice")),
            source_id="raw-secret-src-1",
            role="user",
            timestamp=1700000000,
            content="hello coffee meeting",
        )
        sys.store.add_message(
            namespace=replace(sys.namespace, actor=Actor("qq:123", "Alice")),
            source_id="raw-secret-src-2",
            role="user",
            timestamp=1700000010,
            content="second secret turn",
        )
        sys.store.add_summary(
            namespace=sys.namespace,
            record={
                "summary_id": "ep-secret-1",
                "timestamp": 1700000020,
                "memory_title": "Coffee Plan",
                "diary_summary": "Alice talked about coffee meeting.",
                "source_ids": ["raw-secret-src-1", "raw-secret-src-2"],
            },
        )
        svc = MemcoreTimelineToolService(memcore_manager=mgr)
        browse_h = BrowseMemoryToolHandler(timeline_service=svc)
        browse_h.reference_store = self.store
        open_h = OpenMemoryToolHandler(timeline_service=svc)
        open_h.reference_store = self.store
        tl_h = ReadMemoryTimelineToolHandler(timeline_service=svc)
        tl_h.reference_store = self.store
        prog_ctx = _context(result_consumer="program")

        with patch.object(config, "MEMORY_BACKEND", "memcore"):
            browse_res = browse_h.execute(
                call=browse_h.normalize_call({"type": "browse_memory", "keywords": ["hello"], "page_size": 1}),
                context=prog_ctx,
            )
            self.assertIsNotNone(browse_res.capability_result)
            self.assertEqual(browse_res.capability_result.status, "ok")
            jsonschema.validate(browse_res.capability_result.value, BROWSE_MEMORY_TOOL_SPEC.output_schema)
            card = browse_res.capability_result.value["cards"][0]
            self.assertEqual(card["memory_id"], "memory1")
            self.assertEqual(card["match_ref"], "match1")

            # open_memory(view="sources", page_size=1) exposes structured sources and page1 cursor
            open_p1 = open_h.execute(
                call=open_h.normalize_call({
                    "type": "open_memory",
                    "memory_id": card["memory_id"],
                    "view": "sources",
                    "page_size": 1,
                }),
                context=prog_ctx,
            )
            self.assertEqual(open_p1.capability_result.status, "ok")
            open_p1_val = open_p1.capability_result.value
            jsonschema.validate(open_p1_val, OPEN_MEMORY_TOOL_SPEC.output_schema)
            self.assertFalse(open_p1_val["page_complete"])
            self.assertRegex(open_p1_val["next_cursor"], r"^page[1-9][0-9]*$")
            self.assertEqual(len(open_p1_val["sources"]), 1)
            first_source_ref = open_p1_val["sources"][0]["source_id"]
            self.assertEqual(first_source_ref, "source1")
            self.assertNotIn("raw-secret-src-1", json.dumps(open_p1_val))
            self.assertNotIn("ep-secret-1", json.dumps(open_p1_val))

            # Pagination with cursor
            open_p2 = open_h.execute(
                call=open_h.normalize_call({"type": "open_memory", "cursor": open_p1_val["next_cursor"]}),
                context=prog_ctx,
            )
            open_p2_val = open_p2.capability_result.value
            jsonschema.validate(open_p2_val, OPEN_MEMORY_TOOL_SPEC.output_schema)
            self.assertTrue(open_p2_val["page_complete"])
            self.assertEqual(open_p2_val["sources"][0]["source_id"], "source2")

            # open_memory(match_ref=...) preserves status="found" in payload while CapabilityResult.status="ok"
            open_match = open_h.execute(
                call=open_h.normalize_call({"type": "open_memory", "match_ref": card["match_ref"]}),
                context=prog_ctx,
            )
            self.assertEqual(open_match.capability_result.status, "ok")
            open_match_val = open_match.capability_result.value
            jsonschema.validate(open_match_val, OPEN_MEMORY_TOOL_SPEC.output_schema)
            self.assertEqual(open_match_val["status"], "found")
            self.assertEqual(open_match_val["sources"][0]["source_id"], first_source_ref)
            self.assertEqual(open_match_val["sources"][0]["content"], "hello coffee meeting")
            self.assertNotIn("raw-secret-src-1", json.dumps(open_match_val))

            # Expand window on read_memory_timeline using structured source_id (no prose parsing)
            tl_res = tl_h.execute(
                call=tl_h.normalize_call({
                    "type": "read_memory_timeline",
                    "anchor_source_id": first_source_ref,
                    "before_turns": 1,
                    "after_turns": 1,
                }),
                context=prog_ctx,
            )
            self.assertEqual(tl_res.capability_result.status, "ok")
            tl_val = tl_res.capability_result.value
            jsonschema.validate(tl_val, READ_MEMORY_TIMELINE_TOOL_SPEC.output_schema)
            self.assertEqual([item["source_id"] for item in tl_val["sources"]], ["source1", "source2"])
            self.assertNotIn("raw-secret-src-1", json.dumps(tl_val))
            self.assertNotIn("raw-secret-src-2", json.dumps(tl_val))

            # Model consumer stays untouched (no capability_result)
            model_open = open_h.execute(
                call=open_h.normalize_call({"type": "open_memory", "match_ref": card["match_ref"]}),
                context=_context(result_consumer="model"),
            )
            self.assertIsNone(model_open.capability_result)

        # Rejections also satisfy memory output_schema
        bad_open = open_h.execute(
            call=open_h.normalize_call({"type": "open_memory", "memory_id": "memory999"}),
            context=prog_ctx,
        )
        self.assertTrue(bad_open.capability_result.is_error)
        jsonschema.validate(bad_open.capability_result.content, OPEN_MEMORY_TOOL_SPEC.output_schema)

    def test_retrieve_and_conversations_output_schemas(self) -> None:
        prog_ctx = _context(result_consumer="program")
        policy = SimpleNamespace(
            _private_scope=lambda _context: None,
            list_conversations=lambda *, context, cursor="", limit=20: {
                "ok": True,
                "status": "ok",
                "items": [{"conversation": "current", "display_name": "当前会话", "current": True}],
                "next_cursor": "",
                "complete": True,
                "directory_complete": True,
            },
        )
        conv_h = ListMemoryConversationsToolHandler(read_policy_provider=lambda: policy)
        conv_h.reference_store = self.store
        conv_res = conv_h.execute(call={"type": "list_memory_conversations"}, context=prog_ctx)
        jsonschema.validate(conv_res.capability_result.value, LIST_MEMORY_CONVERSATIONS_TOOL_SPEC.output_schema)

        engine_err = SimpleNamespace(
            job_store=self.store,
            store=SimpleNamespace(get_message_by_source_id=lambda _sid: None),
            memory_read_policy=None,
            memcore_manager=SimpleNamespace(enabled=False, available=False),
        )
        err_res = execute_retrieve_memory_tool(
            engine_err,
            call={"type": "retrieve_memory", "query": "test"},
            context=prog_ctx,
        )
        jsonschema.validate(err_res.capability_result.content, RETRIEVE_MEMORY_TOOL_SPEC.output_schema)

    def test_execution_handlers_and_output_schemas(self) -> None:
        prog_ctx = _context(result_consumer="program")
        # Unknown task_ref / unavailable provider on status, cancel, input -> CapabilityResult + schema valid
        status_h = ExecStatusToolHandler(execution_provider=None)
        status_h.reference_store = self.store
        unknown_status = status_h.execute(call={"type": "read_task_output", "task_ref": "cmd99"}, context=prog_ctx)
        self.assertTrue(unknown_status.capability_result.is_error)
        self.assertEqual(unknown_status.capability_result.status, "unknown")
        jsonschema.validate(unknown_status.capability_result.content, EXEC_STATUS_TOOL_SPEC.output_schema)

        real_ref = task_reference(self.store, prog_ctx, "execrun_real_1")
        unavail_status = status_h.execute(call={"type": "read_task_output", "task_ref": real_ref}, context=prog_ctx)
        self.assertTrue(unavail_status.capability_result.is_error)
        self.assertEqual(unavail_status.capability_result.status, "unavailable")
        jsonschema.validate(unavail_status.capability_result.content, EXEC_STATUS_TOOL_SPEC.output_schema)

        cancel_h = ExecCancelToolHandler(execution_provider=None)
        cancel_h.reference_store = self.store
        unknown_cancel = cancel_h.execute(call={"type": "cancel_task", "task_ref": "cmd99"}, context=prog_ctx)
        self.assertTrue(unknown_cancel.capability_result.is_error)
        jsonschema.validate(unknown_cancel.capability_result.content, EXEC_CANCEL_TOOL_SPEC.output_schema)

        unavail_cancel = cancel_h.execute(call={"type": "cancel_task", "task_ref": real_ref}, context=prog_ctx)
        self.assertTrue(unavail_cancel.capability_result.is_error)
        jsonschema.validate(unavail_cancel.capability_result.content, EXEC_CANCEL_TOOL_SPEC.output_schema)

        # write_command_input written, pending, rejected, unavailable, blocked, approval_required
        provider = SimpleNamespace(
            input=Mock(
                side_effect=[
                    {"status": "written", "reason": "", "sequence": 1, "next_sequence": 2, "written_bytes": 3, "stdin_closed": False},
                    {"status": "pending", "reason": "", "sequence": 2, "next_sequence": 3, "written_bytes": 0, "stdin_closed": False},
                    {"status": "rejected", "reason": "stdin_closed", "sequence": 2, "next_sequence": 3, "written_bytes": 0},
                ]
            )
        )
        input_h = ExecInputToolHandler(execution_provider=provider)
        input_h.reference_store = self.store
        allow_decision = SimpleNamespace(allowed=True, requires_user_decision=False, reason="", request_fingerprint="")
        with patch.object(input_h, "_permission_decision", return_value=allow_decision):
            res_written = input_h.execute(
                call={"type": "write_command_input", "task_ref": real_ref, "action": "write", "sequence": 1, "text": "hi\n", "close": False},
                context=prog_ctx,
            )
            self.assertFalse(res_written.capability_result.is_error)
            self.assertEqual(res_written.capability_result.status, "ok")
            self.assertEqual(res_written.capability_result.value["status"], "written")
            self.assertNotIn("run_id", res_written.capability_result.value)
            jsonschema.validate(res_written.capability_result.value, EXEC_INPUT_TOOL_SPEC.output_schema)

            res_pending = input_h.execute(
                call={"type": "write_command_input", "task_ref": real_ref, "action": "status"},
                context=prog_ctx,
            )
            self.assertFalse(res_pending.capability_result.is_error)
            self.assertEqual(res_pending.capability_result.status, "pending")
            jsonschema.validate(res_pending.capability_result.value, EXEC_INPUT_TOOL_SPEC.output_schema)

            res_rejected = input_h.execute(
                call={"type": "write_command_input", "task_ref": real_ref, "action": "write", "sequence": 2, "text": "x", "close": False},
                context=prog_ctx,
            )
            self.assertTrue(res_rejected.capability_result.is_error)
            self.assertEqual(res_rejected.capability_result.status, "rejected")
            jsonschema.validate(res_rejected.capability_result.content, EXEC_INPUT_TOOL_SPEC.output_schema)

        # Blocked & approval_required
        blocked_h = ExecInputToolHandler(execution_provider=provider)
        blocked_h.reference_store = self.store
        with patch.object(
            blocked_h,
            "_permission_decision",
            return_value=SimpleNamespace(allowed=False, requires_user_decision=False, reason="policy_blocked", request_fingerprint=""),
        ):
            res_blocked = blocked_h.execute(
                call={"type": "write_command_input", "task_ref": real_ref, "action": "write", "sequence": 1, "text": "hi", "close": False},
                context=prog_ctx,
            )
        self.assertTrue(res_blocked.capability_result.is_error)
        self.assertEqual(res_blocked.capability_result.status, "blocked")
        jsonschema.validate(res_blocked.capability_result.content, EXEC_INPUT_TOOL_SPEC.output_schema)

        approval_h = ExecInputToolHandler(execution_provider=provider)
        approval_h.reference_store = self.store
        with patch.object(
            approval_h,
            "_permission_decision",
            return_value=SimpleNamespace(
                allowed=False,
                requires_user_decision=True,
                reason="confirm_needed",
                request_fingerprint="",
                request=None,
            ),
        ):
            res_approval = approval_h.execute(
                call={"type": "write_command_input", "task_ref": real_ref, "action": "write", "sequence": 1, "text": "hi", "close": False},
                context=prog_ctx,
            )
        self.assertTrue(res_approval.capability_result.is_error)
        self.assertEqual(res_approval.capability_result.status, "approval_required")
        jsonschema.validate(res_approval.capability_result.content, EXEC_INPUT_TOOL_SPEC.output_schema)

        # _mapped_result output schema validation across run_command & read_task_output
        run_handler = _DummyExecutionHandler("run_command", self.store)
        mapped_ok = SimpleNamespace(
            event_status=EXEC_STATUS_COMPLETED,
            reason="exit_0",
            model_feedback="done",
            event={"type": "capability_execution_result", "status": EXEC_STATUS_COMPLETED},
            data={
                "status": EXEC_STATUS_COMPLETED,
                "run_id": "execrun_schema_1",
                "exit_code": 0,
                "stdout": "hello\n",
                "stderr": "",
                "progress": {"elapsed_seconds": 0.1, "output_bytes": 6, "output_idle_seconds": 0.0},
                "effective_cwd": "C:/fixtures/sample-project",
                "workspace_id": "",
                "generated_resources": [{"handle": "gen_1", "name": "out.txt"}],
                "artifact_status": "registered",
            },
        )
        run_ok = run_handler._mapped_result(mapped_ok, context=prog_ctx)
        self.assertEqual(run_ok.capability_result.status, "ok")
        self.assertEqual(run_ok.capability_result.value["status"], EXEC_STATUS_COMPLETED)
        jsonschema.validate(run_ok.capability_result.value, EXEC_RUN_TOOL_SPEC.output_schema)

        mapped_view = SimpleNamespace(
            event_status=EXEC_STATUS_RUNNING,
            reason="",
            model_feedback="running",
            event={"type": "capability_execution_result", "status": EXEC_STATUS_RUNNING},
            data={
                "status": EXEC_STATUS_RUNNING,
                "run_id": "execrun_schema_1",
                "output": "1 | line1\n",
                "output_view": {
                    "output_view": "since",
                    "task_status": EXEC_STATUS_RUNNING,
                    "has_omitted_output": False,
                    "shown_log_lines": [[1, 1]],
                    "total_log_lines": 1,
                    "output_source": "command_log",
                },
                "next_cursor": "raw-exec-cursor-1",
            },
        )
        status_ok = status_h._mapped_result(mapped_view, context=prog_ctx)
        self.assertEqual(status_ok.capability_result.status, EXEC_STATUS_RUNNING)
        jsonschema.validate(status_ok.capability_result.value, EXEC_STATUS_TOOL_SPEC.output_schema)


if __name__ == "__main__":
    unittest.main()
