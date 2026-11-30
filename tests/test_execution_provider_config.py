from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import config

from companion_v01.tools.exposure.registry import CapabilityRegistry
from companion_v01.tools.exposure.models import CapabilitySnapshot
from companion_v01.tools.exposure.offers import ServerLocalOfferIndex
from companion_v01.channels.protocol import ClientMode
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.capabilities.configuration.approval import save_capability_approval_mode
from companion_v01.tools.protocol.schema import build_openai_native_tool_specs
from companion_v01.tools.handlers.execution import (
    ExecCancelToolHandler,
    ExecRunToolHandler,
    ExecStatusToolHandler,
)
from companion_v01.tools.exposure.resolution import build_capability_snapshot


def _desktop_snapshot(*, execution_enabled: bool) -> CapabilitySnapshot:
    return CapabilitySnapshot(client_mode=ClientMode.DESKTOP_PET, execution_enabled=execution_enabled)


def _qq_snapshot(*, execution_enabled: bool, execution_qq_enabled: bool = False) -> CapabilitySnapshot:
    return CapabilitySnapshot(
        client_mode=ClientMode.QQ_TEXT,
        execution_enabled=execution_enabled,
        execution_qq_enabled=execution_qq_enabled,
    )


class ExecCapabilityModuleTests(unittest.TestCase):
    def test_runtime_config_exports_qq_execution_gate(self) -> None:
        self.assertTrue(hasattr(config, "EXECUTION_QQ_ENABLED"))
        self.assertEqual(config.EXECUTION_QQ_ENABLED, config.settings.EXECUTION_QQ_ENABLED)

    def test_real_snapshot_requires_explicit_per_conversation_qq_permission(self) -> None:
        class _Store:
            @staticmethod
            def list_attachment_inbox_items(**_kwargs):
                return []

            @staticmethod
            def list_generated_files(**_kwargs):
                return []

        with tempfile.TemporaryDirectory() as tmp:
            engine = SimpleNamespace(
                store=_Store(),
                execution_provider=object(),
                tool_handlers={},
                capability_config_base_dir=Path(tmp),
            )
            context = SimpleNamespace(effective_mode=ClientMode.QQ_TEXT)
            save_capability_approval_mode(
                base_dir=Path(tmp),
                profile_user_id="master",
                capability_id="run_command",
                mode="trusted_auto_allow",
            )
            save_capability_approval_mode(
                base_dir=Path(tmp),
                profile_user_id="qq_123",
                capability_id="ops",
                mode="disabled",
            )
            save_capability_approval_mode(
                base_dir=Path(tmp),
                profile_user_id="qq_group_shared_456",
                capability_id="run_command",
                mode="ask_each_time",
            )
            with patch("companion_v01.tools.exposure.resolution._host_config.EXECUTION_QQ_ENABLED", True):
                master = build_capability_snapshot(
                    engine,
                    client_context=context,
                    profile_user_id="master",
                    session_id="master-session",
                )
                ordinary = build_capability_snapshot(
                    engine,
                    client_context=context,
                    profile_user_id="qq_pri_123",
                    session_id="ordinary-session",
                    authorization_profile_user_id="qq_123",
                )
                group = build_capability_snapshot(
                    engine,
                    client_context=context,
                    profile_user_id="qq_group_shared_456",
                    session_id="group-session",
                )
                group_as_master = build_capability_snapshot(
                    engine,
                    client_context=context,
                    profile_user_id="qq_group_shared_456",
                    session_id="group-session",
                    authorization_profile_user_id="master",
                )
                group_as_ordinary = build_capability_snapshot(
                    engine,
                    client_context=context,
                    profile_user_id="qq_group_shared_456",
                    session_id="group-session",
                    authorization_profile_user_id="qq_123",
                )
            self.assertTrue(master.execution_qq_enabled)
            self.assertFalse(ordinary.execution_qq_enabled)
            self.assertTrue(group.execution_qq_enabled)
            self.assertTrue(group_as_master.execution_qq_enabled)
            self.assertFalse(group_as_ordinary.execution_qq_enabled)

    def test_exec_tools_selected_when_enabled_in_desktop_mode(self) -> None:
        selection = CapabilityRegistry().select(_desktop_snapshot(execution_enabled=True))
        self.assertIn("run_command", selection.tool_names)
        self.assertIn("read_task_output", selection.schema_tool_names)
        self.assertIn("cancel_task", selection.tool_names)

    def test_exec_tools_absent_when_disabled(self) -> None:
        selection = CapabilityRegistry().select(_desktop_snapshot(execution_enabled=False))
        self.assertNotIn("run_command", selection.tool_names)
        self.assertNotIn("run_command", selection.schema_tool_names)

    def test_exec_tools_absent_in_qq_mode(self) -> None:
        selection = CapabilityRegistry().select(
            CapabilitySnapshot(client_mode=ClientMode.QQ_TEXT, execution_enabled=True)
        )
        self.assertNotIn("run_command", selection.tool_names)
        self.assertNotIn("run_command", selection.schema_tool_names)

    def test_exec_tools_absent_in_qq_mode_without_host_gate(self) -> None:
        # EXECUTION_QQ_ENABLED=false must keep QQ free of any exec tool/placeholder,
        # even when the provider is present.
        selection = CapabilityRegistry().select(_qq_snapshot(execution_enabled=True))
        self.assertNotIn("run_command", selection.tool_names)
        self.assertNotIn("run_command", selection.schema_tool_names)
        self.assertNotIn("read_task_output", selection.schema_tool_names)
        self.assertNotIn("cancel_task", selection.schema_tool_names)
        exec_disclosures = [d for d in selection.disclosures if "run_command" in d.tool_names]
        self.assertEqual(exec_disclosures, [])
        self.assertFalse(any("run_command" in hint for hint in selection.light_hints))

    def test_exec_tools_selected_for_qq_master_when_host_gate_on(self) -> None:
        selection = CapabilityRegistry().select(_qq_snapshot(execution_enabled=True, execution_qq_enabled=True))
        self.assertIn("run_command", selection.tool_names)
        self.assertIn("read_task_output", selection.schema_tool_names)
        self.assertIn("cancel_task", selection.tool_names)
        qq_hints = [hint for hint in selection.light_hints if "run_command" in hint]
        self.assertTrue(qq_hints)
        self.assertIn("当前 QQ 会话已由主人开放", qq_hints[0])
        self.assertIn("QQ Bot 后端所在机器", qq_hints[0])

    def test_exec_tools_absent_for_qq_master_when_execution_disabled(self) -> None:
        selection = CapabilityRegistry().select(_qq_snapshot(execution_enabled=False, execution_qq_enabled=False))
        self.assertNotIn("run_command", selection.schema_tool_names)

    def test_provider_unavailable_stays_in_schema_with_unavailable_disclosure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "missing_workspace"  # never created -> availability disabled
            run_log_dir = Path(tmp) / "runlogs"
            provider = TrustedLocalExecutor(workspace_root=workspace, run_log_dir=run_log_dir)
            handler = ExecRunToolHandler(execution_provider=provider)
            index = ServerLocalOfferIndex()
            index.replace_handlers(
                {
                    "run_command": handler,
                    "read_task_output": ExecRunToolHandler(execution_provider=provider),
                    "cancel_task": ExecRunToolHandler(execution_provider=provider),
                }
            )
            registry = CapabilityRegistry(server_offer_index=index)
            selection = registry.select(_desktop_snapshot(execution_enabled=True))
            # Schema keeps the tool (stable), but it is not executable and the
            # disclosure is a structured unavailable, not a removed tool.
            self.assertIn("run_command", selection.schema_tool_names)
            self.assertNotIn("run_command", selection.tool_names)
            states = {str(d.state).lower() for d in selection.disclosures}
            self.assertIn("unavailable", states)


class ExecCapabilityStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.workspace = Path(self._tmp.name) / "workspace"
        self.workspace.mkdir()
        self.run_log_dir = Path(self._tmp.name) / "runlogs"

    def test_capability_status_ready_when_provider_available(self) -> None:
        provider = TrustedLocalExecutor(workspace_root=self.workspace, run_log_dir=self.run_log_dir)
        handler = ExecRunToolHandler(execution_provider=provider)
        status = handler.capability_status()
        self.assertIs(status["enabled"], True)
        self.assertIn(str(status["status"]).lower(), {"ready", "ok", "available"})

    def test_capability_status_unavailable_when_workspace_missing(self) -> None:
        missing = Path(self._tmp.name) / "missing"
        provider = TrustedLocalExecutor(workspace_root=missing, run_log_dir=self.run_log_dir)
        handler = ExecRunToolHandler(execution_provider=provider)
        status = handler.capability_status()
        self.assertIs(status["enabled"], False)
        self.assertEqual(status["status"], "unavailable")

    def test_capability_status_unavailable_when_provider_unconfigured(self) -> None:
        handler = ExecRunToolHandler(execution_provider=None)
        status = handler.capability_status()
        self.assertIs(status["enabled"], False)
        self.assertIn("unconfigured", status["reason"])


