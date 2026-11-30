"""Control projection follows the same three-mode publication facts as requests."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import json
import tempfile
import unittest

from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.tools.exposure.preferences import read_initial_preferences
from companion_v01.tools.exposure.projection import (
    apply_exposure_modes, freeze_for_projection, native_exposure_scope, published_contracts,
)
from companion_v01.tools.exposure.resolution import resolve_capability_selection
from companion_v01.tools.exposure.service import read_exposure_state, save_exposure_state
from companion_v01.tools.exposure.session_preferences import (
    read_session_preferences, update_session_preferences,
)
from tests.test_capability_exposure import CountingTool
from tests.support.memcore import _FakeEmbeddingProvider, _FakeLLM


class ToolCabinetControlTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.scope = dict(profile_user_id="cabinet-control", session_id="s", character_pack_id="a")
        self.engine = SimpleNamespace(tool_handlers={"demo.alpha": CountingTool("demo.alpha")},
                                      capability_config_base_dir=self.root)
        self.engine._resolve_client_protocol_context = lambda _: None
        self.engine._resolve_capability_selection = lambda **_: self.selection()
        self.manager = self.open_manager()
        self.addCleanup(lambda: self.manager.close())

    def open_manager(self):
        manager = MemcoreManager(backend="memcore", storage_path=self.root / "memory.db",
            visible_scope="conversation", enable_flavor=True, shadow_compare=False,
            llm=_FakeLLM(), embedding_provider=_FakeEmbeddingProvider())
        self.engine.memcore_manager = manager
        return manager

    def selection(self):
        return resolve_capability_selection(self.engine, **self.scope)

    def choose(self, mode):
        result = update_session_preferences(base_dir=self.root,
            profile_user_id=self.scope["profile_user_id"], memory_coordinates=self.scope,
            action="set", capability_ids=["demo.alpha"], mode=mode)
        self.assertTrue(result["ok"], result)

    def freeze(self):
        selection = apply_exposure_modes(self.selection(), read_session_preferences(
            base_dir=self.root, profile_user_id=self.scope["profile_user_id"], memory_coordinates=self.scope))
        projection = self.manager.build_context_projection(provider_profile="openai", **self.scope)
        self.assertTrue(projection["ok"], projection)
        result = freeze_for_projection(self.engine, selection, projection, plugin_blocks=(), **self.scope)
        self.assertTrue(result[2]["ok"], result[2])
        return result[0]

    def state(self, backend="memcore"):
        state = read_exposure_state(self.engine, base_dir=self.root, **self.scope,
                                    config_module=SimpleNamespace(MEMORY_BACKEND=backend))
        self.assertTrue(state["ok"], state)
        return state, {row["id"]: row for row in state["tools"]}

    def test_catalog_only_current_mode_is_not_reported_as_on_demand(self):
        self.choose("catalog_only")
        self.freeze()
        state, rows = self.state()
        row = rows["demo.alpha"]
        self.assertEqual((row["currentMode"], row["targetMode"]), ("catalog_only", "catalog_only"))
        self.assertFalse(row["pending"])
        self.assertTrue(row["executionAvailable"])
        self.assertFalse(row["nativeContractValid"])
        self.assertNotIn("manage_tool_exposure", rows)
        self.assertNotIn("sessionSelections", state["preferences"])

    def test_pending_session_choice_uses_published_modes_not_contract_binary(self):
        self.choose("on_demand")
        self.freeze()
        self.choose("catalog_only")
        _, rows = self.state()
        row = rows["demo.alpha"]
        self.assertEqual(row["currentMode"], "on_demand")
        self.assertEqual(row["targetMode"], "catalog_only")
        self.assertTrue(row["pending"])
        self.assertEqual(row["pendingReason"], "next_rebuild")
        self.assertEqual(read_initial_preferences(base_dir=self.root,
            profile_user_id=self.scope["profile_user_id"])["revision"], 0)

    def test_reopening_preserves_published_catalog_only_mode(self):
        self.choose("catalog_only")
        self.freeze()
        self.manager.close()
        self.manager = self.open_manager()
        _, rows = self.state()
        self.assertEqual(rows["demo.alpha"]["currentMode"], "catalog_only")
        self.assertFalse(rows["demo.alpha"]["pending"])

    def raw_config(self):
        from companion_v01.capabilities.configuration.storage import tool_exposure_config
        return tool_exposure_config(base_dir=self.root, profile_user_id=self.scope["profile_user_id"])

    def test_legacy_profile_payload_is_rejected_without_mutation(self):
        state = self.state()[0]
        before = self.raw_config()
        for body in ({"defaultMode":"resident"}, {"toolModes":{"demo.alpha":"resident"}},
                     {"resetSessionOverrides":["demo.alpha"]}):
            result = save_exposure_state(self.engine, base_dir=self.root,
                payload={"revision":state["preferences"]["revision"], **body}, **self.scope)
            self.assertEqual(result["reason"], "tool_exposure_profile_retired")
            self.assertEqual(self.raw_config(), before)

    def test_explicit_scope_revision_and_reset_affect_only_selected_session(self):
        other = {**self.scope, "session_id":"other"}
        update_session_preferences(base_dir=self.root, profile_user_id=self.scope["profile_user_id"],
            memory_coordinates=other, action="set", capability_ids=["demo.alpha"], mode="catalog_only")
        state = self.state()[0]
        payload={"revision":state["preferences"]["revision"], "action":"set", "capability_ids":["demo.alpha"], "mode":"resident"}
        saved=save_exposure_state(self.engine,base_dir=self.root,payload=payload,**self.scope)
        self.assertTrue(saved["ok"],saved)
        self.assertEqual(read_session_preferences(base_dir=self.root,profile_user_id=self.scope["profile_user_id"],memory_coordinates=self.scope), {"demo.alpha":"resident"})
        self.assertEqual(read_session_preferences(base_dir=self.root,profile_user_id=self.scope["profile_user_id"],memory_coordinates=other), {"demo.alpha":"catalog_only"})
        self.assertEqual(save_exposure_state(self.engine,base_dir=self.root,payload=payload,**self.scope)["reason"],"tool_exposure_revision_conflict")
        reset=save_exposure_state(self.engine,base_dir=self.root,payload={"revision":saved["state"]["preferences"]["revision"],"action":"reset"},**self.scope)
        self.assertTrue(reset["ok"],reset)
        self.assertEqual(read_session_preferences(base_dir=self.root,profile_user_id=self.scope["profile_user_id"],memory_coordinates=self.scope),{})
        self.assertEqual(reset["state"]["tools"][0]["initialMode"],"on_demand")
        missing=save_exposure_state(self.engine,base_dir=self.root,payload=payload,**{**self.scope,"session_id":""})
        self.assertEqual(missing["reason"],"tool_exposure_scope_required")
