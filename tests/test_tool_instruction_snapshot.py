"""Real SQLite instructions survive tool folding, not a context generation change."""
import json
from dataclasses import replace
from unittest import TestCase, mock

from tests import test_tool_exposure_memcore as exposure_support
from companion_v01.memcore_integration.projection.tool_instructions import KIND
from companion_v01.memcore_integration.contracts import resolve_memcore_provider_profile


class ToolInstructionSnapshotTests(TestCase):
    def setUp(self):
        self.fixture = exposure_support.ToolExposureMemcoreTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.manager = self.fixture.manager
        self.scope = self.fixture.scope
        self.system = self.manager._get_system_or_none(operation="test", **self.scope)
        self.system.config.operation_projection_policy = "compact_after_terminal"
        opened = self.manager.begin_input_turn({"source_id": "input", "raw_text": "do it"}, **self.scope)
        self.assertTrue(opened["ok"], opened)
        self.turn = opened["turn_id"]
        self.doc = {"capability_id": "demo.alpha", "description": "alpha", "input_schema": {
            "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
            "usage_guide": "exact guide", "execution_constraints": {"approval": True}}

    def append(self, documents=None, client_mode="", anchor="input"):
        return self.manager.append_tool_instructions(documents=documents if documents is not None else [self.doc],
            anchor_source_id=anchor, client_mode=client_mode, **self.scope)

    def view(self, profile="native_openai", client_mode=""):
        return self.manager.build_context_projection(provider_profile=profile,
            tool_instruction_client_mode=client_mode, **self.scope)

    def test_complete_document_is_separate_visible_and_deduplicated_across_restart(self):
        first = self.append()
        self.assertEqual(first["items"][0]["status"], "loaded", first)
        for profile in ("native_openai", "native_anthropic", "openai_responses"):
            view = self.view(profile)
            self.assertTrue(view["ok"], view)
            content = json.dumps(view["payloads"], ensure_ascii=False)
            self.assertIn("exact guide", content)
            self.assertIn("execution_constraints", content)
            self.assertIn(first["source_ids"][0], view["source_ids"])
        self.manager.close()
        self.manager = self.fixture.open_manager()
        opened = self.manager.begin_input_turn({"source_id": "input2", "raw_text": "continue"}, **self.scope)
        self.assertTrue(opened["ok"], opened)
        self.assertEqual(self.append(anchor="input2")["items"][0]["status"], "already_visible")

    def test_client_and_session_scopes_and_changed_contract_are_independent(self):
        desktop = self.append(client_mode="desktop_pet")
        qq = self.append(client_mode="qq_text")
        self.assertNotEqual(desktop["source_ids"], qq["source_ids"])
        view = self.view(client_mode="desktop_pet")
        self.assertIn(desktop["source_ids"][0], view["source_ids"])
        self.assertNotIn(qq["source_ids"][0], view["source_ids"])
        changed = self.append([{**self.doc, "description": "alpha v2"}], client_mode="desktop_pet")
        self.assertEqual(changed["items"][0]["status"], "loaded")
        other = self.manager.build_context_projection(provider_profile="native_openai", **{**self.scope, "session_id": "sibling"})
        self.assertNotIn(changed["source_ids"][0], other.get("source_ids", []))

    def test_generation_filter_preserves_sources_and_surface_alignment(self):
        first = self.append()
        original_generations = self.system.store.get_conversation_generations
        def next_generation(**kw):
            compaction, projection = original_generations(**kw)
            return compaction + 1, projection
        # Retain the raw suffix deliberately: expiry cannot depend on whether
        # the compactor happened to consume this particular material entry.
        projection = self.system.build_context_projection(provider_profile=resolve_memcore_provider_profile("native_openai"))
        filtered = self.manager._serialize_context_projection(replace(projection,
            compaction_generation=projection.compaction_generation + 1))
        self.assertNotIn(first["source_ids"][0], filtered["source_ids"])
        self.assertIn("input", filtered["source_ids"])
        with mock.patch.object(self.system.store, "get_conversation_generations", side_effect=next_generation):
            surface = self.manager.build_context_surface(provider_profile="native_openai", current_source_id="input", **self.scope)
        self.assertTrue(surface["ok"], surface)
        groups = surface["message_source_ids"]
        self.assertNotIn(first["source_ids"][0], [s for group in groups for s in group])
        self.assertEqual(len(groups), len(surface["message_projection_metadata"]))
        self.assertEqual(len(groups), len(surface["messages"]))
        self.assertIsNotNone(self.system.store.get_entry(namespace=self.system.namespace, source_id=first["source_ids"][0]))

    def test_real_load_postlude_enters_tool_followup_and_survives_terminal_folding(self):
        from companion_v01.engine_services.tool_trace import ToolTraceMixin
        from companion_v01.memcore_integration.projection.tool_history import ToolHistoryProjectionMixin
        from companion_v01.memcore_integration.writes.turns import MemoryTurnHostMixin
        from companion_v01.tools.contracts import ToolExecutionContext
        from companion_v01.tools.exposure.resolution import resolve_capability_selection
        from companion_v01.tools.protocol.invocation import TOOL_INVOCATION_ID_FIELD, TOOL_SOURCE_FIELD
        class Host(ToolTraceMixin, ToolHistoryProjectionMixin, MemoryTurnHostMixin):
            pass
        host = Host()
        host.__dict__.update(vars(self.fixture.engine))
        selection = resolve_capability_selection(host, **self.scope)
        call = {"type": "capability_load", "capability_ids": ["demo.alpha"],
            TOOL_INVOCATION_ID_FIELD: "load1", TOOL_SOURCE_FIELD: "native_openai"}
        result = selection.resolved_handlers["capability_load"].execute(call=call,
            context=ToolExecutionContext(**self.scope, now_ts=1, visual_payload={}, client_mode="desktop_pet"))
        self.assertNotIn("input_schema", result.followup_context)
        bundle = result.tool_instruction_documents[0]
        self.assertEqual(bundle["kind"], "capability_bundle")
        self.assertEqual(bundle["members"][0]["id"], "demo.alpha")
        self.assertIn("text: string", bundle["content"])
        items = [(call, result, result.followup_context)]
        sources, failure = host._record_memcore_tool_batch(items=items, **self.scope, now_ts=1,
            current_user_source_id="input", memcore_turn_id=self.turn, recorded_tool_call_ids=set())
        self.assertIsNone(failure)
        self.assertEqual(len(sources), 3)
        history = []
        projection = host._append_tool_history_batch(tool_history_turns=history, items=items,
            trace_source_ids=sources, **self.scope, memcore_turn_id=self.turn,
            current_user_source_id="input", provider_profile="native_openai")
        self.assertTrue(projection["ok"], projection)
        self.assertIn("text: string", json.dumps(history, ensure_ascii=False))
        # A genuinely long second tool result folds at terminal; the independent
        # instruction postlude must remain whole in the same generation.
        self.manager.record_tool_batch(turn_id=self.turn, exchanges=[{"tool_call_id":"long2",
            "tool_name":"demo_alpha", "tool_input":{"text":"ok"}, "result":"long result " * 3000}], **self.scope)
        generation = self.view(client_mode="desktop_pet")["compaction_generation"]
        completed = self.manager.complete_input_turn(turn_id=self.turn,
            assistant_record={"source_id":"done", "content":"done"}, memory_metadata={},
            provider_profile="native_openai", provider_projection={"role":"assistant", "content":"done"}, **self.scope)
        self.assertTrue(completed["ok"], completed)
        after = self.view(client_mode="desktop_pet")
        self.assertEqual(after["compaction_generation"], generation)
        self.assertIn(sources[-1], after["source_ids"])
        self.assertIn("text: string", json.dumps(after["payloads"], ensure_ascii=False))
        self.assertIn("compact_reloadable", json.dumps(after["payloads"]))

    def test_manager_upgrade_requests_same_full_document_without_native_promotion(self):
        from companion_v01.tools.contracts import ToolExecutionContext
        from companion_v01.tools.exposure.session_preferences import bind_cabinet_handler
        from companion_v01.tools.exposure.projection import apply_exposure_modes
        from companion_v01.tools.exposure.resolution import resolve_capability_selection
        engine = self.fixture.engine
        selected = apply_exposure_modes(resolve_capability_selection(engine, **self.scope), {"demo.alpha":"on_demand"})
        selected = bind_cabinet_handler(selected, base_dir=engine.capability_config_base_dir,
            storage_profile_user_id="alice", memory_coordinates=self.scope, published_modes=selected.exposure_modes)
        result = selected.resolved_handlers["manage_tool_exposure"].execute(
            call={"type":"manage_tool_exposure", "action":"set", "capability_ids":["demo.alpha"], "mode":"resident"},
            context=ToolExecutionContext(profile_user_id="alice", session_id="s", now_ts=1, visual_payload={}, capability_selection=selected))
        bundle = result.tool_instruction_documents[0]
        self.assertEqual(bundle["kind"], "capability_bundle")
        self.assertEqual(bundle["members"][0]["id"], "demo.alpha")
        self.assertIn("text: string", bundle["content"])
        self.assertNotIn("input_schema", result.followup_context)
        self.assertEqual(selected.exposure_modes["demo.alpha"], "on_demand")

    def test_missing_anchor_and_partial_write_failure_do_not_claim_success(self):
        self.assertEqual(self.append(anchor="missing")["reason"], "tool_instruction_anchor_required")
        original = self.system.append_entry
        def fail_one(entry, **kw):
            if entry.kind == KIND and entry.payload["capability_id"] == "demo.beta":
                raise OSError("do not expose private detail")
            return original(entry, **kw)
        with mock.patch.object(self.system, "append_entry", side_effect=fail_one):
            result = self.append([self.doc, {**self.doc, "capability_id": "demo.beta"}])
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual([item["status"] for item in result["items"]], ["loaded", "failed"])
        self.assertNotIn("private detail", json.dumps(result))
        self.assertEqual(self.append()["items"][0]["status"], "already_visible")
