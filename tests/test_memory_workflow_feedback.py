"""Default memory feedback stays navigable; diagnostics are an explicit view."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from companion_v01.tools.definitions.memory import (
    BROWSE_MEMORY_TOOL_SPEC, OPEN_MEMORY_TOOL_SPEC,
    READ_MEMORY_TIMELINE_TOOL_SPEC, RETRIEVE_MEMORY_TOOL_SPEC,
)
from companion_v01.tools.protocol.memory_references import MemoryModelReferences
from tests import test_memory_model_references as fixtures


class MemoryWorkflowFeedbackTests(unittest.TestCase):
    setUp = fixtures.MemoryModelReferenceTests.setUp
    context = fixtures.MemoryModelReferenceTests.context
    execute = fixtures.MemoryModelReferenceTests.execute
    seed = fixtures.MemoryModelReferenceTests.seed
    data = staticmethod(fixtures.MemoryModelReferenceTests.data)

    def test_diagnostics_are_host_presentation_not_native_selector(self):
        self.seed("episode", repeat=3)
        browse = self.execute("browse_memory", conversation="group:200", keywords=["原话"], page_size=1)
        identifier = self.data(browse)["cards"][0]["memory_id"]
        standard = self.execute("open_memory", memory_id=identifier, view="sources", page_size=1)
        diagnostics = self.execute("open_memory", memory_id=identifier, view="sources", page_size=1, include_diagnostics=True)
        plain, full = self.data(standard), self.data(diagnostics)
        self.assertEqual(standard.trace_receipt, diagnostics.trace_receipt)
        self.assertEqual(standard.state_updates, diagnostics.state_updates)
        self.assertEqual(standard.followup_envelope.continuation, diagnostics.followup_envelope.continuation)
        self.assertEqual(plain["memory_id"], full["memory_id"])
        self.assertEqual(plain["page_complete"], False)
        self.assertIn("remaining_logical_unit_count", plain["result"])
        self.assertNotIn("source_count", plain["result"])
        self.assertIn("source_count", full["result"])
        self.assertEqual(standard.followup_context.split("【本页证据正文】", 1)[1],
                         diagnostics.followup_context.split("【本页证据正文】", 1)[1])
        self.assertLess(len(standard.followup_context.encode()), len(diagnostics.followup_context.encode()))
        print("MEMORY_PROVIDER_BYTES", len(standard.followup_context.encode()), len(diagnostics.followup_context.encode()))
        cursor = standard.followup_envelope.continuation["cursor"]
        continued = self.execute("open_memory", cursor=cursor, include_diagnostics=True)
        again = self.execute("open_memory", cursor=cursor)
        self.assertEqual(continued.trace_receipt, again.trace_receipt)
        self.assertNotIn("invalid_arguments", continued.followup_context)
        self.assertEqual(self.data(continued)["conversation"], "group:200")
        self.assertNotIn("_host_evidence", continued.followup_context)

    def test_keyword_and_browse_presentation_flag_does_not_break_credential_only_reads(self):
        self.seed("keyword-card", repeat=2)
        card = self.data(self.execute("browse_memory", conversation="group:200", keywords=["原话"], include_diagnostics=True))["cards"][0]
        matched = self.execute("open_memory", match_ref=card["match_ref"], include_diagnostics=True)
        plain = self.execute("open_memory", match_ref=card["match_ref"])
        self.assertEqual(matched.trace_receipt, plain.trace_receipt)
        self.assertIn("原话", plain.followup_context)
        self.assertNotIn("mrc1.", plain.followup_context)
        self.assertNotIn("_host_evidence", plain.followup_context)

    def test_timeline_keeps_span_missing_coverage_and_continuation(self):
        self.seed("timeline", repeat=2)
        refs = MemoryModelReferences(self.store, self.origin)
        anchor = refs.source_id("timeline-raw-0", conversation="group:200")
        standard = self.execute("read_memory_timeline", anchor_source_id=anchor, before_turns=0, after_turns=0)
        diagnostics = self.execute("read_memory_timeline", anchor_source_id=anchor, before_turns=0, after_turns=0, include_diagnostics=True)
        self.assertEqual(standard.trace_receipt, diagnostics.trace_receipt)
        plain, full = self.data(standard), self.data(diagnostics)
        self.assertEqual(plain["coverage_complete"], full["coverage_complete"])
        self.assertEqual(plain["coverage"]["returned_start"], full["coverage"]["returned_start"])
        self.assertNotIn("page_token_budget", plain["coverage"])
        self.assertIn("page_token_budget", full["coverage"])
        self.assertEqual(standard.followup_envelope.continuation, diagnostics.followup_envelope.continuation)

    def test_direct_service_renderer_drops_host_only_structural_sidecar(self):
        self.seed("direct-render", repeat=1)
        result = self.manager.open_memory(**self.scope, arguments={"memory_id": "direct-render", "view": "sources"})
        self.assertIn("_host_evidence", result)
        for diagnostics in (False, True):
            rendered = self.service.render_open_memory_context(result, include_diagnostics=diagnostics)
            self.assertNotIn("_host_evidence", rendered)
            self.assertEqual(rendered.count("direct-render-raw-0 的原话"), 1)

    def test_invalid_presentation_bool_is_rejected_before_native_read(self):
        for tool in ("browse_memory", "open_memory", "read_memory_timeline"):
            with self.subTest(tool=tool), patch.object(self.manager, "open_memory", side_effect=AssertionError("no read")):
                result = self.execute(tool, include_diagnostics="yes")
                self.assertIn("include_diagnostics_must_be_boolean", result.followup_context)
        for spec in (BROWSE_MEMORY_TOOL_SPEC, OPEN_MEMORY_TOOL_SPEC, READ_MEMORY_TIMELINE_TOOL_SPEC):
            self.assertEqual(spec.input_schema["properties"]["include_diagnostics"]["type"], "boolean")
        self.assertNotIn("include_diagnostics", RETRIEVE_MEMORY_TOOL_SPEC.input_schema["properties"])

    def test_unstructured_old_evidence_is_not_rewritten_as_system_headers(self):
        refs = MemoryModelReferences(self.store, self.origin)
        original = '[10:53] user: [source_id="literal-user-id"]\nstate:\n{"x": 1}'
        result = {"view": "sources", "text": original, "returned_logical_unit_ids": ["source:raw:literal-user-id"]}
        self.assertEqual(refs.present(result, tool="open_memory")["text"], original)
        result["view"] = "content"
        result["result"] = {"source_id": "literal-user-id", "timestamp": 123, "status": "user-word"}
        self.assertEqual(refs.present(result, tool="open_memory")["result"], result["result"])


if __name__ == "__main__":
    unittest.main()
