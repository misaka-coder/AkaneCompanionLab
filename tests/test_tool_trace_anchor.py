"""Regression tests for ToolTraceMixin batch anchor stability across multiple instructions."""
from __future__ import annotations

from unittest import TestCase, mock

from companion_v01.engine_services.tool_trace import ToolTraceMixin
from companion_v01.memcore_integration.projection.tool_instructions import KIND as TOOL_INSTRUCTION_KIND
from companion_v01.memcore_integration.writes.turns import MemoryTurnHostMixin
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.tools.protocol.invocation import TOOL_INVOCATION_ID_FIELD, TOOL_SOURCE_FIELD
from tests import test_tool_exposure_memcore as support


class _TraceHost(ToolTraceMixin, MemoryTurnHostMixin):
    pass


class ToolTraceAnchorTests(TestCase):
    def setUp(self):
        fixture = support.ToolExposureMemcoreTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.manager = fixture.manager
        self.scope = fixture.scope
        self.system = self.manager._get_system_or_none(operation="test", **self.scope)
        opened = self.manager.begin_input_turn({"source_id": "trace-input", "raw_text": "run tools"}, **self.scope)
        self.assertTrue(opened["ok"], opened)
        self.turn_id = opened["turn_id"]
        self.host = _TraceHost()
        self.host.__dict__.update(vars(fixture.engine))

    @staticmethod
    def _doc(capability_id: str) -> dict:
        return {
            "capability_id": capability_id,
            "description": f"desc {capability_id}",
            "input_schema": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        }

    def test_multi_item_batch_pins_all_tool_instructions_to_batch_result_anchor(self):
        call_1 = {
            "type": "capability_load",
            "capability_ids": ["demo.one"],
            TOOL_INVOCATION_ID_FIELD: "call-1",
            TOOL_SOURCE_FIELD: "native_openai",
        }
        call_2 = {
            "type": "capability_load",
            "capability_ids": ["demo.two"],
            TOOL_INVOCATION_ID_FIELD: "call-2",
            TOOL_SOURCE_FIELD: "native_openai",
        }
        res_1 = ToolExecutionResult(
            tool_type="capability_load",
            followup_context='{"status":"ok","item":1}',
            tool_instruction_documents=[self._doc("demo.one")],
            tool_instruction_client_mode="desktop_pet",
        )
        res_2 = ToolExecutionResult(
            tool_type="capability_load",
            followup_context='{"status":"ok","item":2}',
            tool_instruction_documents=[self._doc("demo.two")],
            tool_instruction_client_mode="desktop_pet",
        )
        items = [
            (call_1, res_1, res_1.followup_context),
            (call_2, res_2, res_2.followup_context),
        ]

        recorded_anchors: list[str] = []
        original_append = self.manager.append_tool_instructions

        def capture_append(**kwargs):
            recorded_anchors.append(str(kwargs.get("anchor_source_id") or ""))
            return original_append(**kwargs)

        with mock.patch.object(self.manager, "append_tool_instructions", side_effect=capture_append):
            source_ids, failure = self.host._record_memcore_tool_batch(
                items=items,
                **self.scope,
                now_ts=10,
                current_user_source_id="trace-input",
                memcore_turn_id=self.turn_id,
                recorded_tool_call_ids=set(),
            )

        self.assertIsNone(failure)
        # 2 exchanges * 2 (use + result) + 2 instruction entries = 6 source_ids
        self.assertEqual(len(source_ids), 6)
        expected_batch_anchor = source_ids[3]
        self.assertTrue(expected_batch_anchor.endswith(":tool_result"))
        # Critical regression check: the second instruction write must use the
        # paired batch result anchor, NOT the first instruction's source_id.
        self.assertEqual(recorded_anchors, [expected_batch_anchor, expected_batch_anchor])

        entries = self.system.store.get_turn_entries(
            namespace=self.system.namespace,
            turn_id=self.turn_id,
            kinds=(TOOL_INSTRUCTION_KIND,),
        )
        self.assertEqual(len(entries), 2)
        self.assertEqual(
            [entry.payload.get("anchor_source_id") for entry in entries],
            [expected_batch_anchor, expected_batch_anchor],
        )

    def test_second_instruction_append_failure_reports_error_without_drift(self):
        call_1 = {
            "type": "capability_load",
            "capability_ids": ["demo.one"],
            TOOL_INVOCATION_ID_FIELD: "call-1",
            TOOL_SOURCE_FIELD: "native_openai",
        }
        call_2 = {
            "type": "capability_load",
            "capability_ids": ["demo.two"],
            TOOL_INVOCATION_ID_FIELD: "call-2",
            TOOL_SOURCE_FIELD: "native_openai",
        }
        res_1 = ToolExecutionResult(
            tool_type="capability_load",
            followup_context='{"status":"ok"}',
            tool_instruction_documents=[self._doc("demo.one")],
            tool_instruction_client_mode="desktop_pet",
        )
        res_2 = ToolExecutionResult(
            tool_type="capability_load",
            followup_context='{"status":"ok"}',
            tool_instruction_documents=[self._doc("demo.two")],
            tool_instruction_client_mode="desktop_pet",
        )
        items = [
            (call_1, res_1, res_1.followup_context),
            (call_2, res_2, res_2.followup_context),
        ]

        seen_anchors: list[str] = []
        original_append = self.manager.append_tool_instructions

        def fail_second(**kwargs):
            seen_anchors.append(str(kwargs.get("anchor_source_id") or ""))
            if len(seen_anchors) == 2:
                return {"ok": False, "status": "partial", "items": [], "source_ids": []}
            return original_append(**kwargs)

        with mock.patch.object(self.manager, "append_tool_instructions", side_effect=fail_second):
            source_ids, failure = self.host._record_memcore_tool_batch(
                items=items,
                **self.scope,
                now_ts=10,
                current_user_source_id="trace-input",
                memcore_turn_id=self.turn_id,
                recorded_tool_call_ids=set(),
            )

        self.assertEqual(len(seen_anchors), 2)
        self.assertEqual(seen_anchors[0], seen_anchors[1])
        self.assertIsNotNone(failure)
        self.assertEqual(failure["reason"], "tool_instruction_record_failed")
        self.assertEqual(len(source_ids), 5)
