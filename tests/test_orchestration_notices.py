import unittest

from companion_v01.tools.orchestration.notices import build_workspace_notice
from companion_v01.tools.orchestration.workspace import (
    OrchestrationWorkspaceScope, OrchestrationWorkspaceStore,
)


class WorkspaceNoticeTests(unittest.TestCase):
    def test_metadata_only_and_bounded_index_not_data_truncation(self):
        store = OrchestrationWorkspaceStore()
        scope = OrchestrationWorkspaceScope(session_id="one")
        self.assertIsNone(build_workspace_notice(store, scope))
        for i in range(25):
            store.set(scope, f"key{i}", {"secret_body": "NEVER_IN_NOTICE"})
        notice = build_workspace_notice(store, scope)
        self.assertNotIn("NEVER_IN_NOTICE", notice["content"])
        self.assertNotIn("secret_body", notice["content"])
        self.assertIn('"omitted_entries":1', notice["content"])
        self.assertIn("workspace.list()", notice["content"])
        self.assertEqual(store.get(scope, "key24"), {"secret_body": "NEVER_IN_NOTICE"})

    def test_real_request_scope_and_execution_ceiling(self):
        from types import SimpleNamespace
        from companion_v01.prompts.contracts import ContextRequest
        from companion_v01.prompts.context.orchestration import prepare_workspace_notice
        from companion_v01.tools.exposure.resolution import resolve_capability_selection
        from tests.test_capability_recovery import CountingTool
        from pathlib import Path
        from dataclasses import replace
        import tempfile
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        catalog_engine = SimpleNamespace(
            tool_handlers={"capability_exec": CountingTool("capability_exec")},
            capability_config_base_dir=Path(temp.name),
        )
        selection = resolve_capability_selection(catalog_engine, profile_user_id="owner", session_id="one")
        exposure = SimpleNamespace(capability_selection=selection)
        request = ContextRequest(session_id="one", user_message="", recent_raw=[],
                                 confirmed_snippets=[], now_ts=1, profile_user_id="owner")
        store = OrchestrationWorkspaceStore()
        engine = SimpleNamespace(orchestration_workspaces=store,
                                 instance_context=SimpleNamespace(instance_id="bot"))
        store.set(OrchestrationWorkspaceScope(bot_id="bot", profile_user_id="owner", session_id="one"),
                  "saved", "BODY_NOT_VISIBLE")
        notice = prepare_workspace_notice(engine, request, exposure, allow_tool_call=True)
        self.assertIn("saved", notice["content"])
        self.assertNotIn("BODY_NOT_VISIBLE", notice["content"])
        self.assertIsNone(prepare_workspace_notice(engine, request, exposure, allow_tool_call=False))
        exposure.capability_selection = replace(selection, execution_allowlist=frozenset())
        self.assertIsNone(prepare_workspace_notice(engine, request, exposure, allow_tool_call=True))

    def test_cross_compaction_no_mutation_and_scope_isolation(self):
        store = OrchestrationWorkspaceStore()
        scope = OrchestrationWorkspaceScope(session_id="one")
        store.set(scope, "remembered", [1, 2, 3])
        before = build_workspace_notice(store, scope)
        after = build_workspace_notice(store, scope)
        self.assertEqual(before, after)
        self.assertIsNone(build_workspace_notice(
            store, OrchestrationWorkspaceScope(session_id="other")))
        self.assertEqual(store.get(scope, "remembered"), [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
