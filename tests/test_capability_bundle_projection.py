"""Full load closures publish as one real MemCore entry, never per dependency."""
import json
from unittest import TestCase, mock

from tests import test_tool_exposure_memcore as support
from companion_v01.memcore_integration.projection.tool_instructions import KIND


class CapabilityBundleProjectionTests(TestCase):
    def setUp(self):
        fixture = support.ToolExposureMemcoreTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.manager, self.scope = fixture.manager, fixture.scope

        self.system = self.manager._get_system_or_none(operation="test", **self.scope)
        opened = self.manager.begin_input_turn({"source_id": "bundle-input", "raw_text": "do it"}, **self.scope)
        self.assertTrue(opened["ok"], opened)
        self.turn = opened["turn_id"]
        self.bundle = {
            "kind": "capability_bundle", "capability_id": "capability_bundle",
            "members": [
                {"kind": "skill", "id": "demo", "revision": "s1", "content": "# Complete demo\nALL INSTRUCTIONS"},
                {"kind": "tool", "id": "demo.tool", "revision": "t1", "content": "declare function demo(args: {text: string}): unknown;"},
            ],
        }
        self.bundle["content"] = "Loaded instructions; no permission granted.\n" + "\n\n".join(
            item["content"] for item in self.bundle["members"])

    def append(self, bundle=None):
        return self.manager.append_tool_instructions(
            documents=[bundle if bundle is not None else self.bundle], anchor_source_id="bundle-input",
            client_mode="desktop_pet", **self.scope)

    def entries(self):
        return [entry for entry in self.system.store.list_prompt_visible_entries(namespace=self.system.namespace)
                if entry.kind == KIND]

    def test_complete_bundle_single_append_verbatim_with_member_index(self):
        original = self.system.append_entry
        with mock.patch.object(self.system, "append_entry", wraps=original) as append:
            receipt = self.append()
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(append.call_count, 1)
        self.assertEqual(len(self.entries()), 1)
        entry = self.entries()[0]
        self.assertEqual(entry.semantic_text, self.bundle["content"])
        self.assertEqual(entry.payload["loaded_capabilities"], [
            {key: member[key] for key in ("kind", "id", "revision")} for member in self.bundle["members"]])
        self.assertNotIn("input_schema", entry.semantic_text)
        for profile in ("native_openai", "native_anthropic", "openai_responses"):
            view = self.manager.build_context_projection(provider_profile=profile,
                tool_instruction_client_mode="desktop_pet", **self.scope)
            self.assertTrue(view["ok"], view)
            text = json.dumps(view["payloads"], ensure_ascii=False)
            self.assertIn("ALL INSTRUCTIONS", text)
            self.assertIn("declare function", text)

    def test_bundle_write_failure_does_not_publish_any_member(self):
        with mock.patch.object(self.system, "append_entry", side_effect=OSError("private message")):
            receipt = self.append()
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["source_ids"], [])
        self.assertEqual(self.entries(), [])
        self.assertNotIn("private message", json.dumps(receipt))

    def test_bundle_follows_real_batch_trace_into_provider_history(self):
        from companion_v01.engine_services.tool_trace import ToolTraceMixin
        from companion_v01.memcore_integration.projection.tool_history import ToolHistoryProjectionMixin
        from companion_v01.memcore_integration.writes.turns import MemoryTurnHostMixin
        from pathlib import Path
        from companion_v01.skills.registry import SkillRegistry
        from companion_v01.tools.contracts import ToolExecutionContext
        from companion_v01.tools.handlers.skills import LoadSkillToolHandler
        from companion_v01.tools.exposure.resolution import resolve_capability_selection
        from tests.test_skill_runtime import _write_skill
        from companion_v01.tools.protocol.invocation import TOOL_INVOCATION_ID_FIELD, TOOL_SOURCE_FIELD

        class Host(ToolTraceMixin, ToolHistoryProjectionMixin, MemoryTurnHostMixin):
            pass

        host = Host()
        host.__dict__.update(vars(self.fixture.engine))
        root = Path(self.fixture.temp.name)
        _write_skill(root / "managed", "demo", "Demo workflow.", "# Complete demo\nALL INSTRUCTIONS",
            required_tools=["demo.alpha"])
        registry = SkillRegistry(bundled_root=root / "bundled", managed_root=root / "managed",
            execution_workspace_root=root / "execution")
        handler = LoadSkillToolHandler(registry=registry)
        host.tool_handlers["load_skill"] = handler
        selection = resolve_capability_selection(host, **self.scope)
        call = {"type": "load_skill", "name": "demo",
            TOOL_INVOCATION_ID_FIELD: "bundle-load", TOOL_SOURCE_FIELD: "native_openai"}
        result = handler.execute(call=call, context=ToolExecutionContext(**self.scope, now_ts=1,
            visual_payload={}, client_mode="desktop_pet", capability_selection=selection))
        self.assertEqual(len(result.tool_instruction_documents), 1, result.followup_context)
        self.assertEqual({(m["kind"], m["id"]) for m in result.tool_instruction_documents[0]["members"]},
            {("skill", "demo"), ("tool", "demo.alpha")})
        items = [(call, result, result.followup_context)]
        sources, failure = host._record_memcore_tool_batch(items=items, **self.scope, now_ts=1,
            current_user_source_id="bundle-input", memcore_turn_id=self.turn, recorded_tool_call_ids=set())
        self.assertIsNone(failure)
        self.assertEqual(len(self.entries()), 1)
        history = []
        projected = host._append_tool_history_batch(tool_history_turns=history, items=items,
            trace_source_ids=sources, **self.scope, memcore_turn_id=self.turn,
            current_user_source_id="bundle-input", provider_profile="native_openai")
        self.assertTrue(projected["ok"], projected)
        wire = json.dumps(history, ensure_ascii=False)
        self.assertIn("ALL INSTRUCTIONS", wire)
        self.assertIn("declare function", wire)
        self.assertNotIn("input_schema", wire)

    def test_invalid_or_incomplete_package_rejected_before_append(self):
        malformed = [
            {**self.bundle, "members": []},
            {**self.bundle, "content": "# Complete demo\nALL INSTRUCTIONS"},
            {**self.bundle, "members": [*self.bundle["members"], self.bundle["members"][0]]},
        ]
        for bundle in malformed:
            with self.subTest(bundle=bundle), mock.patch.object(self.system, "append_entry") as append:
                receipt = self.append(bundle)
                self.assertFalse(receipt["ok"])
                append.assert_not_called()
        self.assertEqual(self.entries(), [])

    def test_same_bundle_reuses_current_generation_but_other_client_cannot_see_it(self):
        first = self.append()
        second = self.append()
        self.assertEqual(second["items"][0]["status"], "already_visible")
        self.assertEqual(first["source_ids"], second["source_ids"])
        view = self.manager.build_context_projection(provider_profile="native_openai",
            tool_instruction_client_mode="qq_text", **self.scope)
        self.assertNotIn(first["source_ids"][0], view["source_ids"])
