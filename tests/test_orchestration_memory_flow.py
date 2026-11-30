"""Real V8 -> bridge -> memory handlers -> MemCore navigation integration.

No model or external service is involved. This tests result filtering at the
program boundary, not a claim about final provider wire publication.
"""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import config
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.memcore_integration.retrieval.navigation import MemcoreTimelineToolService
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.memory import (
    BrowseMemoryToolHandler, OpenMemoryToolHandler, ReadMemoryTimelineToolHandler,
)
from companion_v01.tools.orchestration.bridge import OrchestrationBridge
from companion_v01.tools.orchestration.runtime import execute
from companion_v01.tools.orchestration.workspace import (
    OrchestrationWorkspaceScope, OrchestrationWorkspaceStore,
)


class OrchestrationMemoryFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        backend = patch.object(config, "MEMORY_BACKEND", "memcore")
        backend.start()
        self.addCleanup(backend.stop)
        self.manager = MemcoreManager(
            backend="memcore", storage_path=Path(temp.name) / "memory.db",
            visible_scope="conversation", enable_flavor=False, shadow_compare=False,
            retrieval_mode="navigation", embedding_provider=None, llm=object(),
        )
        self.addCleanup(self.manager.close)
        self.scope = dict(profile_user_id="master", session_id="memory-flow", character_pack_id="fixture")
        self.system = self.manager._get_system(**self.scope)
        self.context = ToolExecutionContext(
            **self.scope, now_ts=1700000900, visual_payload={},
            result_consumer="program", client_mode="desktop_pet",
        )
        service = MemcoreTimelineToolService(legacy_service=None, memcore_manager=self.manager)
        self.handlers = {cls.tool_type: cls(timeline_service=service) for cls in (
            BrowseMemoryToolHandler, OpenMemoryToolHandler, ReadMemoryTimelineToolHandler,
        )}
        self.reference_store = HostJobStore(Path(temp.name) / "jobs.db")
        for handler in self.handlers.values():
            handler.reference_store = self.reference_store
        for i in range(3):
            source = f"private-source-{i}"
            self.system.store.add_message(
                namespace=self.system.namespace, source_id=source, role="user",
                content=f"needle evidence {i}; " + "irrelevant material " * 100,
                timestamp=1700000000 + i * 60, annotation_status="accepted_host",
                memory_metadata={"topic_terms": ["needle"]},
            )
            self.system.store.add_summary(namespace=self.system.namespace, record={
                "summary_id": f"private-summary-{i}", "timestamp": 1700000000 + i * 60,
                "memory_title": f"needle card {i}", "diary_summary": "navigation fixture",
                "source_ids": [source], "memory_metadata": {"topic_terms": ["needle"]},
            })
        self.calls = []
        self.raw_results = []
        self.workspace = OrchestrationWorkspaceStore()
        self.workspace_scope = OrchestrationWorkspaceScope(bot_id="fixture-bot", **self.scope)

    async def invoke(self, request):
        self.calls.append((request.tool_name, dict(request.arguments)))
        handler = self.handlers[request.tool_name]
        call = handler.normalize_call({"type": request.tool_name, **request.arguments})
        self.assertIsNotNone(call)
        result = handler.execute(call=call, context=self.context)
        self.raw_results.append(result)
        return result

    async def test_real_memory_pages_expand_and_filter_then_resume_from_workspace(self):
        bridge = OrchestrationBridge(invoke_tool=self.invoke)
        result = await execute('''
            let args = {keywords: ["needle"], page_size: 1};
            const selected = [];
            let pages = 0;
            do {
                const page = await tools.call("browse_memory", args);
                if (page.kind !== "ok") throw new Error(JSON.stringify(page));
                pages++;
                for (const card of page.data.cards) {
                    const opened = await tools.call("open_memory", {memory_id: card.memory_id, view: "sources"});
                    if (opened.kind !== "ok") throw new Error(JSON.stringify(opened));
                    if (!opened.data.sources) throw new Error("opened shape: " + JSON.stringify(opened.data));
                    const source = opened.data.sources[0].source_id;
                    const expanded = await tools.call("read_memory_timeline", {
                        anchor_source_id: source, before_turns: 1, after_turns: 1
                    });
                    if (expanded.kind !== "ok") throw new Error(JSON.stringify(expanded));
                    selected.push({memory_id: card.memory_id, source_id: source});
                }
                args = page.data.next_cursor ? {cursor: page.data.next_cursor} : null;
            } while (args && pages < 5);
            await workspace.set("selected", selected);
            return {pages, ids: selected.map(x => x.memory_id)};
        ''', bridge.handle_request, workspace_transaction=self.workspace.begin_transaction(
            self.workspace_scope, execution_id="memory-search"))
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.value["pages"], 3)
        self.assertEqual(len(result.value["ids"]), 3)
        self.assertEqual([name for name, _ in self.calls].count("read_memory_timeline"), 3)
        browse_calls = [args for name, args in self.calls if name == "browse_memory"]
        self.assertEqual(set(browse_calls[1]), {"cursor"})
        self.assertRegex(browse_calls[1]["cursor"], r"^page\d+$")
        self.assertGreater(sum(len(r.followup_context) for r in self.raw_results), len(json.dumps(result.value)) * 10)
        self.assertNotIn("irrelevant material", json.dumps(result.value))
        self.assertNotIn("private-source", json.dumps(result.value))
        saved = self.workspace.get(self.workspace_scope, "selected")
        self.assertEqual(len(saved), 3)
        for item in saved:
            self.assertRegex(item["memory_id"], r"^memory\d+$")
            self.assertRegex(item["source_id"], r"^source\d+$")
        resumed = await execute('''
            const selected = await workspace.get("selected");
            return {count: selected.length, first: selected[0].source_id};
        ''', workspace_transaction=self.workspace.begin_transaction(self.workspace_scope, execution_id="resume"))
        self.assertTrue(resumed.ok, resumed.error)
        self.assertEqual(resumed.value, {"count": 3, "first": saved[0]["source_id"]})

    async def test_short_reference_from_other_session_is_rejected_by_real_handler(self):
        bridge = OrchestrationBridge(invoke_tool=self.invoke)
        page = await bridge.call("browse_memory", {"keywords": ["needle"], "page_size": 1})
        self.assertEqual(page.kind, "ok")
        foreign_id = page.data["cards"][0]["memory_id"]
        self.context = replace(self.context, session_id="another-session")
        opened = await bridge.call("open_memory", {"memory_id": foreign_id, "view": "sources"})
        self.assertEqual(opened.kind, "error")
        self.assertNotIn("needle evidence", json.dumps(opened.to_dict()))


if __name__ == "__main__":
    unittest.main()
