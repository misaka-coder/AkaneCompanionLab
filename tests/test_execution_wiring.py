from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from capcore import PermissionDecision

from companion_v01.tools.exposure.models import CapabilitySelection
from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.engine import AkaneMemoryEngine, PROMPT_CACHE_LAYOUT_VERSION
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.execution.runs.models import (
    ExecutionAvailability,
    ExecutionRunOwner,
    ExecRunStart,
)
from companion_v01.execution.runs.commands import execute_exec_run
from companion_v01.execution.runs.output import make_cursor, new_run_id
from companion_v01.execution.contracts import EXEC_STATUS_RUNNING
from companion_v01.capabilities.authorization.permissions import (
    manual_permission_request,
    resolve_permission_for_profile,
)
from companion_v01.capabilities.configuration.approval import (
    get_approval_policy_config,
    save_capability_approval_mode,
    save_capability_approval_modes,
)
from companion_v01.capabilities.configuration.storage import load_capability_config
from companion_v01.tools.assembly import build_builtin_tool_handlers
from companion_v01.tools.handlers.execution import (
    ExecCancelToolHandler,
    ExecRunToolHandler,
    ExecStatusToolHandler,
)
from companion_v01.tools.protocol.invocation import ToolInvocation
from companion_v01.tools.protocol.native import build_native_tool_decision_plan
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.contracts import ToolExecutionContext


def _context(
    *,
    profile_user_id: str = "alice",
    session_id: str = "s1",
    actor_stable_id: str = "",
    actor_profile_user_id: str = "",
) -> ToolExecutionContext:
    request_context = {}
    if actor_stable_id:
        request_context["actor_stable_id"] = actor_stable_id
    if actor_profile_user_id:
        request_context["actor_profile_user_id"] = actor_profile_user_id
    return ToolExecutionContext(
        profile_user_id=profile_user_id,
        session_id=session_id,
        now_ts=0,
        visual_payload={},
        client_mode="qq",
        request_context=request_context,
    )


def _python_command(code: str) -> str:
    if os.name == "nt":
        executable = str(sys.executable).replace("'", "''")
        script = str(code).replace("'", "''")
        return f"& '{executable}' -c '{script}'"
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def _sleep_command(seconds: int) -> str:
    return _python_command(f"import time; time.sleep({seconds})")


class ExecHandlerPermissionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base_dir = Path(self._tmp.name)
        self.workspace = self.base_dir / "workspace"
        self.workspace.mkdir()
        self.run_log_dir = self.base_dir / "runlogs"
        self.provider = TrustedLocalExecutor(
            workspace_root=self.workspace,
            run_log_dir=self.run_log_dir,
            provider_id="local",
        )
        from tests.test_execution_local import _shutdown_executor
        self.addCleanup(_shutdown_executor, self.provider)

    def _handler(self, *, config_base_dir=None, provider=None):
        return ExecRunToolHandler(
            execution_provider=provider if provider is not None else self.provider,
            config_base_dir=config_base_dir if config_base_dir is not None else self.base_dir,
        )

    def _set_policy(self, mode: str) -> None:
        result = save_capability_approval_modes(
            base_dir=self.base_dir,
            profile_user_id="alice",
            modes={"ops": mode, "extensions": mode},
        )
        self.assertTrue(result.get("ok"), result)

    def test_exec_run_asks_by_default(self) -> None:
        handler = self._handler()
        result = handler.execute(call={"type": "run_command", "command": "echo hi"}, context=_context())
        self.assertEqual(result.stream_events[0]["type"], "capability_approval_required")
        self.assertIn("[approval required", result.followup_context)
        self.assertEqual(result.state_updates["capability_execution"]["status"], "approval_required")

    def test_group_member_approval_explains_actor_scoped_host_permission(self) -> None:
        handler = self._handler()
        result = handler.execute(
            call={"type": "run_command", "command": "Get-ChildItem -Recurse"},
            context=_context(
                profile_user_id="qq_group_shared_20001",
                session_id="qq_group_shared_20001",
                actor_stable_id="qq:10003",
                actor_profile_user_id="qq_user_10003",
            ),
        )

        self.assertEqual(result.stream_events[0]["type"], "capability_approval_required")
        self.assertEqual(
            result.stream_events[0]["approvalReason"],
            "group_actor_host_execution_requires_confirmation",
        )
        self.assertIn("当前群成员没有自动执行宿主命令的授权", result.followup_context)
        self.assertIn("设备主人", result.followup_context)

    def test_exec_run_blocked_when_policy_disabled(self) -> None:
        handler = self._handler()
        denied = PermissionDecision(
            allowed=False,
            requires_user_decision=False,
            mode="disabled",
            reason="capability_disabled_by_policy",
        )
        with patch.object(handler, "_permission_decision", return_value=denied):
            result = handler.execute(call={"type": "run_command", "command": "echo hi"}, context=_context())
        self.assertEqual(result.stream_events[0]["type"], "capability_execution_result")
        self.assertEqual(result.stream_events[0]["status"], "blocked")
        self.assertIn("被当前能力策略阻止", result.followup_context)

    def test_exec_run_executes_under_trusted_auto_allow(self) -> None:
        self._set_policy("trusted_auto_allow")
        handler = self._handler()
        result = handler.execute(
            call={"type": "run_command", "command": "echo hi", "initial_wait_seconds": 3},
            context=_context(),
        )
        self.assertEqual(result.stream_events[0]["type"], "capability_execution_result")
        self.assertEqual(result.stream_events[0]["status"], "completed")
        self.assertIn("hi", result.followup_context)
        self.assertIn('"exit_code":0', result.followup_context)
        self.assertIsNotNone(result.followup_envelope)
        self.assertTrue(result.followup_envelope.producer_bounded)
        self.assertTrue(result.state_updates["capability_execution"]["run_id"].startswith("execrun_"))
        self.assertEqual(result.state_updates["capability_execution"]["output_ref"].startswith("runlog:"), True)
        self.assertEqual(
            Path(result.state_updates["capability_execution"]["effective_cwd"]),
            self.workspace.resolve(),
        )
        self.assertEqual(result.state_updates["capability_execution"]["workspace_id"], "")

    def test_exec_run_uses_same_run_id_for_durable_lifecycle_tracking(self) -> None:
        self._set_policy("trusted_auto_allow")
        observed = {}

        class JobRuntime:
            store = None
            @staticmethod
            def accepts(_context):
                return True

            @staticmethod
            def begin(**kwargs):
                observed["begin"] = kwargs
                return {"ok": True, "tracked": True}

            @staticmethod
            def observe_start(run_id, **kwargs):
                observed["start"] = {"run_id": run_id, **kwargs}
                return {"ok": True}

        handler = self._handler()
        handler.bind_job_runtime(JobRuntime())
        result = handler.execute(
            call={"type": "run_command", "command": "echo hi", "initial_wait_seconds": 3},
            context=_context(),
        )

        run_id = result.state_updates["capability_execution"]["run_id"]
        self.assertEqual(observed["begin"]["run_id"], run_id)
        self.assertEqual(observed["start"]["run_id"], run_id)
        self.assertEqual(observed["start"]["status"], "completed")

    def test_exec_run_schema_and_handler_do_not_apply_a_private_command_length_limit(self) -> None:
        self._set_policy("trusted_auto_allow")
        handler = self._handler()
        command = "echo " + ("x" * 9000)
        normalized = handler.normalize_call({"type": "run_command", "command": command})

        self.assertIsNotNone(normalized)
        self.assertEqual(normalized["command"], command)
        self.assertNotIn("maxLength", handler.tool_spec().input_schema["properties"]["command"])

        captured = {}

        class Provider:
            def availability(self):
                return ExecutionAvailability(enabled=True, status="ready")

            def run(self, **kwargs):
                captured.update(kwargs)
                return ExecRunStart(
                    status="completed",
                    run_id="execrun_" + "a" * 32,
                    exit_code=0,
                    stdout="ok",
                )

        mapped = execute_exec_run(
            Provider(),
            owner=ExecutionRunOwner(profile_user_id="alice", session_id="s1", provider_id="local"),
            command=command,
        )
        self.assertEqual(mapped.event_status, "completed")
        self.assertEqual(captured["command"], command)

    def test_exec_prompt_is_compact_and_defers_exact_versions_to_real_probes(self) -> None:
        spec = self._handler().tool_spec()

        schema_text = json.dumps(spec.input_schema, ensure_ascii=False)
        self.assertIn("command", spec.input_schema["properties"])
        self.assertNotIn("toolchain=", schema_text)
        self.assertNotIn("toolchain=", spec.description)
        self.assertNotIn("unavailable", schema_text)
        self.assertNotIn(str(self.base_dir), schema_text)
        self.assertLess(len(schema_text), 4000)

    def test_tool_context_keeps_one_execution_host_block(self) -> None:
        provider = SimpleNamespace(
            resolve_workdir=lambda _cwd: self.workspace,
            prompt_environment=lambda: {
                "platform": "linux",
                "command_shell": "/bin/sh",
                "preferred_script_shell": "/bin/bash",
                "toolchain": {"node": {"status": "unavailable", "version": ""}},
                "host_access": {
                    "filesystem": "host_user_permissions",
                    "absolute_cwd": "supported",
                },
                "dependency_storage": {"runtime": "host_path"},
            }
        )
        handler = ExecRunToolHandler(execution_provider=provider, config_base_dir=self.base_dir)
        selection = CapabilitySelection(
            light_hints=(),
            tool_names=("run_command",),
            module_names=(),
            resolved_handlers={"run_command": handler},
        )
        fake_engine = SimpleNamespace(
            _resolve_tool_handlers=lambda **_kwargs: {"run_command": handler},
            _build_execution_host_context=AkaneMemoryEngine._build_execution_host_context,
            _build_loadable_capability_catalog_projection=lambda **_kwargs: ("", [], {}),
        )
        fake_engine._build_tool_prompt_context_sections = AkaneMemoryEngine._build_tool_prompt_context_sections.__get__(
            fake_engine
        )

        prompt = AkaneMemoryEngine._build_tool_prompt_context(
            fake_engine,
            allow_tool_call=True,
            profile_user_id="alice",
            session_id="session-a",
            capability_selection=selection,
            include_capability_status=False,
        )

        for value in (prompt,):
            self.assertEqual(value.count("Execution environment:"), 1)
            self.assertEqual(value.count("默认工作目录（未指定 cwd 时使用）："), 1)
            self.assertIn("platform: linux", value)
            self.assertIn("shell: /bin/sh", value)
            self.assertNotIn("effective_cwd", value)
            self.assertNotIn("toolchain=", value)
            self.assertNotIn("node=unavailable", value)
            self.assertIn("Desktop tools operate on the bound device.", value)
            self.assertIn("Use configured credentials without exposing their values.", value)
            for removed in ("module maps", "AGENTS.md", "lockfiles", "GPU/WebGL",
                            "hardware acceleration", "preview processes", "cancel_task(task_ref)"):
                self.assertNotIn(removed, value)
            # Per-tool JSON instructions are gone; native schemas are the only
            # channel that describes a tool contract.
            self.assertNotIn("- run_command：", value)

    def test_execution_host_context_ignores_volatile_diagnostics_and_cache_layout_is_unchanged(self) -> None:
        stable = {
            "platform": "windows",
            "command_shell": "pwsh",
            "preferred_script_shell": "pwsh",
            "host_access": {"filesystem": "host_user_permissions", "absolute_cwd": "supported"},
            "dependency_storage": {"runtime": "host_path"},
        }
        first = SimpleNamespace(
            execution_provider=SimpleNamespace(
                prompt_environment=lambda: {
                    **stable,
                    "toolchain": {"node": {"version": "22.1.0"}},
                    "diagnostic_timestamp": 1,
                }
            )
        )
        second = SimpleNamespace(
            execution_provider=SimpleNamespace(
                prompt_environment=lambda: {
                    **stable,
                    "toolchain": {"node": {"version": "99.0.0"}},
                    "diagnostic_timestamp": 999,
                }
            )
        )

        self.assertEqual(
            AkaneMemoryEngine._build_execution_host_context(first),
            AkaneMemoryEngine._build_execution_host_context(second),
        )
        self.assertNotIn("22.1.0", AkaneMemoryEngine._build_execution_host_context(first))
        self.assertEqual(PROMPT_CACHE_LAYOUT_VERSION, "responses-unified-timeline-v3")

    def test_execution_host_context_discloses_only_configured_credential_references(self) -> None:
        handler = SimpleNamespace(
            execution_provider=SimpleNamespace(
                prompt_environment=lambda: {
                    "platform": "linux",
                    "command_shell": "/bin/sh",
                    "preferred_script_shell": "/bin/bash",
                    "host_access": {
                        "filesystem": "host_user_permissions",
                        "absolute_cwd": "supported",
                        "credential_env_refs": {
                            "GITHUB_TOKEN": "configured",
                            "OPTIONAL_TOKEN": "missing",
                        },
                    },
                    "dependency_storage": {"runtime": "host_path"},
                }
            )
        )

        context = AkaneMemoryEngine._build_execution_host_context(handler)

        self.assertIn("GITHUB_TOKEN=configured", context)
        self.assertIn("OPTIONAL_TOKEN=missing", context)
        self.assertNotIn("secret-value", context)

    def test_execution_host_context_appends_prompt_safe_current_working_directory(self) -> None:
        handler = SimpleNamespace(
            execution_provider=SimpleNamespace(
                prompt_environment=lambda: {
                    "platform": "linux",
                    "command_shell": "/bin/sh",
                    "preferred_script_shell": "/bin/bash",
                    "host_access": {"filesystem": "host_user_permissions", "absolute_cwd": "supported"},
                    "dependency_storage": {"runtime": "host_path"},
                }
            ),
            working_directory_context=lambda **_kwargs: {
                "working_directory": "/workspace/compiler-lab",
                "project": "Compiler Lab",
                "workspace_id": "proj_" + "a" * 32,
            },
        )

        sections = AkaneMemoryEngine._build_execution_host_context_sections(
            handler,
            profile_user_id="alice",
            session_id="session-a",
            client_mode="qq_text",
        )
        context = AkaneMemoryEngine._build_execution_host_context(
            handler,
            profile_user_id="alice",
            session_id="session-a",
            client_mode="qq_text",
        )

        self.assertEqual(sections["working_directory_prefix"], '默认工作目录（未指定 cwd 时使用）："/workspace/compiler-lab"')
        self.assertEqual(sections["execution_context"], "")
        self.assertIn('默认工作目录（未指定 cwd 时使用）："/workspace/compiler-lab"', context)
        self.assertNotIn("workspace_id:", context)
        self.assertNotIn("/var/lib", context)

    def test_execution_coordinates_without_project_service_use_the_real_provider_root(self) -> None:
        context = AkaneMemoryEngine._build_execution_host_context(
            self._handler(), profile_user_id="alice", session_id="session-a", client_mode="qq_text",
        )

        self.assertIn(f"默认工作目录（未指定 cwd 时使用）：{json.dumps(str(self.workspace))}", context)
        self.assertNotIn('project: "none"', context)
        self.assertNotIn("execution_root", context)

    def test_failed_project_lookup_does_not_advertise_a_different_working_directory(self) -> None:
        from companion_v01.project_workspaces.contracts import ProjectWorkspaceError

        class UnavailableProjectService:
            def scope_for(self, **_kwargs):
                raise ProjectWorkspaceError("group_actor_required")

        handler = ExecRunToolHandler(
            execution_provider=self.provider, project_workspace_service=UnavailableProjectService(),
        )
        with self.assertLogs("akane.engine", level="WARNING") as logs:
            context = AkaneMemoryEngine._build_execution_host_context(
                handler, profile_user_id="qq_group_shared_100", session_id="qq_group_shared_100",
                client_mode="qq_text",
            )

        self.assertIn("execution_coordinates: unavailable", context)
        self.assertIn("group_actor_required", logs.output[0])
        self.assertNotIn("working_directory:", context)
        self.assertNotIn('project: "none"', context)

    def test_failed_root_resolution_does_not_invent_execution_coordinates(self) -> None:
        with patch.object(self.provider, "resolve_workdir", side_effect=OSError("private-path-detail")):
            with self.assertLogs("akane.engine", level="WARNING") as logs:
                context = AkaneMemoryEngine._build_execution_host_context(
                    self._handler(), profile_user_id="alice", session_id="session-a",
                )

        self.assertIn("execution_coordinates: unavailable", context)
        self.assertNotIn("execution_root", context)
        self.assertNotIn("private-path-detail", context + "\n".join(logs.output))

    def test_internal_project_contract_bug_is_not_silently_rendered_as_no_project(self) -> None:
        class BrokenProjectService:
            def scope_for(self, **_kwargs):
                raise TypeError("incorrect_internal_call")

        handler = ExecRunToolHandler(
            execution_provider=self.provider, project_workspace_service=BrokenProjectService(),
        )
        with self.assertRaisesRegex(TypeError, "incorrect_internal_call"):
            AkaneMemoryEngine._build_execution_host_context(
                handler, profile_user_id="alice", session_id="session-a",
            )

    def test_execution_prompt_never_uses_the_diagnostic_environment_fallback(self) -> None:
        diagnostic = Mock(side_effect=AssertionError("slow version probes"))
        handler = self._handler(provider=SimpleNamespace(model_environment=diagnostic))

        with self.assertRaises(AttributeError):
            AkaneMemoryEngine._build_execution_host_context(handler)

        diagnostic.assert_not_called()
        self.assertEqual(AkaneMemoryEngine._build_execution_host_context(None), "")

    def test_exec_run_capability_override_does_not_unlock_other_high_risk_tools(self) -> None:
        saved = save_capability_approval_mode(
            base_dir=self.base_dir,
            profile_user_id="alice",
            capability_id="tool.run_command",
            mode="trusted_auto_allow",
        )
        self.assertTrue(saved.get("ok"), saved)
        policy = get_approval_policy_config(base_dir=self.base_dir, profile_user_id="alice")["approvalPolicy"]
        self.assertNotIn("defaultMode", policy)
        self.assertNotIn("capabilityModes", policy)

        exec_result = self._handler().execute(
            call={"type": "run_command", "command": "echo hi", "initial_wait_seconds": 3},
            context=_context(),
        )
        self.assertEqual(exec_result.stream_events[0]["status"], "completed")

        other_request = manual_permission_request(
            context=_context(),
            required=True,
            capability_id="another_high_risk_tool",
            display_name="Another high risk tool",
            risk="high",
            confirm="always",
            effects=("external_effect",),
            reason="test",
        )
        other_decision = resolve_permission_for_profile(
            other_request,
            base_dir=self.base_dir,
            profile_user_id="alice",
        )
        self.assertFalse(other_decision.allowed)
        self.assertTrue(other_decision.requires_user_decision)

    def test_family_policy_save_preserves_exact_override(self) -> None:
        save_capability_approval_mode(
            base_dir=self.base_dir,
            profile_user_id="alice",
            capability_id="run_command",
            mode="disabled",
        )
        saved = save_capability_approval_modes(
            base_dir=self.base_dir,
            profile_user_id="alice",
            modes={"ops": "trusted_auto_allow", "extensions": "trusted_auto_allow"},
        )
        self.assertTrue(saved.get("ok"), saved)
        stored = load_capability_config(base_dir=self.base_dir, profile_user_id="alice")["approvalPolicy"]
        self.assertEqual(stored["capabilityModes"]["run_command"], "disabled")

    def test_exec_run_unconfigured_provider_is_unavailable(self) -> None:
        handler = ExecRunToolHandler(execution_provider=None, config_base_dir=self.base_dir)
        result = handler.execute(call={"type": "run_command", "command": "echo hi"}, context=_context())
        self.assertEqual(result.stream_events[0]["status"], "unavailable")
        self.assertIn("capability_unavailable", result.followup_context)

    def test_exec_run_normalize_call(self) -> None:
        handler = self._handler()
        self.assertIsNotNone(handler.normalize_call({"type": "run_command", "command": "echo hi"}))
        self.assertEqual(
            handler.normalize_call({"type": "run_command", "cmd": "echo hi"}),
            {"type": "run_command", "command": "echo hi", "cwd": ""},
        )
        self.assertIsNone(
            handler.normalize_call({"type": "run_command", "command": "echo safe", "cmd": "echo different"})
        )
        self.assertIsNone(handler.normalize_call({"type": "run_command"}))
        self.assertIsNone(handler.normalize_call({"type": "other", "command": "echo hi"}))
        normalized = handler.normalize_call(
            {"type": "run_command", "command": "echo hi", "cwd": "sub", "timeout_seconds": 30, "initial_wait_seconds": 3}
        )
        self.assertEqual(normalized["timeout_seconds"], 30)
        self.assertEqual(normalized["initial_wait_seconds"], 3)
        for timeout in (0, 7200):
            normalized = handler.normalize_call({"type": "run_command", "command": "echo hi", "timeout_seconds": timeout})
            self.assertEqual(normalized["timeout_seconds"], timeout)
        for timeout in (-1, -0.5, True, "invalid", float("inf")):
            self.assertIsNone(handler.normalize_call({"type": "run_command", "command": "echo hi", "timeout_seconds": timeout}))

    def test_exec_prompt_does_not_confuse_cwd_contract_with_shell_file_access(self) -> None:
        spec = self._handler().tool_spec()
        schema_text = json.dumps(spec.input_schema, ensure_ascii=False)

        self.assertIn("真实宿主绝对目录", schema_text)
        self.assertIn("input_resources", schema_text)
        self.assertIn("output_globs", schema_text)
        self.assertIn("alias:project", schema_text)
        self.assertNotIn("TMPDIR", schema_text)

    def test_exec_status_and_cancel_are_owner_scoped_without_ask(self) -> None:
        status_handler = ExecStatusToolHandler(execution_provider=self.provider, config_base_dir=self.base_dir)
        cancel_handler = ExecCancelToolHandler(execution_provider=self.provider, config_base_dir=self.base_dir)
        unknown_run = "execrun_" + "0" * 32
        status_result = status_handler.execute(
            call={"type": "read_task_output", "run_id": unknown_run},
            context=_context(),
        )
        self.assertEqual(status_result.stream_events[0]["status"], "unknown")
        cancel_result = cancel_handler.execute(
            call={"type": "cancel_task", "run_id": unknown_run},
            context=_context(),
        )
        self.assertEqual(cancel_result.stream_events[0]["status"], "unknown")

    def test_group_exec_run_is_scoped_to_the_member_who_started_it(self) -> None:
        from companion_v01.execution.runs.models import ExecutionRunOwner

        group_session = "qq_group_shared_900010001"
        alice_owner = ExecutionRunOwner(
            profile_user_id="alice",
            session_id=f"{group_session}\x1fqq:10001",
            provider_id="local",
        )
        start = self.provider.run(
            owner=alice_owner,
            command=_python_command("print('owned')"),
            initial_wait_seconds=3,
        )
        self.assertEqual(start.status, "completed")
        status_handler = ExecStatusToolHandler(execution_provider=self.provider, config_base_dir=self.base_dir)

        other_member = status_handler.execute(
            call={"type": "read_task_output", "run_id": start.run_id},
            context=_context(session_id=group_session, actor_stable_id="qq:10002"),
        )
        same_member = status_handler.execute(
            call={"type": "read_task_output", "run_id": start.run_id},
            context=_context(session_id=group_session, actor_stable_id="qq:10001"),
        )

        self.assertEqual(other_member.stream_events[0]["status"], "unknown")
        self.assertEqual(same_member.stream_events[0]["status"], "completed")

    def test_exec_status_normalizes_bounded_wait(self) -> None:
        handler = ExecStatusToolHandler(execution_provider=self.provider, config_base_dir=self.base_dir)
        self.assertEqual(
            handler.normalize_call(
                {
                    "type": "read_task_output",
                    "run_id": "execrun_" + "0" * 32,
                    "cursor": "cursor",
                    "wait_seconds": 30,
                }
            ),
            {
                "type": "read_task_output",
                "task_ref": "execrun_" + "0" * 32,
                "cursor": "cursor",
                "wait_seconds": 30,
            },
        )
        self.assertIsNone(
            handler.normalize_call(
                {"type": "read_task_output", "run_id": "execrun_" + "0" * 32, "wait_seconds": "later"}
            )
        )

    def test_exec_status_continuation_reads_rest(self) -> None:
        from companion_v01.execution.runs.models import ExecutionRunOwner

        start = self.provider.run(
            owner=ExecutionRunOwner(profile_user_id="alice", session_id="s1", provider_id="local"),
            command=_python_command("import sys; sys.stdout.write('x' * 60000)"),
            initial_wait_seconds=3,
        )
        self.assertEqual(start.status, "completed")
        self.assertIsNotNone(start.next_cursor)
        handler = ExecStatusToolHandler(execution_provider=self.provider, config_base_dir=self.base_dir)
        result = handler.execute(
            call={"type": "read_task_output", "run_id": start.run_id, "cursor": start.next_cursor},
            context=_context(),
        )
        self.assertEqual(result.stream_events[0]["status"], "completed")
        self.assertIn("x", result.followup_context)
        self.assertTrue(len(result.followup_context) > 8000)


