"""End-to-end host tests for ``capability_exec`` real engine wiring."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

from capcore import CapabilityResult, CapabilityToolSpec

from companion_v01.bots.bindings.jobs import REFERENCE_STORE_TOOLS
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.memcore_integration.retrieval.access import MemoryReadPolicy
from companion_v01.tools.contracts import (
    BaseToolHandler,
    ToolExecutionContext,
    ToolExecutionResult,
)
from companion_v01.tools.definitions.orchestration import CAPABILITY_EXEC_TOOL_SPEC
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.exposure.initial import initial_exposure_mode
from companion_v01.tools.exposure.projection import directory_text, route_invocation
from companion_v01.tools.exposure.providers import build_adapter_tool_handlers as _real_build_adapter_tool_handlers
from companion_v01.tools.orchestration.host import OrchestrationHostExecutor
from companion_v01.tools.orchestration.runtime import DEFAULT_TIMEOUT_SECONDS, RuntimeResult
from companion_v01.tools.protocol.invocation import ToolInvocation, invocation_from_call
from companion_v01.tools.scheduling.wait import batch_wait_budget, foreground_wait_seconds


def _desktop_client() -> ClientProtocolContext:
    return ClientProtocolContext(
        requested_mode=ClientMode.DESKTOP_PET,
        effective_mode=ClientMode.DESKTOP_PET,
    )


def _qq_group_client() -> ClientProtocolContext:
    return ClientProtocolContext(
        requested_mode=ClientMode.QQ_TEXT,
        effective_mode=ClientMode.QQ_TEXT,
    )


def _build_real_engine(temp_dir: str) -> AkaneMemoryEngine:
    base = Path(temp_dir)
    engine_dir = base / "engine"
    engine_dir.mkdir(parents=True, exist_ok=True)
    engine = AkaneMemoryEngine(base_dir=engine_dir)
    job_store = HostJobStore(engine.store.db_path)
    engine.job_store = job_store
    if engine.memcore_manager is not None:
        engine.memcore_manager.reference_store = job_store
    for name in REFERENCE_STORE_TOOLS:
        handler = engine.tool_handlers.get(name)
        if handler is not None:
            handler.reference_store = job_store
    conversation_refs = ConversationReferenceAuthority(
        engine_dir / "conv_refs.key",
        instance_id=str(getattr(engine.instance_context, "instance_id", "") or "local_default"),
    )
    engine.owner_private_policy = OwnerPrivateSessionPolicy(
        enabled=False,
        master_qq="",
        references=conversation_refs,
        manager=engine.memcore_manager,
        store=engine.store,
    )
    engine.memory_read_policy = MemoryReadPolicy(
        store=engine.store,
        bot_id=str(getattr(engine.instance_context, "instance_id", "") or "local_default"),
        master_qq="",
        enabled=lambda: True,
        resolve_origin=conversation_refs.resolve,
        key_path=engine_dir / "memory_read_cursor.key",
        private_policy=engine.owner_private_policy,
    )
    engine.host_tool_jobs = HostToolJobRuntime(
        engine=engine,
        store=job_store,
        background_tasks=engine.background_tasks,
        conversation_ref_issuer=conversation_refs.issue,
    )
    return engine


def _dispatch_model_call(
    engine: AkaneMemoryEngine,
    call: dict,
    *,
    profile_user_id: str,
    session_id: str,
    now_ts: int,
    client_context: ClientProtocolContext | None,
    character_pack_id: str = "cecilia",
    request_context: dict | None = None,
    selection=None,
):
    active_selection = selection or engine._resolve_capability_selection(
        client_context=client_context,
        profile_user_id=profile_user_id,
        session_id=session_id,
        character_pack_id=character_pack_id,
    )
    routed_call = dict(call)
    routed_selection = active_selection
    if routed_call.get("type") == "capability_invoke":
        routed_call, routed_selection = route_invocation(routed_call, active_selection)
    inv = invocation_from_call(
        routed_call,
        source="native",
        invocation_id=f"test-{uuid.uuid4().hex[:10]}",
        capability_selection=routed_selection,
    )
    assert inv is not None
    return execute_tool_invocation(
        engine,
        invocation=inv,
        profile_user_id=profile_user_id,
        session_id=session_id,
        character_pack_id=character_pack_id,
        visual_payload={},
        now_ts=now_ts,
        client_context=client_context,
        request_context=request_context,
        raw_tool_call=routed_call,
    )


class _SlowReadonlyToolHandler(BaseToolHandler):
    """Real long_task handler simulating a slow child job for detach/timeout/cancel tests."""

    tool_type = "demo.slow_probe"

    def __init__(self, *, delay_seconds: float = 0.6) -> None:
        self.delay_seconds = delay_seconds
        self.observed_wait_budgets: list[float | None] = []
        self.cancelled_flags: list[bool] = []
        self.started = threading.Event()
        self.finished = threading.Event()

    def tool_spec(self) -> CapabilityToolSpec:
        return CapabilityToolSpec(
            capability_id=self.tool_type,
            display_name="Slow probe",
            description="Test long_task handler for background child cancellation and wait-budget detachment.",
            input_schema={
                "type": "object",
                "properties": {"tag": {"type": "string"}},
                "required": [],
                "additionalProperties": False,
            },
            risk="low",
            confirm="never",
            effects=(),
            visible_in=("desktop", "qq", "web"),
            execution_class="long_task",
            idempotency="read_only",
        )

    def capability_status(self) -> dict:
        return {"enabled": True, "status": "available"}

    def normalize_call(self, value):
        if isinstance(value, dict) and value.get("type") == self.tool_type:
            return {"type": self.tool_type, "tag": str(value.get("tag") or "x")}
        return None

    def execute(self, *, call: dict, context: ToolExecutionContext) -> ToolExecutionResult:
        self.observed_wait_budgets.append(foreground_wait_seconds(60.0))
        self.started.set()
        deadline = time.monotonic() + self.delay_seconds
        was_cancelled = False
        while time.monotonic() < deadline:
            if callable(context.cancel_requested) and context.cancel_requested():
                was_cancelled = True
                break
            time.sleep(0.02)
        self.cancelled_flags.append(was_cancelled)
        self.finished.set()
        payload = {"tag": call["tag"], "cancelled": was_cancelled}
        return ToolExecutionResult(
            tool_type=self.tool_type,
            followup_context=json.dumps(payload),
            capability_result=CapabilityResult(
                is_error=was_cancelled,
                status="cancelled" if was_cancelled else "completed",
                reason="cancelled" if was_cancelled else "",
                content=payload,
                value=payload,
            ),
        )


class _SchemaCheckedEffectfulHandler(BaseToolHandler):
    """Handler with explicit output_schema to verify runtime output validation and no-retry."""

    tool_type = "demo.schema_probe"

    def __init__(self, *, return_bad_output: bool = False) -> None:
        self.return_bad_output = return_bad_output
        self.invocation_count = 0

    def tool_spec(self) -> CapabilityToolSpec:
        return CapabilityToolSpec(
            capability_id=self.tool_type,
            display_name="Schema probe",
            description="Test handler with strict output_schema.",
            input_schema={
                "type": "object",
                "properties": {"mode": {"type": "string"}},
                "required": [],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {"count": {"type": "integer"}},
                "required": ["count"],
                "additionalProperties": False,
            },
            risk="low",
            confirm="never",
            effects=("test_effect",),
            visible_in=("desktop", "qq", "web"),
            execution_class="sync",
            idempotency="effectful",
        )

    def capability_status(self) -> dict:
        return {"enabled": True, "status": "available"}

    def normalize_call(self, value):
        if isinstance(value, dict) and value.get("type") == self.tool_type:
            return {"type": self.tool_type, "mode": str(value.get("mode") or "ok")}
        return None

    def execute(self, *, call: dict, context: ToolExecutionContext) -> ToolExecutionResult:
        self.invocation_count += 1
        payload = {"wrong_field": "oops"} if self.return_bad_output else {"count": 7}
        return ToolExecutionResult(
            tool_type=self.tool_type,
            followup_context=json.dumps(payload),
            capability_result=CapabilityResult(
                is_error=False,
                status="completed",
                content=payload,
                value=payload,
            ),
        )


class OrchestrationHostTests(unittest.TestCase):
    def test_spec_defaults_to_runtime_timeout_and_no_hard_300_ceiling(self) -> None:
        self.assertEqual(DEFAULT_TIMEOUT_SECONDS, 300.0)
        timeout_prop = CAPABILITY_EXEC_TOOL_SPEC.input_schema["properties"]["timeout_seconds"]
        self.assertEqual(timeout_prop.get("exclusiveMinimum"), 0)
        self.assertNotIn("maximum", timeout_prop)
        self.assertEqual(CAPABILITY_EXEC_TOOL_SPEC.output_schema["required"], ["ok", "execution_id", "status"])
        self.assertIn("value", CAPABILITY_EXEC_TOOL_SPEC.output_schema["properties"])

        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                handler = engine.tool_handlers["capability_exec"]
                normalized = handler.normalize_call(
                    {"type": "capability_exec", "code": "return 1;", "timeout_seconds": 600}
                )
                self.assertEqual(normalized, {"type": "capability_exec", "code": "return 1;", "timeout_seconds": 600.0})
                self.assertIsNone(
                    handler.normalize_call({"type": "capability_exec", "code": "return 1;", "timeout_seconds": 0})
                )
            finally:
                engine.close()

    def test_resident_exposure_keeps_catalog_and_discovery_reachable(self) -> None:
        # capability_exec is part of the resident discovery/control spine; its
        # catalog reachability and load path must survive that presentation.
        self.assertEqual(initial_exposure_mode("capability_exec"), "resident")
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                self.assertIn("capability_exec", engine.tool_handlers)
                self.assertIsNotNone(engine.orchestration_workspaces)

                selection = engine._resolve_capability_selection(
                    client_context=_desktop_client(),
                    profile_user_id="alice",
                    session_id="s1",
                )
                self.assertIn("capability_exec", selection.capability_catalog.capability_ids)
                self.assertIn("capability_exec", selection.tool_names)
                self.assertEqual(selection.exposure_modes.get("capability_exec"), "resident")
                self.assertIn("capability_exec", selection.schema_tool_names)
                # Resident tools are declared natively and are intentionally not
                # repeated in the on-demand directory.
                self.assertNotIn("capability_exec", directory_text(selection))

                list_res, _ = _dispatch_model_call(
                    engine,
                    {"type": "capability_list"},
                    profile_user_id="alice",
                    session_id="s1",
                    now_ts=1712400000,
                    client_context=_desktop_client(),
                    selection=selection,
                )
                self.assertIn("capability_exec", list_res.followup_context)

                load_res, _ = _dispatch_model_call(
                    engine,
                    {"type": "capability_load", "capability_ids": ["capability_exec"]},
                    profile_user_id="alice",
                    session_id="s1",
                    now_ts=1712400000,
                    client_context=_desktop_client(),
                    selection=selection,
                )
                self.assertIn("capability_exec", load_res.followup_context)
            finally:
                engine.close()

    def test_sync_js_and_workspace_persist_and_preserve_deep_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                res1, env1 = _dispatch_model_call(
                    engine,
                    {
                        "type": "capability_invoke",
                        "capability_id": "capability_exec",
                        "arguments": {
                            "code": (
                                "await workspace.set('items', [1, 2, 3]);\n"
                                "console.log('stored items');\n"
                                "let deep = { leaf: 42 };\n"
                                "for (let i = 0; i < 14; i++) deep = { nested: deep };\n"
                                "return { count: 3, deep };"
                            ),
                        },
                    },
                    profile_user_id="alice",
                    session_id="s_ws",
                    now_ts=1712400000,
                    client_context=_desktop_client(),
                )
                self.assertEqual(env1.status, "ok", res1.followup_context)
                body1 = res1.capability_result.value
                self.assertTrue(body1["ok"])
                self.assertEqual(body1["value"]["count"], 3)
                cursor = body1["value"]["deep"]
                for _ in range(14):
                    self.assertIsInstance(cursor, dict)
                    cursor = cursor["nested"]
                self.assertEqual(cursor, {"leaf": 42})
                self.assertEqual(body1["workspace"]["status"], "committed")
                self.assertEqual(body1["workspace"]["applied_writes"], 1)
                self.assertEqual(body1["console"][0]["message"], "stored items")

                res2, env2 = _dispatch_model_call(
                    engine,
                    {
                        "type": "capability_invoke",
                        "capability_id": "capability_exec",
                        "arguments": {
                            "code": "const items = await workspace.get('items'); return items.map(x => x * 10);",
                        },
                    },
                    profile_user_id="alice",
                    session_id="s_ws",
                    now_ts=1712400001,
                    client_context=_desktop_client(),
                )
                self.assertEqual(env2.status, "ok", res2.followup_context)
                body2 = res2.capability_result.value
                self.assertTrue(body2["ok"])
                self.assertEqual(body2["value"], [10, 20, 30])
            finally:
                engine.close()

    def test_non_finite_runtime_result_fails_explicitly_without_silent_null(self) -> None:
        async def _fake_nan_runtime(*args, **kwargs):
            return RuntimeResult(ok=True, status="completed", value={"bad": float("nan")})

        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                executor = OrchestrationHostExecutor(
                    engine=engine,
                    workspace_store=engine.orchestration_workspaces,
                    execute_runtime_fn=_fake_nan_runtime,
                )
                res = executor.execute(
                    call={"type": "capability_exec", "code": "return 1;"},
                    context=ToolExecutionContext(
                        profile_user_id="alice",
                        session_id="s_nan",
                        now_ts=1712400000,
                        visual_payload={},
                        client_mode="desktop_pet",
                    ),
                )
                body = res.capability_result.content
                self.assertFalse(body["ok"])
                self.assertEqual(body["reason"], "non_json_serializable_result")
            finally:
                engine.close()

    def test_workspace_rolls_back_and_recursive_rejection_surfaces_structured_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                _dispatch_model_call(
                    engine,
                    {
                        "type": "capability_invoke",
                        "capability_id": "capability_exec",
                        "arguments": {"code": "await workspace.set('k', 'initial'); return 'ok';"},
                    },
                    profile_user_id="alice",
                    session_id="s_rb",
                    now_ts=1712400000,
                    client_context=_desktop_client(),
                )

                res_fail, env_fail = _dispatch_model_call(
                    engine,
                    {
                        "type": "capability_invoke",
                        "capability_id": "capability_exec",
                        "arguments": {
                            "code": (
                                "await workspace.set('k', 'mutated');\n"
                                "const rec = await tools.call('capability_exec', { code: 'return 1;' });\n"
                                "const waitRes = await tools.wait('task999', 1);\n"
                                "throw new Error('boom:' + rec.kind + ':' + rec.status + ':' + rec.error.code + ':' + waitRes.status);"
                            ),
                        },
                    },
                    profile_user_id="alice",
                    session_id="s_rb",
                    now_ts=1712400001,
                    client_context=_desktop_client(),
                )
                self.assertEqual(env_fail.status, "error")
                body_fail = res_fail.capability_result.content
                self.assertFalse(body_fail["ok"])
                self.assertIn("boom:error:rejected:", body_fail["error"]["message"])
                self.assertNotIn("TypeError", body_fail["error"]["message"])
                self.assertEqual(body_fail["subcalls"][0]["status"], "rejected")

                res_verify, _ = _dispatch_model_call(
                    engine,
                    {
                        "type": "capability_invoke",
                        "capability_id": "capability_exec",
                        "arguments": {"code": "return await workspace.get('k');"},
                    },
                    profile_user_id="alice",
                    session_id="s_rb",
                    now_ts=1712400002,
                    client_context=_desktop_client(),
                )
                body_verify = res_verify.capability_result.value
                self.assertEqual(body_verify["value"], "initial")
            finally:
                engine.close()

    def test_real_readonly_tool_call_and_read_task_output_evidence_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                res, env = _dispatch_model_call(
                    engine,
                    {
                        "type": "capability_invoke",
                        "capability_id": "capability_exec",
                        "arguments": {
                            "code": (
                                "const convs = await tools.call('list_memory_conversations', {});\n"
                                "const rows = (convs.data && convs.data.items) || [];\n"
                                "await workspace.set('convs', rows);\n"
                                "return { status: convs.data && convs.data.status, count: rows.length, first: rows[0] && rows[0].conversation };"
                            ),
                        },
                    },
                    profile_user_id="alice",
                    session_id="s_real",
                    now_ts=1712400001,
                    client_context=_desktop_client(),
                )
                self.assertEqual(env.status, "ok", res.followup_context)
                body = res.capability_result.value
                self.assertTrue(body["ok"])
                self.assertEqual(body["value"]["status"], "ok")
                self.assertGreaterEqual(body["value"]["count"], 1)
                self.assertEqual(body["value"]["first"], "current")
                self.assertEqual(body["subcalls"][0]["tool_name"], "list_memory_conversations")
                self.assertEqual(body["subcalls"][0]["status"], "succeeded")
                task_ref = body["subcalls"][0]["task_ref"]
                self.assertTrue(task_ref.startswith("task"))
                self.assertEqual(body["reloadable_tasks"][0]["task_ref"], task_ref)

                # Verify real read_task_output reads back the recorded sync child tool result
                # in the same owner scope, and rejects cross-session access.
                read_res, read_env = _dispatch_model_call(
                    engine,
                    {"type": "read_task_output", "task_ref": task_ref, "output_view": "since"},
                    profile_user_id="alice",
                    session_id="s_real",
                    now_ts=1712400002,
                    client_context=_desktop_client(),
                )
                self.assertEqual(read_env.status, "ok", read_res.followup_context)
                self.assertIn("current", read_res.followup_context)
                self.assertIn("list_memory_conversations", read_res.followup_context)

                wrong_scope_res, _ = _dispatch_model_call(
                    engine,
                    {"type": "read_task_output", "task_ref": task_ref, "output_view": "since"},
                    profile_user_id="alice",
                    session_id="other_session",
                    now_ts=1712400003,
                    client_context=_desktop_client(),
                )
                self.assertIn("task_reference_unknown", wrong_scope_res.followup_context)
            finally:
                engine.close()

    def test_output_schema_violation_returns_task_ref_and_never_retries(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                probe = _SchemaCheckedEffectfulHandler(return_bad_output=True)

                def _with_probe(*args, **kwargs):
                    handlers = dict(_real_build_adapter_tool_handlers(*args, **kwargs))
                    handlers[probe.tool_type] = probe
                    return handlers

                with patch(
                    "companion_v01.tools.exposure.resolution.build_adapter_tool_handlers",
                    side_effect=_with_probe,
                ):
                    selection = engine._resolve_capability_selection(
                        client_context=_desktop_client(),
                        profile_user_id="alice",
                        session_id="s_schema",
                    )

                    res, env = _dispatch_model_call(
                        engine,
                        {
                            "type": "capability_invoke",
                            "capability_id": "capability_exec",
                            "arguments": {
                                "code": (
                                    "const outcome = await tools.call('demo.schema_probe', { mode: 'bad' });\n"
                                    "return { kind: outcome.kind, status: outcome.status, code: outcome.error.code, task_ref: outcome.task_ref };"
                                ),
                            },
                        },
                        profile_user_id="alice",
                        session_id="s_schema",
                        now_ts=1712400000,
                        client_context=_desktop_client(),
                        selection=selection,
                    )
                    self.assertEqual(env.status, "ok", res.followup_context)
                    body = res.capability_result.value
                    self.assertEqual(probe.invocation_count, 1)
                    self.assertEqual(body["value"]["kind"], "error")
                    self.assertEqual(body["value"]["status"], "failed")
                    self.assertEqual(body["value"]["code"], "output_contract_violation")
                    self.assertTrue(body["value"]["task_ref"].startswith("task"))
                    self.assertEqual(body["subcalls"][0]["error_code"], "output_contract_violation")

                    read_res, read_env = _dispatch_model_call(
                        engine,
                        {"type": "read_task_output", "task_ref": body["value"]["task_ref"]},
                        profile_user_id="alice",
                        session_id="s_schema",
                        now_ts=1712400001,
                        client_context=_desktop_client(),
                        selection=selection,
                    )
                    self.assertEqual(read_env.status, "ok", read_res.followup_context)
                    self.assertIn("wrong_field", read_res.followup_context)
            finally:
                engine.close()

    def test_oversized_result_saves_full_generated_file_and_preserves_capability_result(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                res, env = _dispatch_model_call(
                    engine,
                    {
                        "type": "capability_invoke",
                        "capability_id": "capability_exec",
                        "arguments": {
                            "code": (
                                "const convs = await tools.call('list_memory_conversations', {});\n"
                                "const items = [];\n"
                                "for (let i = 0; i < 450; i++) items.push({ idx: i, pad: 'PAYLOAD_ROW_' + i + '_ABCDEF' });\n"
                                "return { conv_status: convs.status, items, tail_sentinel: 'SENTINEL_END_987654321' };"
                            ),
                        },
                    },
                    profile_user_id="alice",
                    session_id="s_big",
                    now_ts=1712400000,
                    client_context=_desktop_client(),
                )
                self.assertEqual(env.status, "ok")
                self.assertIsNotNone(res.followup_envelope)
                self.assertTrue(res.followup_envelope.producer_bounded)
                self.assertFalse(res.followup_envelope.complete)
                self.assertIsNotNone(res.followup_envelope.continuation)
                self.assertEqual(res.followup_envelope.continuation["type"], "inspect_generated_file")
                gen_handle = res.followup_envelope.continuation["target"]
                self.assertTrue(gen_handle.startswith("gen_"))

                # Full CapabilityResult must remain un-truncated.
                self.assertIsNotNone(res.capability_result)
                self.assertTrue(res.capability_result.has_value)
                self.assertEqual(res.capability_result.value["value"]["tail_sentinel"], "SENTINEL_END_987654321")
                self.assertEqual(len(res.capability_result.value["value"]["items"]), 450)

                # Model-visible preview must contain only program output, not raw full child followups.
                self.assertIn("【结果展示不完整】", res.followup_context)
                self.assertIn(gen_handle, res.followup_context)

                # Read back complete generated file via real inspect_generated_file (following cursor pages).
                chunks: list[str] = []
                cursor = None
                for _ in range(10):
                    read_args = (
                        {"cursor": cursor}
                        if cursor
                        else {"target": gen_handle, "section": "content", "max_chars": 40000}
                    )
                    insp_res, insp_env = _dispatch_model_call(
                        engine,
                        {"type": "capability_invoke", "capability_id": "inspect_generated_file", "arguments": read_args},
                        profile_user_id="alice",
                        session_id="s_big",
                        now_ts=1712400001,
                        client_context=_desktop_client(),
                    )
                    self.assertEqual(insp_env.status, "ok", insp_res.followup_context)
                    chunks.append(insp_res.followup_context)
                    if insp_res.followup_envelope is not None and insp_res.followup_envelope.complete:
                        break
                    next_cont = insp_res.followup_envelope.continuation if insp_res.followup_envelope else None
                    cursor = next_cont.get("cursor") if isinstance(next_cont, dict) else None
                    if not cursor:
                        break
                full_text = "\n".join(chunks)
                self.assertIn("SENTINEL_END_987654321", full_text)

                # Verify cross-session inspect_generated_file isolation.
                cross_res, _ = _dispatch_model_call(
                    engine,
                    {"type": "capability_invoke", "capability_id": "inspect_generated_file",
                     "arguments": {"target": gen_handle, "section": "content"}},
                    profile_user_id="alice",
                    session_id="other_session",
                    now_ts=1712400002,
                    client_context=_desktop_client(),
                )
                self.assertNotIn("SENTINEL_END_987654321", cross_res.followup_context)
            finally:
                engine.close()

    def test_oversized_result_sink_failure_reports_incomplete_honestly(self) -> None:
        async def _fake_big_runtime(*args, **kwargs):
            return RuntimeResult(
                ok=True,
                status="completed",
                value={"big": "X" * 20000, "tail_sentinel": "END_MARKER"},
            )

        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                with patch.object(engine, "_get_generated_file_service", return_value=None):
                    executor = OrchestrationHostExecutor(
                        engine=engine,
                        workspace_store=engine.orchestration_workspaces,
                        execute_runtime_fn=_fake_big_runtime,
                    )
                    res = executor.execute(
                        call={"type": "capability_exec", "code": "return 1;"},
                        context=ToolExecutionContext(
                            profile_user_id="alice",
                            session_id="s_nosink",
                            now_ts=1712400000,
                            visual_payload={},
                            client_mode="desktop_pet",
                        ),
                    )
                self.assertFalse(res.followup_envelope.complete)
                self.assertTrue(res.followup_envelope.producer_bounded)
                self.assertIn("未能保存", res.followup_context)
                self.assertEqual(res.capability_result.value["value"]["tail_sentinel"], "END_MARKER")
            finally:
                engine.close()

    def test_wait_and_cancel_respect_revoked_execution_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                base_selection = engine._resolve_capability_selection(
                    client_context=_desktop_client(),
                    profile_user_id="alice",
                    session_id="s_allow",
                )
                revoked_allowlist = frozenset(
                    name
                    for name in base_selection.capability_catalog.capability_ids
                    if name not in {"read_task_output", "cancel_task"}
                )
                restricted_selection = replace(base_selection, execution_allowlist=revoked_allowlist)
                res = engine.tool_handlers["capability_exec"].execute(
                    call={
                        "type": "capability_exec",
                        "code": (
                            "const w = await tools.wait('task1', 1);\n"
                            "const c = await tools.cancel('task2');\n"
                            "const wErr = (w.error || (w.result && w.result.error) || {});\n"
                            "return { w: wErr.code, wStatus: w.status, c: c.error.code, cStatus: c.status };"
                        ),
                    },
                    context=ToolExecutionContext(
                        profile_user_id="alice",
                        session_id="s_allow",
                        now_ts=1712400000,
                        visual_payload={},
                        client_mode="desktop_pet",
                        capability_selection=restricted_selection,
                    ),
                )
                body = res.capability_result.value
                self.assertTrue(body["ok"], res.followup_context)
                self.assertEqual(
                    body["value"],
                    {
                        "w": "capability_not_allowed",
                        "wStatus": "rejected",
                        "c": "capability_not_allowed",
                        "cStatus": "rejected",
                    },
                )
            finally:
                engine.close()

    def test_qq_shared_group_missing_actor_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                res, env = _dispatch_model_call(
                    engine,
                    {
                        "type": "capability_invoke",
                        "capability_id": "capability_exec",
                        "arguments": {"code": "return 1;"},
                    },
                    profile_user_id="alice",
                    session_id="qq_group_shared_12345",
                    now_ts=1712400000,
                    client_context=_qq_group_client(),
                    request_context={"qq_delivery_context": {"group_id": 12345}},
                )
                self.assertEqual(env.status, "error")
                self.assertIn("workspace_group_actor_required", res.followup_context)
            finally:
                engine.close()

    def test_unawaited_start_timeout_and_detaches_wait_budget(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                slow_handler = _SlowReadonlyToolHandler(delay_seconds=3.0)

                def _with_slow(*args, **kwargs):
                    handlers = dict(_real_build_adapter_tool_handlers(*args, **kwargs))
                    handlers[slow_handler.tool_type] = slow_handler
                    return handlers

                with patch(
                    "companion_v01.tools.exposure.resolution.build_adapter_tool_handlers",
                    side_effect=_with_slow,
                ):
                    selection = engine._resolve_capability_selection(
                        client_context=_desktop_client(),
                        profile_user_id="alice",
                        session_id="s_timeout",
                    )

                    with batch_wait_budget(0.1):
                        res, env = _dispatch_model_call(
                            engine,
                            {
                                "type": "capability_invoke",
                                "capability_id": "capability_exec",
                                "arguments": {
                                    "timeout_seconds": 1.2,
                                    "code": (
                                        "const t = await tools.start('demo.slow_probe', { tag: 'bg1' });\n"
                                        "await new Promise(r => setTimeout(r, 3000));\n"
                                        "return t;"
                                    ),
                                },
                            },
                            profile_user_id="alice",
                            session_id="s_timeout",
                            now_ts=1712400000,
                            client_context=_desktop_client(),
                            selection=selection,
                        )
                    # Outer capability_exec hit 0.1s batch wait budget and detached to background job.
                    self.assertEqual(env.status, "ok", res.followup_context)
                    cap_exec_state = res.state_updates["capability_execution"]
                    outer_task_ref = cap_exec_state["task_ref"]
                    self.assertTrue(outer_task_ref.startswith("task"))
                    self.assertTrue(slow_handler.started.wait(timeout=3.0))

                    read_res, read_env = _dispatch_model_call(
                        engine,
                        {"type": "read_task_output", "task_ref": outer_task_ref, "wait_seconds": 5},
                        profile_user_id="alice",
                        session_id="s_timeout",
                        now_ts=1712400001,
                        client_context=_desktop_client(),
                        selection=selection,
                    )
                    self.assertEqual(read_env.status, "error", read_res.followup_context)
                    self.assertIn("status=failed", read_res.followup_context)
                    self.assertIn("【capability_exec】脚本 timeout", read_res.followup_context)
                    self.assertIn("demo.slow_probe · start · accepted", read_res.followup_context)
                    self.assertIn("demo.slow_probe · cancel · cancelled", read_res.followup_context)
                    self.assertIn("host_job_cancelled", read_res.followup_context)
                    self.assertTrue(slow_handler.finished.wait(timeout=3.0))
                    self.assertTrue(slow_handler.observed_wait_budgets)
                    self.assertAlmostEqual(slow_handler.observed_wait_budgets[0], 60.0, places=3)
                    self.assertTrue(any(slow_handler.cancelled_flags))
            finally:
                engine.close()

    def test_external_cancellation_stops_running_script_and_child_task(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                slow_handler = _SlowReadonlyToolHandler(delay_seconds=3.0)
                cancelled = threading.Event()

                def _with_slow(*args, **kwargs):
                    handlers = dict(_real_build_adapter_tool_handlers(*args, **kwargs))
                    handlers[slow_handler.tool_type] = slow_handler
                    return handlers

                with patch(
                    "companion_v01.tools.exposure.resolution.build_adapter_tool_handlers",
                    side_effect=_with_slow,
                ):
                    selection = engine._resolve_capability_selection(
                        client_context=_desktop_client(),
                        profile_user_id="alice",
                        session_id="s_cancel",
                    )

                    def trigger_cancel() -> None:
                        if slow_handler.started.wait(timeout=5.0):
                            cancelled.set()

                    timer = threading.Thread(target=trigger_cancel, daemon=True)
                    timer.start()
                    handler = engine.tool_handlers["capability_exec"]
                    res = handler.execute(
                        call={
                            "type": "capability_exec",
                            "code": (
                                "const t = await tools.start('demo.slow_probe', { tag: 'c1' });\n"
                                "return await tools.wait(t, 5);"
                            ),
                        },
                        context=ToolExecutionContext(
                            profile_user_id="alice",
                            session_id="s_cancel",
                            character_pack_id="cecilia",
                            now_ts=1712400000,
                            visual_payload={},
                            client_mode="desktop_pet",
                            capability_selection=selection,
                            cancel_requested=cancelled.is_set,
                        ),
                    )
                    timer.join(timeout=2.0)
                    self.assertTrue(slow_handler.started.is_set())
                    body = res.capability_result.content
                    self.assertFalse(body["ok"])
                    self.assertEqual(body["status"], "cancelled")
                    self.assertTrue(slow_handler.finished.wait(timeout=3.0))
                    self.assertTrue(any(slow_handler.cancelled_flags))
            finally:
                engine.close()


if __name__ == "__main__":
    unittest.main()