class ExecEngineProviderTests(unittest.TestCase):
    def test_provider_absent_when_execution_disabled(self) -> None:
        engine = object.__new__(AkaneMemoryEngine)
        with patch("companion_v01.engine.config.EXECUTION_ENABLED", False):
            provider = engine._build_execution_provider()
        self.assertIsNone(provider)

    def test_default_workspace_is_auto_created_when_enabled_without_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "data"
            engine = object.__new__(AkaneMemoryEngine)
            with patch("companion_v01.engine.config.EXECUTION_ENABLED", True), patch(
                "companion_v01.engine.config.EXECUTION_WORKSPACE_ROOT", ""
            ), patch("companion_v01.engine.config.EXECUTION_RUN_LOG_DIR", ""), patch(
                "companion_v01.engine.config.DATA_ROOT", str(data_root)
            ), patch("companion_v01.engine.config.STATE_DIR", str(Path(tmp) / "state")):
                provider = engine._build_execution_provider()
            self.assertIsInstance(provider, TrustedLocalExecutor)
            self.assertTrue((data_root / "execution_workspace").is_dir())
            availability = provider.availability()
            self.assertTrue(availability.enabled)
            self.assertEqual(str(availability.status).lower(), "ready")

    def test_disabled_execution_never_creates_default_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "data"
            engine = object.__new__(AkaneMemoryEngine)
            with patch("companion_v01.engine.config.EXECUTION_ENABLED", False), patch(
                "companion_v01.engine.config.EXECUTION_WORKSPACE_ROOT", ""
            ), patch("companion_v01.engine.config.DATA_ROOT", str(data_root)):
                provider = engine._build_execution_provider()
            self.assertIsNone(provider)
            self.assertFalse((data_root / "execution_workspace").exists())

    def test_explicit_missing_workspace_is_never_auto_created(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            explicit = Path(tmp) / "typo_workspace"
            engine = object.__new__(AkaneMemoryEngine)
            with patch("companion_v01.engine.config.EXECUTION_ENABLED", True), patch(
                "companion_v01.engine.config.EXECUTION_WORKSPACE_ROOT", str(explicit)
            ), patch("companion_v01.engine.config.EXECUTION_RUN_LOG_DIR", ""), patch(
                "companion_v01.engine.config.DATA_ROOT", str(Path(tmp) / "data")
            ), patch("companion_v01.engine.config.STATE_DIR", str(Path(tmp) / "state")):
                provider = engine._build_execution_provider()
            self.assertIsInstance(provider, TrustedLocalExecutor)
            self.assertFalse(explicit.exists())
            availability = provider.availability()
            self.assertFalse(availability.enabled)
            self.assertEqual(availability.reason, "workspace_missing")

    def test_provider_built_and_cached_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = object.__new__(AkaneMemoryEngine)
            with patch("companion_v01.engine.config.EXECUTION_ENABLED", True), patch(
                "companion_v01.engine.config.EXECUTION_WORKSPACE_ROOT", str(Path(tmp) / "workspace")
            ), patch("companion_v01.engine.config.EXECUTION_RUN_LOG_DIR", str(Path(tmp) / "runlogs")), patch(
                "companion_v01.engine.config.EXECUTION_ALLOWED_ENV_NAMES", "PATH,COMSPEC"
            ), patch(
                "companion_v01.engine.config.EXECUTION_CREDENTIAL_ENV_NAMES", "GITHUB_TOKEN,NPM_TOKEN"
            ), patch(
                "companion_v01.engine.config.EXECUTION_PROXY_URL", "http://127.0.0.1:17897"
            ):
                provider = engine._build_execution_provider()
            self.assertIsInstance(provider, TrustedLocalExecutor)
            self.assertEqual(engine._build_execution_provider(), provider)
            self.assertEqual(provider.allowed_env_names, {"PATH", "COMSPEC"})
            self.assertEqual(provider.credential_env_names, {"GITHUB_TOKEN", "NPM_TOKEN"})
            self.assertEqual(provider.proxy_url, "http://127.0.0.1:17897")

    def test_provider_exposes_only_the_current_release_plugin_reference_alias(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            release_root = Path(tmp) / "release"
            sdk_root = release_root / "examples" / "plugins"
            sdk_root.mkdir(parents=True)
            (release_root / "skills").mkdir()
            workspace = Path(tmp) / "workspace"
            workspace.mkdir()
            engine = object.__new__(AkaneMemoryEngine)
            with patch("companion_v01.engine.config.EXECUTION_ENABLED", True), patch(
                "companion_v01.engine.config.BASE_DIR", release_root
            ), patch("companion_v01.engine.config.EXECUTION_WORKSPACE_ROOT", str(workspace)), patch(
                "companion_v01.engine.config.EXECUTION_RUN_LOG_DIR", str(Path(tmp) / "runlogs")
            ), patch("companion_v01.engine.config.DATA_ROOT", str(Path(tmp) / "data")), patch(
                "companion_v01.engine.config.STATE_DIR", str(Path(tmp) / "state")
            ):
                provider = engine._build_execution_provider()

            self.assertEqual(provider.resolve_workdir("alias:akane-sdk"), sdk_root.resolve())
            self.assertNotIn("akane-source", provider.mounts)

    def _native_schema_dump(self, provider) -> str:
        handlers = {
            "run_command": ExecRunToolHandler(execution_provider=provider),
            "read_task_output": ExecStatusToolHandler(execution_provider=provider),
            "cancel_task": ExecCancelToolHandler(execution_provider=provider),
        }
        specs = build_openai_native_tool_specs(handlers, allowed_tool_names=set(handlers))
        return json.dumps(
            [dict(spec) for spec in specs],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    def test_native_exec_schema_is_byte_stable_across_provider_readiness(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing_ws"  # never created -> unavailable
            ready = Path(tmp) / "ready_ws"
            ready.mkdir()
            unavailable_provider = TrustedLocalExecutor(workspace_root=missing, run_log_dir=Path(tmp) / "rl1")
            ready_provider = TrustedLocalExecutor(workspace_root=ready, run_log_dir=Path(tmp) / "rl2")
            self.assertFalse(unavailable_provider.availability().enabled)
            self.assertTrue(ready_provider.availability().enabled)
            self.assertEqual(
                self._native_schema_dump(unavailable_provider),
                self._native_schema_dump(ready_provider),
            )
            names = {spec["function"]["name"] for spec in json.loads(self._native_schema_dump(ready_provider))}
            self.assertEqual(names, {"run_command", "read_task_output", "cancel_task"})

    def test_native_exec_schema_is_deterministic_across_repeated_rounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ready = Path(tmp) / "ready_ws"
            ready.mkdir()
            provider = TrustedLocalExecutor(workspace_root=ready, run_log_dir=Path(tmp) / "rl")
            first = self._native_schema_dump(provider)
            for _ in range(3):
                self.assertEqual(self._native_schema_dump(provider), first)

    def test_pure_text_request_has_no_exec_placeholder_when_disabled(self) -> None:
        """Disabled execution must be absent from both tools and model-visible hints."""
        registry = CapabilityRegistry()
        snapshot = _desktop_snapshot(execution_enabled=False)
        selection = registry.select(snapshot)
        baseline_without_execution_module = CapabilityRegistry(
            modules=tuple(module for module in registry.modules if module.name != "execution")
        ).select(snapshot)
        self.assertEqual(selection, baseline_without_execution_module)
        self.assertNotIn("run_command", selection.schema_tool_names)
        self.assertNotIn("run_command", selection.tool_names)
        self.assertNotIn("read_task_output", selection.tool_names)
        self.assertNotIn("cancel_task", selection.tool_names)
        exec_disclosures = [d for d in selection.disclosures if "run_command" in d.tool_names]
        self.assertEqual(exec_disclosures, [])
        self.assertFalse(any("run_command" in hint for hint in selection.light_hints))

        engine = object.__new__(AkaneMemoryEngine)
        engine._resolve_tool_handlers = lambda **_kwargs: {}
        prompt_context = engine._build_tool_prompt_context(
            allow_tool_call=True,
            capability_selection=selection,
        )
        self.assertNotIn("run_command", prompt_context)
        self.assertNotIn("read_task_output", prompt_context)
        self.assertNotIn("cancel_task", prompt_context)
        self.assertNotIn("本机命令执行", prompt_context)
        self.assertNotIn("宿主在本机启用", prompt_context)



if __name__ == "__main__":
    unittest.main()
