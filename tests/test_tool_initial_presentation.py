"""Source-independent initial presentation and its real selection boundary."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import config
from companion_v01.capabilities.configuration.storage import tool_exposure_config
from companion_v01.tools.exposure.initial import (
    CATALOG_ONLY_TOOL_NAMES, DEFAULT_EXPOSURE_MODE, INITIAL_TOOL_MODES, RESIDENT_TOOL_NAMES,
    initial_exposure_mode,
)
from companion_v01.tools.exposure.projection import apply_exposure_modes, directory_text, route_invocation
from companion_v01.tools.exposure.resolution import resolve_capability_selection, restrict_capability_selection
from companion_v01.tools.exposure.session_preferences import read_session_preferences, update_session_preferences
from companion_v01.agent.subagents.preferences import project_work_style
from tests.test_capability_exposure import CountingTool


class InitialPresentationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.engine = SimpleNamespace(capability_config_base_dir=self.root, tool_handlers={
            name: CountingTool(name) for name in ("project_inspect", "browser_page", "computer_use", "demo.new")})

    def select(self, profile="alice", session="s"):
        return resolve_capability_selection(self.engine, profile_user_id=profile, session_id=session)

    def test_exact_shared_initial_list_and_fallback(self):
        self.assertEqual(len(RESIDENT_TOOL_NAMES), 21)
        self.assertEqual(len(set(RESIDENT_TOOL_NAMES)), 21)
        self.assertEqual(CATALOG_ONLY_TOOL_NAMES, ("load_mcp", "invoke_mcp", "write_command_input"))
        self.assertFalse(set(RESIDENT_TOOL_NAMES).intersection(CATALOG_ONLY_TOOL_NAMES))
        self.assertEqual(DEFAULT_EXPOSURE_MODE, "on_demand")
        for name in RESIDENT_TOOL_NAMES:
            self.assertEqual(initial_exposure_mode(name), "resident", name)
        for name in CATALOG_ONLY_TOOL_NAMES:
            self.assertEqual(initial_exposure_mode(name), "catalog_only", name)
        self.assertEqual(initial_exposure_mode("capability_exec"), "resident")
        self.assertEqual(initial_exposure_mode("spawn_subagent"), "resident")
        for name in (
            "list_memory_conversations", "manage_subagents", "open_browser",
            "browser_page", "computer_use", "load_images",
        ):
            self.assertEqual(initial_exposure_mode(name), "on_demand", name)
        for name in ("mcp.new.echo", "plugin.new.tool", "new_builtin", "project_inspect_extra"):
            self.assertEqual(initial_exposure_mode(name), "on_demand", name)
        with self.assertRaises(TypeError):
            INITIAL_TOOL_MODES["demo.new"] = "resident"

    def test_initial_catalog_only_tools_stay_discoverable_and_invocable(self):
        from companion_v01.tools.contracts import ToolExecutionContext
        for name in ("spawn_subagent", "list_memory_conversations", *CATALOG_ONLY_TOOL_NAMES):
            self.engine.tool_handlers[name] = CountingTool(name)
        selection = self.select()
        short_directory = directory_text(selection)

        self.assertEqual(selection.exposure_modes["spawn_subagent"], "resident")
        self.assertIn("spawn_subagent", selection.schema_tool_names)
        self.assertNotIn("- spawn_subagent：", short_directory)

        self.assertEqual(selection.exposure_modes["list_memory_conversations"], "on_demand")
        self.assertNotIn("list_memory_conversations", selection.schema_tool_names)
        self.assertIn("- list_memory_conversations：", short_directory)

        listed_ids = {item["capability_id"] for item in selection.capability_catalog.list(limit=32)["items"]}
        ctx = ToolExecutionContext(
            profile_user_id="alice", session_id="s", now_ts=1, visual_payload={},
            client_mode="desktop_pet", capability_selection=selection,
        )
        load_handler = selection.resolved_handlers["capability_load"]
        for name in CATALOG_ONLY_TOOL_NAMES:
            self.assertEqual(selection.exposure_modes[name], "catalog_only", name)
            self.assertNotIn(name, selection.schema_tool_names)
            self.assertNotIn(f"- {name}：", short_directory)
            self.assertIn(name, listed_ids)
            searched_ids = {
                item["capability_id"]
                for item in selection.capability_catalog.search(query=name, limit=10)["items"]
            }
            self.assertIn(name, searched_ids)

            loaded = load_handler.execute(
                call={"type": "capability_load", "capability_ids": [name]},
                context=ctx,
            )
            import json
            payload = json.loads(loaded.followup_context.split("\n", 1)[1])
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["accepted_ids"], [name])

            routed_call, routed_selection = route_invocation(
                {"type": "capability_invoke", "capability_id": name, "arguments": {"query": "ping"}},
                selection,
            )
            self.assertEqual(routed_call["type"], name)
            self.assertEqual(routed_call["query"], "ping")
            self.assertIn(name, routed_selection.resolved_handlers)

    def test_profiles_and_new_sessions_share_the_same_initial_rules(self):
        first = self.select()
        for selection in (self.select(session="other"), self.select(profile="bob")):
            self.assertEqual(selection.exposure_modes, first.exposure_modes)
            self.assertEqual(selection.schema_tool_names, first.schema_tool_names)
        self.assertNotIn("computer_use", first.schema_tool_names)
        self.assertNotIn("browser_page", first.schema_tool_names)
        self.assertNotIn("demo.new", first.schema_tool_names)

    def test_handler_and_legacy_switch_do_not_decide_presentation(self):
        class NoDisplayProbe(CountingTool):
            @property
            def default_exposure_mode(self):
                raise AssertionError("source-specific default was read")
        self.engine.tool_handlers["demo.new"] = NoDisplayProbe("demo.new")
        for enabled in (False, True):
            with patch.object(config, "ENABLE_PROGRESSIVE_CAPABILITY_DISCOVERY", enabled):
                selection = self.select()
                self.assertEqual(selection.exposure_modes["demo.new"], "on_demand")
                self.assertEqual(selection.exposure_modes["computer_use"], "on_demand")

    def test_legacy_profile_modes_do_not_override_initial_and_read_is_non_mutating(self):
        legacy = {"schemaVersion": 1, "revision": 7, "defaultMode": "catalog_only",
                  "toolModes": {"computer_use": "catalog_only", "demo.new": "resident"},
                  "searchEnabled": False}
        def store(section):
            section.update(legacy)
            return {"ok": True}
        tool_exposure_config(base_dir=self.root, profile_user_id="alice", update=store)
        selection = self.select()
        self.assertEqual(selection.exposure_modes["computer_use"], "on_demand")
        self.assertEqual(selection.exposure_modes["demo.new"], "on_demand")
        self.assertNotIn("capability_search", selection.schema_tool_names)
        self.assertEqual(tool_exposure_config(base_dir=self.root, profile_user_id="alice"), legacy)

    def test_retired_invalid_display_fields_are_not_runtime_input(self):
        def store(section):
            section.update({"defaultMode": [], "toolModes": "old-invalid", "revision": -1})
            return {"ok": True}
        tool_exposure_config(base_dir=self.root, profile_user_id="alice", update=store)
        selection = self.select()
        self.assertEqual(selection.exposure_modes["computer_use"], "on_demand")
        self.assertEqual(selection.exposure_preferences["revision"], 0)
        self.assertEqual(selection.exposure_preferences["initialVersion"], 1)

    def test_source_names_and_handler_fields_do_not_create_a_second_default(self):
        for name in ("demo.new", "plugin.echo", "mcp.server.echo"):
            handler = CountingTool(name)
            handler.default_exposure_mode = "resident"
            self.engine.tool_handlers[name] = handler
        selection = self.select()
        for name in ("demo.new", "plugin.echo", "mcp.server.echo"):
            self.assertEqual(selection.exposure_modes[name], "on_demand")
            self.assertIn(name, selection.tool_names)
            self.assertNotIn(name, selection.schema_tool_names)

    def test_session_overrides_are_last_and_do_not_leak_or_get_repromoted(self):
        coords = dict(profile_user_id="alice", session_id="s", character_pack_id="c")
        args = dict(base_dir=self.root, profile_user_id="alice", memory_coordinates=coords)
        self.assertTrue(update_session_preferences(**args, action="set",
            capability_ids=["computer_use"], mode="catalog_only")["ok"])
        own = apply_exposure_modes(self.select(), read_session_preferences(**args))
        child = project_work_style(own)
        self.assertEqual(child.exposure_modes["computer_use"], "catalog_only")
        self.assertNotIn("computer_use", child.schema_tool_names)
        self.assertEqual(self.select(session="other").exposure_modes["computer_use"], "on_demand")
        self.assertEqual(read_session_preferences(**{**args, "memory_coordinates": {**coords, "session_id": "other"}}), {})

    def test_mcp_management_no_longer_advertises_or_writes_a_second_exposure_policy(self):
        from unittest.mock import Mock, patch
        from companion_v01.tools.contracts import ToolExecutionContext
        from companion_v01.tools.handlers.mcp_management import McpManageToolHandler
        service = Mock()
        service.configure.return_value = {"ok": True}
        handler = McpManageToolHandler(service=service)
        properties = handler.tool_spec().input_schema["properties"]
        self.assertNotIn("activation_mode", properties)
        self.assertNotIn("pinned_tools", properties)
        self.assertIsNone(handler.normalize_call({"type":"mcp_manage", "action":"configure", "server_id":"demo", "activation_mode":"pinned"}))
        call = handler.normalize_call({"type":"mcp_manage", "action":"configure", "server_id":"demo", "transport":"stdio", "command":"example", "args":["--serve"], "low_risk_allowlist":["read"]})
        context = ToolExecutionContext(profile_user_id="master",session_id="master",now_ts=1,visual_payload={},client_mode="desktop_pet")
        with patch("companion_v01.tools.handlers.mcp_management.gate_extension_mutation", return_value=None):
            handler.execute(call=call, context=context)
        payload = service.configure.call_args.kwargs["payload"]
        self.assertNotIn("activationMode", payload)
        self.assertNotIn("pinnedTools", payload)
        self.assertEqual(payload["command"], "example")
        self.assertEqual(payload["lowRiskAllowlist"], ["read"])

    def test_shared_baseline_never_adds_unadmitted_tools(self):
        parent = self.select()
        child = restrict_capability_selection(parent, allowed_tool_names=("demo.new", "capability_invoke"))
        child = project_work_style(child)
        self.assertNotIn("computer_use", child.tool_names)
        self.assertNotIn("computer_use", child.schema_tool_names)
        self.assertNotIn("demo.new", child.schema_tool_names)
        self.assertIn("demo.new", child.tool_names)
        denied = project_work_style(replace(parent, execution_allowlist=frozenset()))
        self.assertEqual(denied.schema_tool_names, ())


if __name__ == "__main__":
    unittest.main()
