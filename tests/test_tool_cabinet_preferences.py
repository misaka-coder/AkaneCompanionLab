"""Durable cabinet authority, scope isolation and real native admission."""
from __future__ import annotations

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import config
from companion_v01.capabilities.configuration.storage import (
    load_capability_config, tool_exposure_config, write_capability_config,
)
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.exposure.discovery import build_capability_discovery_handlers
from companion_v01.tools.exposure.models import CapabilitySelection
from companion_v01.tools.exposure.preferences import read_initial_preferences
from companion_v01.tools.exposure.service import save_exposure_state
from companion_v01.tools.exposure.session_preferences import (
    bind_cabinet_handler, read_session_preferences, update_session_preferences,
)
from companion_v01.tools.protocol.native import build_native_tool_decision_plan
from companion_v01.tools.execution.preparation import validate_tool_call
from companion_v01.tools.protocol.invocation import TOOL_CAPABILITY_SELECTION_FIELD
from tests.test_capability_discovery import _DemoHandler


class ToolCabinetPreferencesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.coords = {"profile_user_id": "child:opaque/storage", "session_id": "child-a", "character_pack_id": "cecilia"}
        self.args = dict(base_dir=self.root, profile_user_id="owner", memory_coordinates=self.coords)

    def set_modes(self, ids=("demo.alpha",), mode="catalog_only", **kwargs):
        return update_session_preferences(**{**self.args, **kwargs}, action="set", capability_ids=list(ids), mode=mode)

    def test_three_modes_old_default_and_reopen_independent_of_profile_revision(self):
        self.assertEqual(read_session_preferences(**self.args), {})
        for mode in ("resident", "on_demand", "catalog_only"):
            self.assertTrue(self.set_modes(mode=mode)["ok"])
            self.assertEqual(read_session_preferences(**self.args), {"demo.alpha": mode})
        self.assertEqual(read_initial_preferences(base_dir=self.root, profile_user_id="owner")["revision"], 0)
        raw = tool_exposure_config(base_dir=self.root, profile_user_id="owner")
        key, = raw["sessionSelections"]
        self.assertEqual(len(key), 64)
        self.assertNotIn("child-a", json.dumps(raw))
        # Reconstructing host arguments reads the on-disk state, not a session cache.
        self.assertEqual(read_session_preferences(base_dir=Path(str(self.root)), profile_user_id="owner",
                         memory_coordinates=dict(self.coords)), {"demo.alpha": "catalog_only"})

    def test_idempotent_set_and_reset_do_not_write_and_empty_reset_does_not_create_file(self):
        from companion_v01.capabilities.configuration import storage
        with patch.object(storage, "_atomic_write_json", wraps=storage._atomic_write_json) as write:
            self.assertFalse(update_session_preferences(**self.args, action="reset")["changed"])
            self.assertEqual(write.call_count, 0)
            self.assertTrue(self.set_modes()["changed"])
            self.assertFalse(self.set_modes()["changed"])
            self.assertEqual(write.call_count, 1)
            self.assertTrue(update_session_preferences(**self.args, action="reset")["changed"])
            self.assertFalse(update_session_preferences(**self.args, action="reset")["changed"])
            self.assertEqual(write.call_count, 2)

    def test_parent_sibling_character_and_storage_profile_isolation(self):
        self.set_modes()
        for coordinates in (
            {**self.coords, "session_id": "child-b"},
            {**self.coords, "profile_user_id": "parent"},
            {**self.coords, "character_pack_id": "other"},
        ):
            self.assertEqual(read_session_preferences(**{**self.args, "memory_coordinates": coordinates}), {})
        self.assertEqual(read_session_preferences(**{**self.args, "profile_user_id": "other-owner"}), {})
        self.assertFalse(self.set_modes(profile_user_id="not/valid")["ok"])

    def test_concurrent_scope_updates_share_original_lock(self):
        def select(index):
            return self.set_modes(memory_coordinates={**self.coords, "session_id": f"child-{index}"})
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertTrue(all(result["ok"] for result in pool.map(select, range(18))))
        self.assertEqual(len(tool_exposure_config(base_dir=self.root, profile_user_id="owner")["sessionSelections"]), 18)

    def test_profile_dto_and_stale_general_save_preserve_private_session_section(self):
        stale = load_capability_config(base_dir=self.root, profile_user_id="owner")
        self.set_modes()
        preferences = read_initial_preferences(base_dir=self.root, profile_user_id="owner")
        self.assertNotIn("sessionSelections", preferences)
        self.assertEqual(read_session_preferences(**self.args), {"demo.alpha": "catalog_only"})
        write_capability_config(base_dir=self.root, profile_user_id="owner", config=stale)
        self.assertEqual(read_session_preferences(**self.args), {"demo.alpha": "catalog_only"})
        self.assertNotIn("sessionSelections", load_capability_config(base_dir=self.root, profile_user_id="owner")["toolExposure"])

    def test_retired_profile_writes_cannot_clear_any_session(self):
        self.set_modes(ids=("demo.alpha", "demo.beta"))
        for field, value in (("toolModes", {"demo.alpha":"resident"}), ("defaultMode", "resident"),
                             ("resetSessionOverrides", ["demo.alpha"])):
            result = save_exposure_state(None, base_dir=self.root, profile_user_id="owner",
                session_id=self.coords["session_id"], character_pack_id=self.coords["character_pack_id"], payload={field:value})
            self.assertEqual(result["reason"], "tool_exposure_profile_retired")
            self.assertEqual(len(read_session_preferences(**self.args)), 2)
        tool_exposure_config(base_dir=self.root, profile_user_id="owner",
            update=lambda section: (section.update({"searchEnabled": False}) or {"ok": True}))
        self.assertEqual(len(read_session_preferences(**self.args)), 2)

    def test_legacy_preference_entrypoints_are_absent_and_initial_read_is_pure(self):
        from companion_v01.tools.exposure import preferences
        for name in ("read_preferences", "save_preferences", "normalize_preferences"):
            self.assertFalse(hasattr(preferences, name), name)
        legacy = {"defaultMode": "resident", "toolModes": {"demo.alpha": "catalog_only"}, "revision": 91}
        tool_exposure_config(base_dir=self.root, profile_user_id="owner",
            update=lambda section: (section.update(legacy) or {"ok": True}))
        before = tool_exposure_config(base_dir=self.root, profile_user_id="owner")
        initial = read_initial_preferences(base_dir=self.root, profile_user_id="owner")
        self.assertEqual(initial["defaultMode"], "on_demand")
        self.assertEqual(initial["revision"], 0)
        self.assertNotIn("demo.alpha", initial["toolModes"])
        self.assertEqual(tool_exposure_config(base_dir=self.root, profile_user_id="owner"), before)

    def test_explicit_write_retires_exact_legacy_fields_once_and_preserves_other_scopes(self):
        legacy={"defaultMode":"resident", "toolModes":{"demo.alpha":"catalog_only"},
                "defaultSource":"saved", "revision":19}
        tool_exposure_config(base_dir=self.root,profile_user_id="owner",
            update=lambda section: (section.update({**legacy,"searchEnabled":False}) or {"ok":True}))
        stale=load_capability_config(base_dir=self.root,profile_user_id="owner")
        self.assertEqual(tool_exposure_config(base_dir=self.root,profile_user_id="owner")["revision"],19)
        self.set_modes()
        raw=tool_exposure_config(base_dir=self.root,profile_user_id="owner")
        self.assertEqual(raw["legacyDisplayRecovery"],[{"version":1,"fields":legacy}])
        self.assertFalse(any(k in raw for k in legacy)); self.assertFalse(raw["searchEnabled"])
        self.assertNotIn("legacyDisplayRecovery",load_capability_config(base_dir=self.root,profile_user_id="owner")["toolExposure"])
        self.set_modes(memory_coordinates={**self.coords,"session_id":"sibling"})
        write_capability_config(base_dir=self.root,profile_user_id="owner",config=stale)
        raw=tool_exposure_config(base_dir=self.root,profile_user_id="owner")
        self.assertEqual(len(raw["sessionSelections"]),2)
        self.assertEqual(raw["legacyDisplayRecovery"],[{"version":1,"fields":legacy}])
        self.assertFalse(any(k in raw for k in legacy))

    def manager(self, *, available=True, bound=True, published="on_demand"):
        source = {"demo.alpha": _DemoHandler("demo.alpha", "Alpha")} if available else {}
        entries, catalog = build_capability_discovery_handlers(source, profile_user_id="owner", session_id="parent")
        selection = CapabilitySelection(light_hints=(), tool_names=tuple(entries), module_names=(),
            schema_tool_names=tuple(entries), resolved_handlers=entries, capability_catalog=catalog)
        if bound:
            selection = bind_cabinet_handler(selection, base_dir=self.root, storage_profile_user_id="owner",
                memory_coordinates=self.coords, published_modes={"demo.alpha": published},
                publication={"boundary": "compaction_or_initial_baseline"})
        return selection

    def run_manager(self, selection=None, **arguments):
        selection = selection or self.manager()
        handler = selection.resolved_handlers["manage_tool_exposure"]
        call = handler.normalize_call({"type": "manage_tool_exposure", **arguments})
        self.assertIsNotNone(call)
        result = handler.execute(call=call, context=ToolExecutionContext(
            profile_user_id="another-executor", session_id="untrusted-session", now_ts=0, visual_payload={}))
        return result, json.loads(result.followup_context)

    def test_manager_compact_receipt_desired_published_no_schema_and_no_load(self):
        result, payload = self.run_manager(action="set", capability_ids=["demo.alpha"], mode="resident")
        self.assertFalse(result.capability_result.is_error)
        self.assertEqual(payload["selections"], [{"capability_id": "demo.alpha", "override_mode": "resident", "published_mode": "on_demand",
                                                  "effective": "next_rebuild",
                                                  "note": "目标配置已保存；下次压缩或工具集合变化重建时生效，当前发布不变。展示不影响正常调用权限。"}])
        self.assertNotIn("schema", json.dumps(payload))
        self.assertEqual(payload["publication"]["boundary"], "compaction_or_initial_baseline")
        self.assertEqual(payload["accepted_ids"], ["demo.alpha"])
        self.assertNotIn("instruction_snapshot", payload)
        self.assertNotIn("pending_record", json.dumps(payload))
        self.assertEqual(result.tool_instruction_documents[0]["kind"], "capability_bundle")
        self.assertEqual(result.tool_instruction_documents[0]["members"][0]["id"], "demo.alpha")
        _, repeated = self.run_manager(action="set", capability_ids=["demo.alpha"], mode="resident")
        self.assertEqual(repeated["status"], "unchanged")
        self.assertEqual(read_session_preferences(**self.args), {"demo.alpha": "resident"})
        _, got = self.run_manager(action="get")
        self.assertEqual(got["selections"][0]["override_mode"], "resident")

    def test_selection_reports_when_the_change_reaches_the_projection(self):
        # A downgrade keeps working until the model's own history is rebuilt.
        _, downgrade = self.run_manager(self.manager(published="resident"),
                                        action="set", capability_ids=["demo.alpha"], mode="catalog_only")
        self.assertEqual(downgrade["selections"][0]["effective"], "next_rebuild")
        self.assertIn("正常调用", downgrade["selections"][0]["note"])
        _, upgrade = self.run_manager(self.manager(published="on_demand"),
                                      action="set", capability_ids=["demo.alpha"], mode="resident")
        self.assertEqual(upgrade["selections"][0]["effective"], "next_rebuild")
        self.assertIn("当前发布不变", upgrade["selections"][0]["note"])
        _, same = self.run_manager(self.manager(published="on_demand"),
                                   action="set", capability_ids=["demo.alpha"], mode="on_demand")
        self.assertEqual(same["selections"][0]["effective"], "unchanged")
        self.assertNotIn("note", same["selections"][0])

    def test_unbound_unknown_fixed_and_retired_override_recovery(self):
        result, payload = self.run_manager(self.manager(bound=False), action="get")
        self.assertTrue(result.capability_result.is_error)
        self.assertEqual(payload["reason"], "tool_exposure_session_unbound")
        _, payload = self.run_manager(action="set", capability_ids=["unknown"], mode="resident")
        self.assertEqual(payload["reason"], "capability_not_available")
        _, payload = self.run_manager(action="set", capability_ids=["manage_tool_exposure"], mode="catalog_only")
        self.assertEqual(payload["reason"], "tool_exposure_management_fixed")
        self.set_modes()
        retired = self.manager(available=False)
        _, payload = self.run_manager(retired, action="get", capability_ids=["demo.alpha"])
        self.assertTrue(payload["ok"])
        _, payload = self.run_manager(retired, action="reset", capability_ids=["demo.alpha"])
        self.assertTrue(payload["ok"])
        self.assertEqual(read_session_preferences(**self.args), {})

    def test_invalid_arguments_and_invalid_saved_session_are_explicit(self):
        handler = self.manager().resolved_handlers["manage_tool_exposure"]
        for arguments in ({"action": []}, {"action": "set", "capability_ids": ["demo.alpha"], "mode": []},
                          {"action": "get", "capability_ids": []}, {"action": "get", "memory_coordinates": self.coords}):
            self.assertIsNone(handler.normalize_call({"type": "manage_tool_exposure", **arguments}))
        self.set_modes()
        def corrupt(section):
            key = next(iter(section["sessionSelections"]))
            section["sessionSelections"][key]["demo.alpha"] = []
            return {"ok": True}
        tool_exposure_config(base_dir=self.root, profile_user_id="owner", update=corrupt)
        result, payload = self.run_manager(action="get")
        self.assertTrue(result.capability_result.is_error)
        self.assertEqual(payload["reason"], "tool_exposure_session_config_invalid")

    def test_real_native_schema_allowlist_and_argument_admission(self):
        selection = self.manager()
        handlers = selection.resolved_handlers
        with patch.object(config, "ENABLE_NATIVE_TOOL_DECISION", True), patch.object(config, "NATIVE_TOOL_DECISION_ALLOWLIST", ""):
            plan = build_native_tool_decision_plan(handlers, allow_tool_call=True, provider_supports_native_tools=True,
                                                  allowed_tool_names=selection.schema_tool_names)
        self.assertIn("manage_tool_exposure", [tool["function"]["name"] for tool in plan.tools])
        from types import SimpleNamespace
        from companion_v01.model_runtime.runtime import LLMRuntime
        engine = SimpleNamespace(_resolve_tool_handlers=lambda **_: handlers)
        runtime = LLMRuntime.__new__(LLMRuntime)
        arguments = {"action": "set", "capability_ids": ["demo.alpha"], "mode": "catalog_only"}
        def native_call(arguments):
            call = runtime._extract_native_tool_calls({"choices": [{"message": {"tool_calls": [{
                "id": "exposure-admission", "type": "function", "function": {
                    "name": "manage_tool_exposure", "arguments": json.dumps(arguments)}}]}}]})[0]
            call[TOOL_CAPABILITY_SELECTION_FIELD] = selection
            return call
        call = native_call(arguments)
        valid = validate_tool_call(engine, call)
        self.assertTrue(valid.ok, valid)
        invalid = validate_tool_call(engine, native_call({**arguments, "session_id": "victim"}))
        self.assertFalse(invalid.ok)
        self.assertIsNone(handlers["manage_tool_exposure"].normalize_call({"type": "manage_tool_exposure", "action": "set", "mode": "resident"}))


if __name__ == "__main__":
    unittest.main()
