"""The on-demand directory shares one confirmed discovery read, not execution authority."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import config
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.prompts.context.environment import resolve_environment
from companion_v01.prompts.context.memory_projection import MemoryProjectionView
from companion_v01.prompts.context.tool_context import ToolContext
from companion_v01.prompts.contracts import ContextRequest
from companion_v01.skills.registry import SkillRegistry
from companion_v01.tools.contracts import ToolExecutionContext
from tests.support.memcore import _PromptContextMemcoreManager
from tests.test_capability_exposure import CountingTool


class PromptSkillSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.registry, self.markdown = self.make_registry("first", "Old routing.")
        self.engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        self.engine.resource_manifest = None
        self.engine.capability_config_base_dir = self.root / "config"
        self.engine.tool_handlers = {"load_skill": CountingTool("load_skill")}
        self.engine.skill_registry = self.registry
        self.engine.memcore_manager = _PromptContextMemcoreManager({})
        self.engine.llm = SimpleNamespace(chat_supports_native_tools=lambda **_kw: True)
        self.engine.store = SimpleNamespace(
            list_attachment_inbox_items=lambda **_kw: [], list_generated_files=lambda **_kw: [],
        )
        self.enterContext(patch.object(config, "MEMORY_BACKEND", "memcore"))

    def make_registry(self, directory, description):
        root = self.root / directory
        markdown = root / "bundled" / "routing" / "SKILL.md"
        markdown.parent.mkdir(parents=True)
        markdown.write_bytes(self.package(description))
        return SkillRegistry(bundled_root=markdown.parent.parent, managed_root=root / "managed",
                             execution_workspace_root=root), markdown

    @staticmethod
    def package(description, body="Fixture instruction body."):
        return f"---\nname: routing\ndescription: {description}\n---\n\n{body}\n".encode()

    def request(self, state=None):
        return ContextRequest(
            session_id="fixture-session", profile_user_id="fixture-owner", user_message="fixture", now_ts=100,
            recent_raw=[], confirmed_snippets=[], enable_native_tools=True, allow_tool_call=True,
            client_context=self.engine._resolve_client_protocol_context({"client_mode": "desktop_pet"}),
            request_projection_state=state,
        )

    def prepare(self, *, state=None):
        request = self.request(state)
        projection = MemoryProjectionView(
            excluded_prompt_sources=set(), current_record={}, current_source_id="input", current_message_text="fixture",
            raw_records=[], provider_projection={"ok": True, "compaction_generation": 1, "history_turns": [],
                                                  "active_turn_messages": []}, projection_read_active=True,
            projection_migration_window=False, projection_authoritative=True, projection_recovery_failure=None,
            event_timeline_authoritative=True,
        )
        context = ToolContext(self.engine, request, resolve_environment(self.engine, request), projection)
        self.assertIsNone(context.prepare())
        return context

    def test_one_scan_per_assembly_and_even_same_size_mtime_update_is_fresh_next_round(self):
        state = {}
        with patch.object(self.registry, "snapshot", wraps=self.registry.snapshot) as scan:
            first = self.prepare(state=state)
            scan.assert_called_once_with()
            self.assertIn("skill:routing：Old routing.", first.catalog_source_content)
            self.assertIsNone(first._prompt_skill_sample)
            self.assertNotIn("prompt_skill_sample", state)
            stat = self.markdown.stat()
            self.assertEqual(len(self.package("New routing.")), stat.st_size)
            self.markdown.write_bytes(self.package("New routing."))
            os.utime(self.markdown, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            second = self.prepare(state=state)
            self.assertEqual(scan.call_count, 2)
        self.assertIn("skill:routing：New routing.", second.catalog_source_content)
        self.assertNotEqual(first.capability_selection.capability_catalog.revision,
                            second.capability_selection.capability_catalog.revision)
        self.assertEqual(first.native_tools, second.native_tools)

    def test_compaction_rebuilds_catalog_with_fresh_registry_without_changing_old_load_behavior(self):
        with patch.object(self.registry, "snapshot", wraps=self.registry.snapshot) as scan:
            context = self.prepare()
            scan.assert_called_once_with()
        old_selection = context.capability_selection
        old_loader = old_selection.resolved_handlers["capability_load"]
        execute_context = ToolExecutionContext(profile_user_id="fixture-owner", session_id="fixture-session",
            now_ts=100, visual_payload={}, capability_selection=old_selection)
        tool_call = {"type": "capability_load", "capability_ids": ["skill:routing"]}
        loaded = old_loader.execute(call=tool_call, context=execute_context)
        self.assertEqual(loaded.stream_events[0]["status"], "succeeded")
        self.assertEqual(len(loaded.tool_instruction_documents), 1)
        member, = loaded.tool_instruction_documents[0]["members"]
        self.assertEqual((member["kind"], member["id"]), ("skill", "routing"))
        self.assertIn("Fixture instruction body.", member["content"])

        self.markdown.write_bytes(self.package("Old routing.", body="Updated instruction body."))
        updated = old_loader.execute(call=tool_call, context=execute_context)
        self.assertIn("Updated instruction body.", updated.tool_instruction_documents[0]["members"][0]["content"])

        # Removing the package revokes it. A broken file in an installed package
        # is deliberately treated differently by the existing last-good policy.
        self.markdown.unlink()
        self.markdown.parent.rmdir()
        revoked = old_loader.execute(call=tool_call, context=execute_context)
        self.assertEqual(revoked.tool_instruction_documents, [])
        self.assertEqual(revoked.stream_events[0]["status"], "failed")

        replacement, _ = self.make_registry("generation-two", "Replacement routing.")
        self.engine.skill_registry = replacement
        context.projection.provider_projection["compaction_generation"] = 2
        with patch.object(replacement, "snapshot", wraps=replacement.snapshot) as scan:
            context.synchronize_catalog()
            scan.assert_called_once_with()
        self.assertEqual(context.exposure_lifecycle["compaction_generation"], 2)
        self.assertIn("skill:routing：Replacement routing.", context.catalog_source_content)
        self.assertIsNone(context._prompt_skill_sample)

    def test_identity_mismatch_reads_replacement_registry_instead_of_using_discovery_sample(self):
        replacement, _ = self.make_registry("different", "Replacement routing.")
        with (patch.object(self.engine, "_get_skill_registry", side_effect=(self.registry, replacement)),
              patch.object(replacement, "snapshot", wraps=replacement.snapshot) as scan):
            context = self.prepare()
            scan.assert_called_once_with()
        self.assertIn("skill:routing：Replacement routing.", context.catalog_source_content)
        self.assertNotIn("Old routing.", context.catalog_source_content)

    def test_degraded_last_good_and_failed_discovery_preserve_the_renderer_read(self):
        self.registry.snapshot()
        self.markdown.write_bytes(b"no frontmatter")
        with patch.object(self.registry, "snapshot", wraps=self.registry.snapshot) as scan:
            degraded = self.prepare()
            self.assertEqual(scan.call_count, 2)
        self.assertIn("skill:routing：Old routing.", degraded.catalog_source_content)
        self.assertIn("1 项继续使用上一有效版本", degraded.catalog_source_content)

        self.markdown.write_bytes(self.package("Recovered routing."))
        current_snapshot = self.registry.snapshot()
        with patch.object(self.registry, "snapshot", side_effect=(OSError("transient"), current_snapshot)) as scan:
            recovered = self.prepare()
            self.assertEqual(scan.call_count, 2)
        self.assertIn("skill:routing：Recovered routing.", recovered.catalog_source_content)
        self.assertNotIn("热重载诊断", recovered.catalog_source_content)
