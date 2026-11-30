from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from companion_v01.tools.exposure.projection import apply_exposure_modes, freeze_for_projection, published_contracts
from companion_v01.tools.exposure.session_preferences import read_session_preferences, update_session_preferences
from companion_v01.tools.exposure.resolution import resolve_capability_selection
from companion_v01.memcore_integration.runtime import MemcoreManager
from tests.test_capability_exposure import CountingTool
from tests.support.memcore import _FakeLLM, _FakeEmbeddingProvider


class ToolExposureMemcoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "memory.db"
        self.scope = dict(profile_user_id="alice", session_id="s", character_pack_id="a")
        self.engine = SimpleNamespace(tool_handlers={"demo.alpha": CountingTool("demo.alpha")},
            capability_config_base_dir=Path(self.temp.name))
        self.manager = self.open_manager()
        ToolExposureMemcoreTests.choose(self, "demo.alpha", "resident")
        self.addCleanup(lambda: self.manager.close())

    def open_manager(self):
        manager = MemcoreManager(backend="memcore", storage_path=self.path,
            visible_scope="conversation", enable_flavor=True, shadow_compare=False,
            llm=_FakeLLM(), embedding_provider=_FakeEmbeddingProvider())
        self.engine.memcore_manager = manager
        return manager

    def freeze(self, blocks=(), scope=None):
        scope = scope or self.scope
        selection = resolve_capability_selection(self.engine, **scope)
        selection = apply_exposure_modes(selection, read_session_preferences(
            base_dir=self.engine.capability_config_base_dir, profile_user_id=scope["profile_user_id"], memory_coordinates=scope))
        projection = self.manager.build_context_projection(provider_profile="openai", **scope)
        self.assertTrue(projection["ok"], projection)
        return freeze_for_projection(self.engine, selection, projection, plugin_blocks=blocks, **scope)

    def choose(self, name, mode):
        result = update_session_preferences(base_dir=self.engine.capability_config_base_dir, profile_user_id="alice",
            memory_coordinates=self.scope, action="set", capability_ids=[name], mode=mode)
        self.assertTrue(result["ok"], result)

    def test_real_store_restores_published_declarations_across_host_restart(self):
        original, blocks, receipt = self.freeze(("old rule",))
        self.assertTrue(receipt["ok"], receipt)
        self.engine.tool_handlers["demo.beta"] = CountingTool("demo.beta")
        changed, _, pending = self.freeze(("old rule", "new rule"))
        self.assertFalse(pending["pending"])
        self.assertEqual(original.schema_tool_names, changed.schema_tool_names)
        self.assertNotIn("demo.beta", changed.schema_tool_names)
        self.manager.close()
        self.manager = self.open_manager()
        restored, restored_blocks, receipt = self.freeze(("old rule", "new rule"))
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(restored.schema_tool_names, original.schema_tool_names)
        self.assertEqual(restored_blocks, ("old rule", "new rule"))
        self.assertEqual(restored.exposure_modes["demo.beta"], "on_demand")
        # These provenance records never enter prompt history or retrieval.
        projection = self.manager.build_context_projection(provider_profile="openai", **self.scope)
        self.assertNotIn("Published tool declarations", str(projection["payloads"]))

    def test_new_installation_publishes_in_old_and_new_session(self):
        original, _, _ = self.freeze()
        self.engine.tool_handlers["demo.beta"] = CountingTool("demo.beta")
        old, _, receipt = self.freeze()
        new, _, _ = self.freeze(scope={**self.scope, "session_id": "new"})
        self.assertEqual(old.schema_tool_names, original.schema_tool_names)
        self.assertFalse(receipt["pending"])
        self.assertEqual(old.exposure_modes["demo.beta"], "on_demand")
        self.assertEqual(new.exposure_modes["demo.beta"], "on_demand")

    def test_session_modes_wait_and_survive_restart_until_inventory_rebuild(self):
        initial, _, first = self.freeze(("old rule",))
        self.choose("demo.alpha", "on_demand")
        deferred, blocks, receipt = self.freeze(("old rule", "new rule"))
        self.assertEqual(receipt["compaction_generation"], first["compaction_generation"])
        self.assertIn("demo.alpha", deferred.schema_tool_names)
        self.assertIn("capability_search", deferred.schema_tool_names)
        self.assertTrue(receipt["pending"])
        self.assertEqual(blocks, ("old rule",))
        self.manager.close()
        self.manager = self.open_manager()
        restored, _, _ = self.freeze(("old rule", "new rule"))
        self.assertEqual(restored.published_contracts, deferred.published_contracts)
        # Quick toggles use the latest saved version, including a return to an old mode.
        self.choose("demo.alpha", "resident")
        self.choose("demo.alpha", "on_demand")
        self.choose("demo.alpha", "resident")
        resident, blocks, receipt = self.freeze(("old rule", "new rule"))
        self.assertEqual(resident.published_contracts, initial.published_contracts)
        self.assertEqual(receipt["compaction_generation"], first["compaction_generation"])
        self.assertEqual(blocks, ("old rule",))
        self.assertTrue(receipt["pending"])  # Only the new plugin rule remains pending.
        self.engine.tool_handlers["demo.beta"] = CountingTool("demo.beta")
        _, blocks, receipt = self.freeze(("old rule", "new rule"))
        self.assertEqual(blocks, ("old rule", "new rule"))
        self.assertFalse(receipt["pending"])

    def test_installation_rebuild_does_not_write_profile_preferences(self):
        from companion_v01.capabilities.configuration.storage import tool_exposure_config
        initial, _, _ = self.freeze()
        before = tool_exposure_config(base_dir=self.engine.capability_config_base_dir, profile_user_id="alice")
        self.engine.tool_handlers["demo.beta"] = CountingTool("demo.beta")
        after, _, receipt = self.freeze()
        self.assertEqual(tool_exposure_config(base_dir=self.engine.capability_config_base_dir, profile_user_id="alice"), before)
        self.assertEqual(after.published_contracts, initial.published_contracts)
        self.assertFalse(receipt["pending"])
        self.assertEqual(after.exposure_modes["demo.beta"], "on_demand")

    def test_pure_prompt_revocation_removes_old_system_rule_immediately(self):
        self.freeze(("rule A", "rule B"))
        _, blocks, receipt = self.freeze(("rule A", "new rule C"))
        self.assertEqual(blocks, ("rule A",))
        self.assertTrue(receipt["system_revocation_exception"])

    def test_fake_generation_cannot_replace_real_baseline(self):
        selection, _, _ = self.freeze()
        result = self.manager.resolve_tool_exposure_snapshot(snapshot={"contracts": {}, "plugin_blocks": []},
            scope=selection.capability_catalog.scope, compaction_generation=99, **self.scope)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "compaction_generation_changed")
        after, _, receipt = self.freeze()
        self.assertTrue(receipt["ok"])
        self.assertEqual(after.schema_tool_names, selection.schema_tool_names)

    def test_inventory_a_b_a_does_not_resurrect_earlier_modes_and_service_reads_latest(self):
        from companion_v01.tools.exposure.service import read_exposure_state
        original, _, _ = self.freeze()
        self.choose("demo.alpha", "catalog_only")
        self.engine.tool_handlers["demo.beta"] = CountingTool("demo.beta")
        b, _, _ = self.freeze()
        self.assertEqual(b.exposure_modes["demo.alpha"], "catalog_only")
        self.choose("demo.alpha", "on_demand")
        del self.engine.tool_handlers["demo.beta"]
        a_again, _, receipt = self.freeze()
        self.assertFalse(receipt["pending"])
        self.assertEqual(a_again.exposure_modes["demo.alpha"], "on_demand")
        self.assertNotEqual(original.exposure_modes, a_again.exposure_modes)
        self.manager.close()
        self.manager = self.open_manager()
        restored, _, _ = self.freeze()
        self.assertEqual(restored.exposure_modes, a_again.exposure_modes)
        self.engine._resolve_client_protocol_context = lambda context: None
        self.engine._resolve_capability_selection = lambda **scope: resolve_capability_selection(self.engine, **scope)
        state = read_exposure_state(self.engine, base_dir=self.engine.capability_config_base_dir, **self.scope)
        self.assertTrue(state["ok"], state)
        alpha = next(row for row in state["tools"] if row["id"] == "demo.alpha")
        self.assertEqual(alpha["currentMode"], "on_demand")
        self.assertFalse(alpha["pending"])
        self.choose("demo.alpha", "resident")
        held, _, receipt = self.freeze()
        self.assertTrue(receipt["pending"])
        self.assertEqual(held.exposure_modes["demo.alpha"], "on_demand")

    def test_public_contract_change_rebuilds_and_repeated_reads_do_not_write(self):
        original, _, _ = self.freeze()
        self.choose("demo.alpha", "catalog_only")
        self.engine.tool_handlers["demo.alpha"] = CountingTool("demo.alpha", revision="2")
        changed, _, receipt = self.freeze()
        self.assertFalse(receipt["pending"])
        self.assertEqual(changed.exposure_modes["demo.alpha"], "catalog_only")
        source = receipt["publication_source_id"]
        for _ in range(3):
            stable, _, again = self.freeze()
            self.assertEqual(again["publication_source_id"], source)
            self.assertEqual(stable.published_contracts, changed.published_contracts)

    def test_no_change_and_net_zero_keep_exact_snapshot(self):
        initial, _, _ = self.freeze()
        expected = deepcopy(initial.published_contracts)
        self.engine.tool_handlers["demo.beta"] = CountingTool("demo.beta")
        self.freeze()
        self.engine.tool_handlers.pop("demo.beta")
        final, _, receipt = self.freeze()
        self.assertEqual(final.published_contracts, expected)
        self.assertFalse(receipt["pending"])

    def test_concurrent_first_requests_share_one_published_snapshot(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        selection = resolve_capability_selection(self.engine,**self.scope)
        projection = self.manager.build_context_projection(provider_profile="openai",**self.scope)
        barrier = Barrier(2)
        def publish(rule):
            barrier.wait(timeout=3)
            return self.manager.resolve_tool_exposure_snapshot(snapshot={"contracts":{},"plugin_blocks":[rule]},
                scope=selection.capability_catalog.scope,compaction_generation=projection["compaction_generation"],**self.scope)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(publish,("rule-a","rule-b")))
        self.assertTrue(all(result["ok"] for result in results),results)
        self.assertEqual(sorted(result["status"] for result in results),["created","restored"])
        self.assertEqual(results[0]["snapshot"],results[1]["snapshot"])

    def test_text_only_baseline_cannot_poison_tool_enabled_context(self):
        projection = self.manager.build_context_projection(provider_profile="openai",**self.scope)
        _,_,receipt = freeze_for_projection(self.engine,None,projection,plugin_blocks=("text rule",),**self.scope)
        self.assertTrue(receipt["ok"],receipt)
        selected,blocks,_ = self.freeze(("tool rule",))
        self.assertIn("demo.alpha",selected.schema_tool_names)
        self.assertEqual(blocks,("tool rule",))

    def test_same_scope_across_namespaces_does_not_collide_with_legacy_source_id(self):
        # Simulate a legacy pre-fix tool-exposure record stored in an old standalone
        # desktop namespace without the resolved namespace digest in its source_id.
        legacy_scope = dict(profile_user_id="master", session_id="desktop_pet_next_old", character_pack_id="reimu")
        shared_scope = dict(profile_user_id="master", session_id="master", character_pack_id="reimu")
        shared_key = "shared-scope-hash-0001"
        legacy_system = self.manager._get_system_or_none(operation="test", **legacy_scope)
        self.assertIsNotNone(legacy_system)
        memcore = self.manager._memcore_module
        legacy_source_id = f"prompt-context:tool-exposure:{shared_key}:0"
        legacy_system.append_standalone_entry(memcore.TimelineEntryInput(
            source_id=legacy_source_id,
            kind="material.runtime_context.tool_exposure",
            origin=memcore.EntryOrigin.ENVIRONMENT,
            turn_role=None,
            semantic_text="Published tool declarations",
            payload={"snapshot": {"contracts": {}, "plugin_blocks": ["legacy-rule"], "inventory": "inv-1"}},
            timestamp=1700000000,
            memory_metadata={},
            annotation_status=memcore.AnnotationStatus.UNANNOTATED,
            retrieval_policy=memcore.RetrievalPolicy.NEVER,
            retrieval_visibility=memcore.RetrievalVisibility.NEVER,
            semanticize=False,
            prompt_visible=False,
            trust=memcore.EntryTrust.TRUSTED_INSTRUCTION,
            compatibility_role="material.runtime_context.tool_exposure",
        ))

        # Reading the new shared namespace with create=False must report awaiting_baseline.
        awaiting = self.manager.resolve_tool_exposure_snapshot(
            snapshot={}, scope=shared_key, compaction_generation=0, create=False, **shared_scope
        )
        self.assertTrue(awaiting["ok"], awaiting)
        self.assertEqual(awaiting["status"], "awaiting_baseline")

        # Creating in the shared namespace with the exact same scope & generation must succeed.
        created = self.manager.resolve_tool_exposure_snapshot(
            snapshot={"contracts": {}, "plugin_blocks": ["shared-rule"], "inventory": "inv-1"},
            scope=shared_key, compaction_generation=0, **shared_scope
        )
        self.assertTrue(created["ok"], created)
        self.assertEqual(created["status"], "created")
        self.assertNotEqual(created["publication_source_id"], legacy_source_id)

        # Restoring and rebuilding in the shared namespace stay isolated from the legacy namespace.
        restored = self.manager.resolve_tool_exposure_snapshot(
            snapshot={"contracts": {}, "plugin_blocks": ["other"], "inventory": "inv-1"},
            scope=shared_key, compaction_generation=0, **shared_scope
        )
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(restored["status"], "restored")
        self.assertEqual(restored["snapshot"]["plugin_blocks"], ["shared-rule"])

        rebuilt = self.manager.resolve_tool_exposure_snapshot(
            snapshot={"contracts": {}, "plugin_blocks": ["shared-rule-v2"], "inventory": "inv-2"},
            scope=shared_key, compaction_generation=0, **shared_scope
        )
        self.assertTrue(rebuilt["ok"], rebuilt)
        self.assertEqual(rebuilt["status"], "rebuilt")
        self.assertTrue(rebuilt["publication_source_id"].endswith(":publication:1"))

        # Existing legacy namespace continues using its legacy baseline chain seamlessly.
        legacy_restored = self.manager.resolve_tool_exposure_snapshot(
            snapshot={"contracts": {}, "plugin_blocks": ["ignored"], "inventory": "inv-1"},
            scope=shared_key, compaction_generation=0, **legacy_scope
        )
        self.assertTrue(legacy_restored["ok"], legacy_restored)
        self.assertEqual(legacy_restored["status"], "restored")
        self.assertEqual(legacy_restored["publication_source_id"], legacy_source_id)
        self.assertEqual(legacy_restored["snapshot"]["plugin_blocks"], ["legacy-rule"])

    def test_private_scope_alias_does_not_collide_with_standalone_desktop_namespace(self):
        from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy, private_turn_scope
        from companion_v01.conversation.references import ConversationReferenceAuthority

        desktop_scope = dict(profile_user_id="master", session_id="desktop_pet_next_demo", character_pack_id="reimu")
        # First freeze under standalone desktop namespace (shared private memory off).
        standalone_sel, standalone_blocks, standalone_receipt = self.freeze(("standalone-rule",), scope=desktop_scope)
        self.assertTrue(standalone_receipt["ok"], standalone_receipt)

        # Now turn on shared private memory: @memory_scope routes the same desktop
        # coordinates to ('master', 'master', 'reimu'), while capability_catalog.scope
        # is still keyed by the physical desktop session_id.
        refs = ConversationReferenceAuthority(Path(self.temp.name) / "refs.key", instance_id="test")
        policy = OwnerPrivateSessionPolicy(enabled=True, master_qq="10001", references=refs, manager=self.manager)
        self.engine.owner_private_policy = policy
        self.engine._resolve_payload_character_pack_id = lambda payload: str(payload.get("character_pack_id") or "")
        payload = {
            "real_user_id": "master",
            "user_id": "desktop_pet_next_demo",
            "character_pack_id": "reimu",
            "client_mode": "desktop_pet",
        }
        policy.stamp_desktop(payload, owner_authenticated=True, character="reimu")
        with private_turn_scope(self.engine, payload):
            shared_sel, shared_blocks, shared_receipt = self.freeze(("shared-rule",), scope=desktop_scope)
        self.assertTrue(shared_receipt["ok"], shared_receipt)
        self.assertEqual(shared_blocks, ("shared-rule",))
        self.assertEqual(shared_sel.schema_tool_names, standalone_sel.schema_tool_names)
        self.assertNotEqual(shared_receipt["publication_source_id"], standalone_receipt["publication_source_id"])

        # After restart, shared private scope restores its own baseline cleanly.
        self.manager.close()
        self.manager = self.open_manager()
        policy.manager = self.manager
        with private_turn_scope(self.engine, payload):
            reopened_sel, reopened_blocks, reopened_receipt = self.freeze(("shared-rule", "new-rule"), scope=desktop_scope)
        self.assertTrue(reopened_receipt["ok"], reopened_receipt)
        self.assertEqual(reopened_blocks, ("shared-rule",))
        self.assertEqual(reopened_sel.published_contracts, shared_sel.published_contracts)


