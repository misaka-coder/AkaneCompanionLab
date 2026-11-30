"""Persistent public aliases exercise real task, owner and output authorities."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.jobs.processes import HostExecutionJobRuntime
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.handlers.execution import ExecRunToolHandler, ExecStatusToolHandler, ExecInputToolHandler, ExecCancelToolHandler
from companion_v01.tools.protocol.invocation import ToolInvocation, NATIVE_OPENAI
from companion_v01.tools.protocol.references import (
    reference_scope, task_reference, resolve_task_reference, page_reference, resolve_page_reference,
)
from tests.test_execution_local import _python_command, _shutdown_executor
from tests.test_host_tool_jobs import _Engine, _Handler


class ToolReferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = HostJobStore(self.root / "jobs.db")
        self.context = ToolExecutionContext("alice", "s1", 0, {}, client_mode="qq_text", character_pack_id="c")

    def test_concurrent_allocation_reopen_and_sequence(self):
        scope = reference_scope(self.context)
        def allocate(index):
            return self.store.tool_reference(scope=scope, kind="cmd", target=f"original-{index % 12}")
        with ThreadPoolExecutor(max_workers=8) as pool:
            refs = list(pool.map(allocate, range(96)))
        self.assertEqual(set(refs), {f"cmd{i}" for i in range(1, 13)})
        self.assertTrue(all(refs[i] == refs[i % 12] for i in range(96)))
        restarted = HostJobStore(self.root / "jobs.db")
        self.assertEqual(restarted.tool_reference(scope=scope, kind="cmd", target="original-0"), refs[0])
        self.assertEqual(restarted.tool_reference(scope=scope, kind="cmd", target="later"), "cmd13")
        self.assertIsNone(restarted.resolve_tool_reference(scope=scope, kind="cmd", reference="cmd" + "9" * 400))

    def test_existing_reference_is_readable_while_unrelated_writer_holds_wal(self):
        scope = reference_scope(self.context)
        options = dict(scope=scope, kind="goal")
        self.assertEqual(self.store.tool_reference(**options, target="existing"), "goal1")
        connect = self.store._connect

        @contextmanager
        def fail_fast_connect():
            with connect() as connection:
                connection.execute("PRAGMA busy_timeout=0")
                yield connection

        with connect() as writer:
            writer.execute("BEGIN IMMEDIATE")
            with patch.object(self.store, "_connect", fail_fast_connect):
                self.assertEqual(self.store.tool_reference(**options, target="existing"), "goal1")
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    self.store.tool_reference(**options, target="new")

        self.assertEqual(self.store.tool_reference(**options, target="new"), "goal2")

    def test_actor_agent_character_channel_and_task_are_separate(self):
        context = replace(self.context, session_id="qq_group_shared_87", request_context={"actor_stable_id": "qq:1"})
        self.assertEqual(task_reference(self.store, context, "execrun_" + "a" * 32), "cmd1")
        agent = AgentSessionScope("agent-a", "coding", "alice", context.session_id, "c")
        from companion_v01.tools.contracts import TaskExecutionScope
        for other in (replace(context, request_context={"actor_stable_id": "qq:2"}),
                      replace(context, agent_session=agent), replace(context, character_pack_id="other"),
                      replace(context, client_mode="desktop_pet"),
                      replace(context, execution_scope=TaskExecutionScope(".", "isolated-task"))):
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, "task_reference_unknown"):
                resolve_task_reference(self.store, other, "cmd1")
        self.assertEqual(resolve_task_reference(self.store, context, "cmd1"), "execrun_" + "a" * 32)

    def test_page_is_bound_to_source_and_tool_and_old_cursors_still_work(self):
        public = page_reference(self.store, self.context, tool="read_task_output", target="real-command", cursor="original:42")
        self.assertEqual(public, "page1")
        self.assertEqual(resolve_page_reference(self.store, self.context, tool="read_task_output", target="real-command", cursor=public), "original:42")
        for tool, target in (("project_inspect", "real-command"), ("read_task_output", "other")):
            with self.assertRaisesRegex(ValueError, "page_reference_mismatch"):
                resolve_page_reference(self.store, self.context, tool=tool, target=target, cursor=public)
        self.assertEqual(resolve_page_reference(self.store, self.context, tool="read_task_output", target="real-command", cursor="original:42"), "original:42")

    def command_handlers(self):
        provider = TrustedLocalExecutor(workspace_root=self.root, run_log_dir=self.root / "logs")
        self.addCleanup(_shutdown_executor, provider)
        runtime = HostExecutionJobRuntime(store=self.store, conversation_ref_issuer=lambda _: "isolated")
        self.addCleanup(runtime.close)
        runtime.bind_provider(provider)
        handlers = {cls.tool_type: cls(execution_provider=provider) for cls in
                    (ExecRunToolHandler, ExecStatusToolHandler, ExecInputToolHandler, ExecCancelToolHandler)}
        for handler in handlers.values():
            handler.bind_job_runtime(runtime)
        return provider, runtime, handlers

    def test_real_command_short_range_page_and_restart_do_not_rerun(self):
        provider, runtime, handlers = self.command_handlers()
        run = handlers["run_command"]
        command = _python_command("from pathlib import Path; Path('executed').write_text('once'); print('\\n'.join('row-%d'%i for i in range(1000)))")
        result = run._execute_command(provider, {"command": command, "initial_wait_seconds": 5}, self.context)
        facts = json.loads(result.followup_context.splitlines()[0])
        self.assertEqual(facts["task_ref"], "cmd1")
        run_id = result.state_updates["capability_execution"]["run_id"]
        self.assertNotIn(run_id, result.followup_context)
        runtime.store = HostJobStore(self.root / "jobs.db")
        handlers["read_task_output"].bind_job_runtime(runtime)
        query = handlers["read_task_output"]
        page = query.execute(call={"task_ref": "cmd1", "output_view": "range", "start_line": 500, "line_count": 3}, context=self.context)
        self.assertIn("500 | row-499", page.followup_context)
        cursor = page.followup_envelope.continuation["cursor"]
        self.assertTrue(cursor.startswith("page"))
        continued = query.execute(call={"task_ref": "cmd1", "cursor": cursor}, context=self.context)
        self.assertIn("row-502", continued.followup_context)
        self.assertEqual((self.root / "executed").read_text(), "once")
        self.assertEqual(len(provider.store._runs), 1)
        unknown = query.execute(call={"task_ref": "cmd999"}, context=self.context)
        self.assertEqual(unknown.state_updates["capability_execution"]["reason"], "task_reference_unknown")

    def test_input_alias_resolves_before_authorization_and_sequence_dedup(self):
        from capcore import PermissionDecision
        provider, runtime, handlers = self.command_handlers()
        run = provider.run(owner=handlers["run_command"]._owner(self.context), command=_python_command("import sys; print(sys.stdin.read())"),
            interactive=True, initial_wait_seconds=0, timeout_seconds=15)
        reference = task_reference(self.store, self.context, run.run_id)
        handler = handlers["write_command_input"]
        handler._permission_decision = Mock(return_value=PermissionDecision(True, False, "trusted_auto_allow", "test_fixture"))
        call = handler.normalize_call({"type": handler.tool_type, "task_ref": reference,
                                       "action": "write", "sequence": 1, "text": "hello\n", "close": True})
        first = handler.execute(call=call, context=self.context)
        again = handler.execute(call=call, context=self.context)
        self.assertEqual(first.state_updates["capability_execution"]["task_ref"], reference)
        self.assertEqual(again.state_updates["capability_execution"]["sequence"], 1)
        canonical = {**call, "run_id": run.run_id}
        self.assertEqual(handler._fingerprint(canonical), handler._fingerprint({**canonical, "task_ref": "different-display"}))
        self.assertEqual(handler._permission_decision.call_args.args[1]["run_id"], run.run_id)

    def test_dispatch_resolves_short_control_before_generic_jobs(self):
        provider, _, handlers = self.command_handlers()
        captured = []
        engine = SimpleNamespace(tool_handlers=handlers, job_store=self.store,
            host_tool_jobs=SimpleNamespace(task_control=lambda **kw: captured.append(kw["call"]) or None, accepts=lambda **_: False))
        run = provider.run(owner=handlers["run_command"]._owner(self.context), command=_python_command("print('ok')"), initial_wait_seconds=5)
        task_reference(self.store, self.context, run.run_id)
        invocation = ToolInvocation("read_task_output", {"task_ref": "cmd1", "output_view": "tail"}, source=NATIVE_OPENAI, id="native-call-1")
        result, envelope = execute_tool_invocation(engine, invocation=invocation, profile_user_id="alice", session_id="s1",
            character_pack_id="c", visual_payload={}, now_ts=0)
        # A real request supplies its client channel, as part of reference ownership.
        self.assertEqual(result.state_updates["capability_execution"]["reason"], "task_reference_unknown")
        self.assertEqual(envelope.invocation_id, "native-call-1")
        self.assertFalse(captured)
        from companion_v01.channels.protocol import ClientMode
        result, _ = execute_tool_invocation(engine, invocation=invocation, profile_user_id="alice", session_id="s1",
            character_pack_id="c", visual_payload={}, now_ts=0, client_context=SimpleNamespace(effective_mode=ClientMode.QQ_TEXT))
        self.assertEqual(captured[0]["run_id"], run.run_id)
        self.assertIn("ok", result.followup_context)
        self.assertEqual(invocation.id, "native-call-1")
        self.assertEqual(invocation.arguments["task_ref"], "cmd1")

    def test_generic_accepted_query_page_cancel_and_scope(self):
        release = threading.Event()
        self.addCleanup(release.set)
        handler = _Handler(started=threading.Event(), release=release)
        runner = BackgroundTaskRunner({"host-jobs": 1})
        self.addCleanup(runner.close)
        runtime = HostToolJobRuntime(engine=_Engine(handler), store=self.store, background_tasks=runner,
            conversation_ref_issuer=lambda _: "isolated", terminal_callback=lambda _: True)
        accepted = runtime.invoke(handler=handler, capability_id=handler.tool_type, invocation_id="native-42",
            call={"type": handler.tool_type}, context=self.context, background=True,
            dispatch=lambda context, call, handler: handler.execute(call=call, context=context))
        self.assertIn("task_ref=task1", accepted.followup_context)
        running = runtime.task_control(tool_type="read_task_output", call={"task_ref": "task1"}, context=self.context)
        self.assertIn("task_ref=task1", running.followup_context)
        stopped = runtime.task_control(tool_type="cancel_task", call={"task_ref": "task1"}, context=self.context)
        self.assertIn("task_ref=task1", stopped.followup_context)
        release.set()
        self.assertTrue(runner.wait_idle(lane="host-jobs", timeout=4))


class MemoryReferenceTests(unittest.TestCase):
    def test_record_card_expand_and_reopen_preserve_original_source_and_native_id(self):
        from tests import test_tool_completion_restart as fixtures
        from companion_v01.tools.contracts import ToolExecutionResult
        from companion_v01.tools.handlers.memory import OpenMemoryToolHandler
        from companion_v01.memcore_integration.retrieval.navigation import MemcoreTimelineToolService
        fixture = fixtures.ToolCompletionRestartTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        engine = fixture.build_engine()
        fixture.manager.reference_store = fixture.store
        native_id = "provider-native-call-id-must-stay-exact"
        call = {"type": "run_command", "command": "test", "_tool_invocation_id": native_id, "_tool_source": "native_openai"}
        ids, error = engine._record_memcore_tool_batch(items=[(call, ToolExecutionResult(tool_type="run_command"), "first line\nactual output")],
            **fixture.scope, now_ts=101, current_user_source_id=fixture.source_id, memcore_turn_id=fixture.turn_id, recorded_tool_call_ids=set())
        self.assertIsNone(error)
        self.assertEqual(len(ids), 2)
        system = fixture.manager._get_system(**fixture.scope)
        action, result = [fixture.manager._store.get_entry(namespace=system.namespace, source_id=source) for source in ids]
        self.assertEqual(action.correlation_id, native_id)
        self.assertEqual(result.correlation_id, native_id)
        compact = system.renderer_registry.render_detail(result, timezone=system.timezone, detail="compact").text
        facts = json.loads(compact.splitlines()[0])
        self.assertEqual((facts["memory_ref"], facts["related_ref"]), ("mem2", "mem1"))
        self.assertNotIn(ids[1], compact)
        self.assertNotIn(native_id, compact)
        self.assertIn("first line", compact)
        handler = OpenMemoryToolHandler(timeline_service=MemcoreTimelineToolService(memcore_manager=fixture.manager))
        handler.reference_store = HostJobStore(fixture.root / "jobs.db")
        opened = handler.execute(call={"type": "open_memory", "memory_id": "mem2", "view": "content", "detail": "full"}, context=fixture.context)
        self.assertIn("actual output", opened.followup_context)
        self.assertEqual(opened.state_updates["open_memory"]["memory_id"], ids[1])
        wrong_namespace = handler.execute(call={"type": "open_memory", "memory_id": "mem2", "view": "content", "detail": "full"},
            context=replace(fixture.context, character_pack_id="different"))
        self.assertEqual(wrong_namespace.followup_envelope.diagnostics["reason"], "memory_reference_unknown")
        # Existing canonical rows keep their original compact rendering, even
        # in a registry that also supports the new renderer identity.
        old = replace(result, renderer_id="canonical", renderer_version=1)
        old_compact = system.renderer_registry.render_detail(old, timezone=system.timezone, detail="compact").text
        self.assertIn(ids[1], old_compact)
        failed_call = {**call, "_tool_invocation_id": "another-native-call"}
        failed_result = ToolExecutionResult(tool_type="run_command", stream_events=[{
            "type": "capability_execution_result", "status": "failed", "reason": "actual_exit_failure"}])
        sources, error = engine._record_memcore_tool_batch(items=[(failed_call, failed_result, "All tests passed (text only)")],
            **fixture.scope, now_ts=102, current_user_source_id=fixture.source_id, memcore_turn_id=fixture.turn_id, recorded_tool_call_ids=set())
        self.assertIsNone(error)
        failed_entry = fixture.manager._store.get_entry(namespace=system.namespace, source_id=sources[1])
        failed_card = system.renderer_registry.render_detail(failed_entry, timezone=system.timezone, detail="compact").text
        self.assertEqual(json.loads(failed_card.splitlines()[0])["status"], "failed")
        self.assertIn("All tests passed", failed_card)
        self.assertNotIn("conclusion", json.loads(failed_card.splitlines()[0]))

    def test_shared_private_alias_allocates_in_actual_memory_namespace(self):
        from tests import test_tool_completion_restart as fixtures
        from companion_v01.conversation.private.scope import _CURRENT, PrivateTurnScope
        from companion_v01.tools.protocol.references import memory_reference_scope
        fixture = fixtures.ToolCompletionRestartTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.manager.reference_store = fixture.store
        private = PrivateTurnScope(SimpleNamespace(manager=fixture.manager), fixture.owner.profile_user_id,
            fixture.owner.session_id, "fixture", "desktop", True)
        token = _CURRENT.set(private)
        try:
            opened = fixture.manager.begin_input_turn({"source_id": "shared-input", "content": "shared", "timestamp": 200}, **fixture.scope)
            recorded = fixture.manager.record_tool_batch(turn_id=opened["turn_id"], exchanges=[{
                "tool_name": "run_command", "tool_call_id": "native-unchanged", "tool_input": {"command": "test"},
                "result": "shared result", "source_id_prefix": "shared-trace"}], **fixture.scope)
            self.assertTrue(recorded["ok"], recorded)
        finally:
            _CURRENT.reset(token)
        canonical = memory_reference_scope(profile_user_id="master", session_id="master", character_pack_id="fixture")
        physical = memory_reference_scope(**fixture.scope)
        self.assertEqual(fixture.store.resolve_tool_reference(scope=canonical, kind="mem", reference="mem2"), "shared-trace:tool_result")
        self.assertIsNone(fixture.store.resolve_tool_reference(scope=physical, kind="mem", reference="mem2"))


if __name__ == "__main__":
    unittest.main()