class ExecCatalogRegistrationTests(unittest.TestCase):
    def test_catalog_registers_complete_project_tool_surface_with_shared_service(self) -> None:
        from companion_v01.project_workspaces.service import ProjectWorkspaceService
        from companion_v01.store import MemoryStore

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            workspace = base / "workspace"
            workspace.mkdir()
            provider = TrustedLocalExecutor(workspace_root=workspace, run_log_dir=base / "runlogs")
            service = ProjectWorkspaceService(
                store=MemoryStore(base / "data"),
                execution_workspace_root=workspace,
            )
            handlers = build_builtin_tool_handlers(
                store=None,
                sticker_assets=None,
                capability_offer_source=None,
                capability_config_base_dir=None,
                memory_timeline_service=None,
                context_libraries=None,
                attachment_service=None,
                image_material_resolver=None,
                workspace_file_service=None,
                attachment_ingest_service=None,
                generated_file_service=None,
                retrieve_fn=None,
                execution_provider=provider,
                project_workspace_service=service,
            )

            self.assertEqual(
                [name for name in handlers if name in {"manage_project_workspace", "project_inspect", "write_file", "apply_patch"}],
                ["manage_project_workspace", "project_inspect", "write_file", "apply_patch"],
            )
            self.assertTrue(handlers["project_inspect"].tool_metadata().is_read_only)
            self.assertIs(handlers["project_inspect"].service, service)
            self.assertIs(handlers["apply_patch"].service, service)

    def test_catalog_registers_exec_handlers_when_provider_supplied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir()
            capability_config_base_dir = Path(tmp) / "users_data"
            provider = TrustedLocalExecutor(workspace_root=workspace, run_log_dir=Path(tmp) / "runlogs")
            handlers = build_builtin_tool_handlers(
                store=None,
                sticker_assets=None,
                capability_offer_source=None,
                capability_config_base_dir=capability_config_base_dir,
                memory_timeline_service=None,
                context_libraries=None,
                attachment_service=None,
                image_material_resolver=None,
                workspace_file_service=None,
                attachment_ingest_service=None,
                generated_file_service=None,
                retrieve_fn=None,
                execution_provider=provider,
            )
            self.assertIn("run_command", handlers)
            self.assertIn("read_task_output", handlers)
            self.assertIn("cancel_task", handlers)
            self.assertIn("write_command_input", handlers)
            self.assertFalse(handlers["write_command_input"].tool_metadata().is_read_only)
            self.assertEqual(handlers["write_command_input"].tool_spec().capability_id, "write_command_input")
            self.assertEqual(handlers["run_command"].capability_status()["status"], "ready")
            self.assertEqual(handlers["open_browser"].capability_status()["status"], "unavailable")
            self.assertEqual(handlers["run_command"].tool_metadata().family, "execution")
            self.assertEqual(handlers["run_command"].tool_metadata().risk, "high")
            self.assertTrue(handlers["run_command"].tool_metadata().requires_confirmation)
            self.assertTrue(handlers["read_task_output"].tool_metadata().is_read_only)
            self.assertFalse(handlers["cancel_task"].tool_metadata().is_read_only)
            self.assertTrue(handlers["run_command"].policy_accepted_native_tool)
            self.assertTrue(handlers["read_task_output"].policy_accepted_native_tool)
            self.assertTrue(handlers["cancel_task"].policy_accepted_native_tool)
            self.assertEqual(handlers["browser_page"].config_base_dir, capability_config_base_dir)

    def test_catalog_omits_exec_handlers_without_provider(self) -> None:
        handlers = build_builtin_tool_handlers(
            store=None,
            sticker_assets=None,
            capability_offer_source=None,
            capability_config_base_dir=None,
            memory_timeline_service=None,
            context_libraries=None,
            attachment_service=None,
            image_material_resolver=None,
            workspace_file_service=None,
            attachment_ingest_service=None,
            generated_file_service=None,
            retrieve_fn=None,
        )
        self.assertNotIn("run_command", handlers)
        self.assertNotIn("read_task_output", handlers)
        self.assertNotIn("cancel_task", handlers)
        self.assertNotIn("write_command_input", handlers)

    def test_exec_handlers_are_advertised_through_the_native_schema(self) -> None:
        handlers = {
            "run_command": ExecRunToolHandler(execution_provider=object()),
            "read_task_output": ExecStatusToolHandler(execution_provider=object()),
            "cancel_task": ExecCancelToolHandler(execution_provider=object()),
        }
        with patch('config.ENABLE_NATIVE_TOOL_DECISION', True):
            plan = build_native_tool_decision_plan(
                handlers,
                allow_tool_call=True,
                provider_supports_native_tools=True,
                allowed_tool_names=handlers,
            )

        self.assertEqual(plan.status, "enabled")
        schemas = {item["function"]["name"]: item["function"] for item in plan.tools}
        self.assertEqual(set(schemas), set(handlers))
        self.assertEqual(schemas["run_command"]["parameters"]["required"], ["command"])
        self.assertIn("不是 cmd", schemas["run_command"]["parameters"]["properties"]["command"]["description"])


class ExecDispatchEnvelopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base_dir = Path(self._tmp.name)
        self.workspace = self.base_dir / "workspace"
        self.workspace.mkdir()
        self.run_log_dir = self.base_dir / "runlogs"
        self.provider = TrustedLocalExecutor(
            workspace_root=self.workspace,
            run_log_dir=self.run_log_dir,
            provider_id="local",
        )
        from tests.test_execution_local import _shutdown_executor
        self.addCleanup(_shutdown_executor, self.provider)
        save_capability_approval_modes(
            base_dir=self.base_dir,
            profile_user_id="alice",
            modes={"ops": "trusted_auto_allow", "extensions": "trusted_auto_allow"},
        )
        self.handlers = {
            "run_command": ExecRunToolHandler(execution_provider=self.provider, config_base_dir=self.base_dir),
            "read_task_output": ExecStatusToolHandler(execution_provider=self.provider, config_base_dir=self.base_dir),
            "cancel_task": ExecCancelToolHandler(execution_provider=self.provider, config_base_dir=self.base_dir),
        }
        self.engine = SimpleNamespace(
            _resolve_tool_handlers=lambda **kw: self.handlers,
            executor_broker=ExecutorBroker(None),
        )
        self.selection = CapabilitySelection(
            light_hints=(),
            tool_names=("run_command", "read_task_output", "cancel_task"),
            module_names=("exec",),
            schema_tool_names=("run_command", "read_task_output", "cancel_task"),
        )

    def _invocation(self, name: str, arguments: dict) -> ToolInvocation:
        return ToolInvocation(
            name=name,
            arguments=arguments,
            source="native_openai",
            id="inv_1",
            capability_selection=self.selection,
        )

    def _dispatch(self, invocation: ToolInvocation):
        return execute_tool_invocation(
            self.engine,
            invocation=invocation,
            profile_user_id="alice",
            session_id="s1",
            character_pack_id="",
            visual_payload={},
            now_ts=0,
        )

    def test_envelope_ok_for_completed_command(self) -> None:
        result, envelope = self._dispatch(self._invocation("run_command", {"command": "echo hi", "initial_wait_seconds": 3}))
        self.assertEqual(envelope.status, "ok")
        self.assertEqual(result.stream_events[0]["status"], "completed")
        self.assertIn("run_id", envelope.data["state_updates"]["capability_execution"])

    def test_exec_input_uses_normal_dispatch_and_owner_scope(self) -> None:
        from dataclasses import replace
        from companion_v01.execution.runs.models import ExecutionRunOwner
        from companion_v01.execution.runs.commands import execute_exec_status
        from companion_v01.tools.handlers.execution import ExecInputToolHandler
        self.handlers["write_command_input"] = ExecInputToolHandler(execution_provider=self.provider, config_base_dir=self.base_dir)
        self.selection = replace(self.selection, tool_names=(*self.selection.tool_names, "write_command_input"),
                                 schema_tool_names=(*self.selection.schema_tool_names, "write_command_input"))
        owner = ExecutionRunOwner("alice", "s1", "local")
        started = self.provider.run(owner=owner, command=_python_command("print(input(),flush=True)"), interactive=True,
                                    initial_wait_seconds=3, timeout_seconds=15)
        try:
            result, envelope = self._dispatch(self._invocation("write_command_input", {"run_id":started.run_id, "action":"write",
                "sequence":1, "text":"through-dispatch\n", "close":True}))
            self.assertEqual(envelope.status, "ok", envelope.model_feedback)
            status = execute_exec_status(self.provider, owner=owner, run_id=started.run_id, wait_seconds=5)
            self.assertEqual(status.event_status, "completed", status.model_feedback)
            self.assertIn("through-dispatch", status.model_feedback)
        finally:
            self.provider.cancel(owner=owner, run_id=started.run_id)

    def test_envelope_preserves_bounded_output_continuation(self) -> None:
        result, envelope = self._dispatch(
            self._invocation(
                "run_command",
                {
                    "command": _python_command("import sys; sys.stdout.write('x' * 60000)"),
                    "initial_wait_seconds": 3,
                },
            )
        )
        self.assertIsNotNone(result.followup_envelope)
        self.assertEqual(envelope.status, "ok")
        followup = envelope.data["followup"]
        self.assertTrue(followup["producer_bounded"])
        self.assertFalse(followup["complete"])
        self.assertEqual(followup["continuation"]["type"], "read_task_output")
        self.assertTrue(followup["continuation"]["cursor"])

    def test_running_continuation_does_not_force_polling_wait(self) -> None:
        class RunningProvider:
            provider_id = "local"

            def availability(self):
                return ExecutionAvailability(enabled=True, status="ready")

            def run(self, **kwargs):
                del kwargs
                run_id = new_run_id()
                return ExecRunStart(
                    status=EXEC_STATUS_RUNNING,
                    run_id=run_id,
                    next_cursor=make_cursor(run_id, 0),
                )

        self.handlers["run_command"] = ExecRunToolHandler(
            execution_provider=RunningProvider(),
            config_base_dir=self.base_dir,
        )
        result, envelope = self._dispatch(
            self._invocation("run_command", {"command": "long task", "initial_wait_seconds": 1})
        )
        self.assertEqual(result.stream_events[0]["status"], "running")
        continuation = envelope.data["followup"]["continuation"]
        self.assertEqual(continuation["type"], "read_task_output")
        self.assertTrue(continuation["task_ref"])
        self.assertTrue(continuation["cursor"])
        # Completion is pushed automatically; explicit waiting is the caller's
        # choice, not a hidden 60-second instruction in a running receipt.
        self.assertNotIn("wait_seconds", continuation)

    def test_envelope_error_for_failed_command(self) -> None:
        result, envelope = self._dispatch(self._invocation("run_command", {"command": "exit 2", "initial_wait_seconds": 3}))
        self.assertEqual(envelope.status, "error")
        self.assertEqual(result.stream_events[0]["status"], "failed")

    def test_envelope_ask_for_approval_required(self) -> None:
        save_capability_approval_modes(
            base_dir=self.base_dir,
            profile_user_id="alice",
            modes={"ops": "ask_each_time", "extensions": "ask_each_time"},
        )
        result, envelope = self._dispatch(self._invocation("run_command", {"command": "echo hi", "initial_wait_seconds": 1}))
        self.assertEqual(envelope.status, "ask")
        self.assertEqual(result.stream_events[0]["type"], "capability_approval_required")

    def test_envelope_error_for_unknown_status_query(self) -> None:
        result, envelope = self._dispatch(
            self._invocation("read_task_output", {"run_id": "execrun_" + "0" * 32})
        )
        self.assertEqual(envelope.status, "error")
        self.assertEqual(result.stream_events[0]["status"], "unknown")


