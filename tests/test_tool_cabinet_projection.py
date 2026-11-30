"""Presentation publication and trusted working-session scope regressions."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.agent.subagents.preferences import project_work_style
from companion_v01.memcore_integration.projection.catalog import _catalog_changes
from companion_v01.prompts.context.tool_context import ToolContext
from companion_v01.tools.exposure.contracts import digest
from companion_v01.tools.exposure.projection import (
    apply_exposure_modes, catalog_state, directory_text, freeze_for_projection,
)
from companion_v01.tools.exposure.preferences import read_initial_preferences
from companion_v01.tools.exposure.resolution import resolve_capability_selection
from companion_v01.tools.exposure.service import save_exposure_state
from companion_v01.tools.exposure.session_preferences import read_session_preferences, update_session_preferences
from tests.test_capability_exposure import CountingTool


class SnapshotAuthority:
    def __init__(self):
        self.snapshots = {}

    def resolve_tool_exposure_snapshot(self, *, snapshot, scope, compaction_generation, **coordinates):
        key = (scope, compaction_generation, tuple(sorted(coordinates.items())))
        created = key not in self.snapshots
        self.snapshots.setdefault(key, deepcopy(snapshot))
        if "inventory" in snapshot and self.snapshots[key].get("inventory") != snapshot["inventory"]:
            self.snapshots[key] = deepcopy(snapshot)
        return {"ok": True, "status": "created" if created else "restored",
                "snapshot": deepcopy(self.snapshots[key]), "compaction_generation": compaction_generation}


class ToolCabinetProjectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.scope = dict(profile_user_id="owner", session_id="parent", character_pack_id="character")
        self.engine = SimpleNamespace(capability_config_base_dir=self.root,
            tool_handlers={name: CountingTool(name) for name in ("demo.alpha", "demo.beta", "project_inspect")},
            memcore_manager=SnapshotAuthority())

    def selection(self):
        selection = resolve_capability_selection(self.engine, **self.scope)
        return apply_exposure_modes(selection, read_session_preferences(base_dir=self.root,
            profile_user_id="owner", memory_coordinates=self.scope))

    def publish(self, selection, generation=0, scope=None):
        return freeze_for_projection(self.engine, selection, {"compaction_generation": generation},
            plugin_blocks=(), **(scope or self.scope))

    def save(self, modes):
        update_session_preferences(base_dir=self.root, profile_user_id="owner", memory_coordinates=self.scope,
            action="reset")
        result = {"ok": True}
        for name, mode in modes.items():
            result = update_session_preferences(base_dir=self.root, profile_user_id="owner", memory_coordinates=self.scope,
                action="set", capability_ids=[name], mode=mode)
        self.assertTrue(result["ok"], result)

    def test_same_generation_freezes_native_and_short_directory_and_net_zero(self):
        self.save({"demo.alpha": "catalog_only", "demo.beta": "on_demand"})
        initial, _, _ = self.publish(self.selection())
        snapshots = deepcopy(self.engine.memcore_manager.snapshots)
        desired = apply_exposure_modes(self.selection(), {"demo.alpha": "resident", "demo.beta": "catalog_only"})
        frozen, _, receipt = self.publish(desired)
        self.assertTrue(receipt["pending"])
        # Every ordinary display edit waits for rebuilding, in either direction.
        self.assertNotIn("demo.alpha", frozen.schema_tool_names)
        self.assertEqual(frozen.exposure_modes["demo.beta"], "on_demand")
        self.assertEqual(directory_text(frozen), directory_text(initial))
        self.assertEqual(self.engine.memcore_manager.snapshots, snapshots)
        net_zero, _, receipt = self.publish(self.selection())
        self.assertFalse(receipt["pending"])
        self.assertEqual(net_zero.published_contracts, initial.published_contracts)
        self.assertEqual(directory_text(net_zero), directory_text(initial))
        rebuilt, _, receipt = self.publish(desired, generation=1)
        self.assertFalse(receipt["pending"])
        self.assertIn("demo.alpha", rebuilt.schema_tool_names)
        self.assertNotIn("demo.beta", directory_text(rebuilt))
        self.assertEqual(rebuilt.exposure_modes["demo.beta"], "catalog_only")

    def test_session_modes_wait_for_rebuild_without_changing_generation(self):
        initial, _, _ = self.publish(self.selection())
        self.save({"demo.alpha": "catalog_only"})
        updated, _, receipt = self.publish(self.selection())
        self.assertEqual(receipt["compaction_generation"], 0)
        self.assertNotIn("demo.alpha", updated.schema_tool_names)
        self.assertEqual(initial.schema_tool_names, updated.schema_tool_names)
        self.assertIn("demo.alpha", directory_text(updated))
        self.assertTrue(receipt["pending"])

    def test_hidden_contract_and_description_changes_have_no_directory_noise(self):
        self.save({"demo.alpha": "catalog_only", "demo.beta": "on_demand"})
        initial, _, _ = self.publish(self.selection())
        self.engine.tool_handlers["demo.alpha"] = CountingTool("demo.alpha", revision="2")
        hidden, _, _ = self.publish(self.selection())
        self.assertEqual(catalog_state(initial), catalog_state(hidden))
        self.assertEqual(_catalog_changes(catalog_state(initial), catalog_state(hidden)), [])
        self.engine.tool_handlers["demo.beta"] = CountingTool("demo.beta", revision="2")
        visible, _, _ = self.publish(self.selection())
        self.assertIn("demo.beta", str(_catalog_changes(catalog_state(hidden), catalog_state(visible))))
        del self.engine.tool_handlers["demo.beta"]
        revoked, _, _ = self.publish(self.selection())
        self.assertIn("已退出", str(_catalog_changes(catalog_state(visible), catalog_state(revoked))))
        self.assertEqual(_catalog_changes({"tools": {"hidden": {"fingerprint": "old", "mode": "on_demand"}}},
                                         {"tools": {"hidden": {"mode": "catalog_only"}}}), [])
        revealed = _catalog_changes({"tools": {"hidden": {"mode": "catalog_only"}}},
            {"tools": {"hidden": {"mode": "resident", "fingerprint": "current"}}})
        self.assertIn("暴露方式改为 resident", str(revealed))
        self.assertNotIn("契约已更新", str(revealed))

    def test_work_style_respects_explicit_session_hiding(self):
        for mode in ("catalog_only", "on_demand"):
            self.save({"project_inspect": mode})
            parent = self.selection()
            child = project_work_style(parent)
            self.assertNotIn("project_inspect", child.schema_tool_names)
            self.assertEqual(child.exposure_modes["project_inspect"], mode)
            self.assertEqual(parent.exposure_modes["project_inspect"], mode)
        self.save({})
        working = project_work_style(self.selection())
        child = apply_exposure_modes(working, {"project_inspect": "catalog_only"})
        self.assertNotIn("project_inspect", child.schema_tool_names)
        self.assertEqual(child.execution_allowlist, working.execution_allowlist)
        self.assertEqual(child.capability_catalog, working.capability_catalog)

    def test_old_native_namespace_without_modes_is_not_consumed_or_rewritten(self):
        self.save({"demo.alpha": "catalog_only", "demo.beta": "on_demand"})
        selection = self.selection()
        catalog = selection.capability_catalog
        # Historical profile-revision namespaces predate complete mode snapshots.
        legacy_scope = digest({"native_catalog": catalog.scope, "preferences_revision": 0})
        authority = self.engine.memcore_manager
        authority.resolve_tool_exposure_snapshot(snapshot={"contracts": {}, "plugin_blocks": [],
            "inventory": catalog.revision}, scope=legacy_scope, compaction_generation=0, **self.scope)
        before = deepcopy(self.engine.memcore_manager.snapshots)
        restored, _, receipt = self.publish(selection)
        self.assertTrue(receipt["ok"])
        self.assertNotIn("demo.alpha", directory_text(restored))
        self.assertIn("manage_tool_exposure", restored.schema_tool_names)
        for key, snapshot in before.items():
            self.assertEqual(authority.snapshots[key], snapshot)
        current_scope = digest({"native_catalog": catalog.scope, "publication_version": 2})
        current = [snapshot for key, snapshot in authority.snapshots.items() if key[0] == current_scope]
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0]["modes"], dict(selection.exposure_modes))
        self.assertIn("manage_tool_exposure", current[0]["contracts"])

    def test_retired_profile_defaults_are_rejected_and_session_overrides_apply(self):
        initial = read_initial_preferences(base_dir=self.root, profile_user_id="owner")
        for mode in ("on_demand", "catalog_only"):
            result = save_exposure_state(self.engine, base_dir=self.root, **self.scope,
                payload={"defaultMode": mode, "toolModes": {}})
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["reason"], "tool_exposure_profile_retired")
            self.assertEqual(read_initial_preferences(base_dir=self.root, profile_user_id="owner"), initial)
            working = project_work_style(self.selection())
            self.assertIn("project_inspect", working.schema_tool_names)
            self.assertEqual(working.exposure_modes["project_inspect"], "resident")
            self.save({"project_inspect": mode})
            hidden = project_work_style(self.selection())
            self.assertEqual(hidden.exposure_modes["project_inspect"], mode)
            self.assertNotIn("project_inspect", hidden.schema_tool_names)
            self.assertEqual(hidden.execution_allowlist, working.execution_allowlist)
            self.save({"project_inspect": "resident"})
            self.assertIn("project_inspect", project_work_style(self.selection()).schema_tool_names)

    def test_scope_is_child_memory_not_parent_admission_or_sibling(self):
        child = {**self.scope, "session_id": "child-a"}
        sibling = {**self.scope, "session_id": "child-b"}
        before = read_initial_preferences(base_dir=self.root, profile_user_id="owner")
        result = update_session_preferences(base_dir=self.root, profile_user_id="owner", memory_coordinates=child,
            action="set", capability_ids=["project_inspect"], mode="catalog_only")
        self.assertTrue(result["ok"], result)
        read = lambda scope: read_session_preferences(base_dir=self.root, profile_user_id="owner", memory_coordinates=scope)
        self.assertEqual(read(child), {"project_inspect": "catalog_only"})
        self.assertEqual(read(self.scope), {})
        self.assertEqual(read(sibling), {})
        self.assertEqual(read_initial_preferences(base_dir=self.root, profile_user_id="owner"), before)
        context = ToolContext.__new__(ToolContext)
        context.engine = self.engine
        context.engine._resolve_capability_selection = lambda **kwargs: self.selection()
        context.request = SimpleNamespace(tool_coordinates=self.scope, profile_user_id=child["profile_user_id"],
            session_id=child["session_id"], character_pack_id=child["character_pack_id"], agent_config=object(),
            user_message="work", authorization_profile_user_id="owner", request_projection_state={})
        context.environment = SimpleNamespace(client_context=None, domain_profile=SimpleNamespace(id="owner"),
                                              tool_capability_available=True)
        context.block_reader = None
        selected, _ = context._read_current_exposure()
        self.assertEqual(selected.exposure_modes["project_inspect"], "catalog_only")
        self.assertNotIn("project_inspect", selected.schema_tool_names)

    def test_non_memcore_synchronization_reports_next_request_without_snapshot(self):
        context = ToolContext.__new__(ToolContext)
        context.engine = self.engine
        context.request = SimpleNamespace(tool_coordinates=self.scope, **self.scope)
        context.capability_selection = self.selection()
        context.exposure_supported = False
        calls = []
        with patch("companion_v01.tools.exposure.session_preferences.bind_cabinet_handler",
                   side_effect=lambda selection, **kwargs: calls.append(kwargs) or selection):
            context.synchronize_exposure()
        self.assertEqual(calls[0]["memory_coordinates"], self.scope)
        self.assertEqual(calls[0]["publication"]["boundary"], "next_request")
        self.assertEqual(self.engine.memcore_manager.snapshots, {})


if __name__ == "__main__":
    unittest.main()