class ExposureSnapshotMemoTests(unittest.TestCase):
    def test_same_generation_baseline_is_read_once(self):
        calls = []

        class Manager:
            def resolve_tool_exposure_snapshot(self, **kwargs):
                calls.append(kwargs)
                return {
                    "ok": True,
                    "status": "created",
                    "snapshot": {"contracts": {}, "plugin_blocks": []},
                    "compaction_generation": 3,
                }

        engine = SimpleNamespace(memcore_manager=Manager())
        projection = {"compaction_generation": 3}
        scope = dict(plugin_blocks=(), profile_user_id="p", session_id="s", character_pack_id="c")
        freeze_for_projection(engine, None, projection, **scope)
        freeze_for_projection(engine, None, projection, **scope)

        self.assertEqual(len(calls), 1)

    def test_new_generation_reads_again(self):
        calls = []

        class Manager:
            def resolve_tool_exposure_snapshot(self, **kwargs):
                calls.append(kwargs)
                return {"ok": True, "status": "created", "snapshot": {"contracts": {}, "plugin_blocks": []},
                        "compaction_generation": kwargs["compaction_generation"]}

        engine = SimpleNamespace(memcore_manager=Manager())
        scope = dict(plugin_blocks=(), profile_user_id="p", session_id="s", character_pack_id="c")
        freeze_for_projection(engine, None, {"compaction_generation": 3}, **scope)
        freeze_for_projection(engine, None, {"compaction_generation": 4}, **scope)

        self.assertEqual([call["compaction_generation"] for call in calls], [3, 4])