class ExecTraceStatusTests(unittest.TestCase):
    def test_approval_required_is_not_recorded_as_success(self) -> None:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        pending = SimpleNamespace(
            followup_context="能力需要主人批准。",
            stream_events=[{"type": "capability_approval_required"}],
        )
        self.assertEqual(engine._tool_result_trace_status(pending), "approval_required")

    def test_running_execution_result_is_not_recorded_as_tool_error(self) -> None:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        running = SimpleNamespace(
            followup_context="命令仍在执行中，请稍后查询。",
            stream_events=[{"type": "capability_execution_result", "status": "running"}],
        )
        self.assertFalse(engine._tool_result_is_error(running))
        self.assertEqual(engine._tool_result_trace_status(running), "accepted")

    def test_confirmed_cancel_is_not_overwritten_to_error(self) -> None:
        from companion_v01.tools.results.envelopes import _final_exec_envelope

        result = SimpleNamespace(
            tool_type="cancel_task",
            capability_result=None,
            followup_context="执行器已确认命令停止。",
            followup_envelope=None,
            state_updates={},
            stream_events=[
                {
                    "type": "capability_execution_result",
                    "tool_type": "cancel_task",
                    "status": "cancelled",
                }
            ],
        )
        envelope = _final_exec_envelope(
            invocation=ToolInvocation(
                name="cancel_task",
                arguments={"run_id": "execrun_" + "0" * 32},
                source="native_openai",
                id="cancel_1",
            ),
            result=result,
        )
        self.assertEqual(envelope.status, "ok")

    def test_satellite_execution_unknown_keeps_real_state_in_trace_status(self) -> None:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        result = SimpleNamespace(
            tool_type="system_media_control",
            followup_context="已向用户绑定电脑发送指令，但结果未确认。",
            stream_events=[
                {
                    "type": "capability_execution_result",
                    "tool_type": "system_media_control",
                    "status": "execution_unknown",
                    "reason": "media_state_not_confirmed",
                }
            ],
        )
        self.assertTrue(engine._tool_result_is_error(result))
        self.assertEqual(engine._tool_result_trace_status(result), "execution_unknown")


if __name__ == "__main__":
    unittest.main()
