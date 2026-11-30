from __future__ import annotations

import json

import tempfile
import unittest
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

from capcore import CapabilityDescriptor, CapabilityResult, CapabilityToolSpec


from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.tools.protocol.invocation import (
    NATIVE_OPENAI,
    NATIVE_TOOL_CALL_FIELD,
    TOOL_CAPABILITY_SELECTION_FIELD,
    TOOL_INVOCATION_ID_FIELD,
    TOOL_MODEL_ARGUMENTS_FIELD,
    TOOL_MODEL_NAME_FIELD,
    TOOL_PARSE_ERROR_FIELD,
    TOOL_RAW_ARGUMENTS_FIELD,
    TOOL_SOURCE_FIELD,
    ToolResultEnvelope,
    ToolInvocation,
    ValidationResult,
    invocation_to_call,
    invocation_from_call,
)
from companion_v01.tools.definitions.builtins import TOOL_METADATA_BY_TYPE
from companion_v01.tools.contracts import ToolExecutionResult, ToolFollowupEnvelope, ToolMetadata



from companion_v01.tools.protocol.parsing import parse_tool_call as _tool_orchestration_engine_parse_tool_call
from companion_v01.tools.execution.preparation import (
    validate_tool_invocation as _tool_orchestration_engine_validate_tool_invocation,
)
from companion_v01.tools.execution.dispatch import (
    execute_tool_invocation as _tool_orchestration_engine_execute_tool_invocation,
)
from companion_v01.tools.protocol.parsing import (
    normalize_tool_call as _tool_orchestration_engine_normalize_tool_call,
)
from companion_v01.tools.results.feedback import (
    tool_metadata_dict as _tool_orchestration_engine_tool_metadata_dict,
)
from companion_v01.tools.execution.dispatch import (
    execute_tool_call as _tool_orchestration_engine_execute_tool_call,
)
from companion_v01.tools.execution.preparation import (
    validate_tool_call as _tool_orchestration_engine_validate_tool_call,
)
from companion_v01.tools.execution.preparation import (
    classify_tool_call_rejection as _tool_orchestration_engine_classify_tool_call_rejection,
)
from companion_v01.tools.results.envelopes import (
    validation_result_to_envelope as _tool_orchestration_engine_validation_result_to_envelope,
)
from companion_v01.tools.results.feedback import (
    shape_tool_followup as _tool_orchestration_engine_shape_tool_followup,
)
from companion_v01.tools.results.feedback import (
    append_structured_artifact_receipts as _tool_orchestration_engine_append_structured_artifact_receipts,
)
from companion_v01.tools.execution.preparation import (
    prepare_tool_invocation as _tool_orchestration_engine_prepare_tool_invocation,
)

class ToolInvocationTests(unittest.TestCase):
    def test_explicit_origin_business_mapping_becomes_invocation(self) -> None:
        inv = invocation_from_call({"type": "web_search", "action": "search", "query": "天气"}, source=NATIVE_OPENAI)
        assert inv is not None
        self.assertEqual(inv.name, "web_search")
        self.assertEqual(inv.arguments, {"action": "search", "query": "天气"})
        self.assertEqual(inv.source, NATIVE_OPENAI)
        self.assertTrue(inv.id)  # auto-generated

    def test_non_dict_or_empty_type_is_none(self) -> None:
        # Must behave exactly like "no tool call" so the live path is unaffected.
        self.assertIsNone(invocation_from_call(None, source=NATIVE_OPENAI))
        self.assertIsNone(invocation_from_call("web_search", source=NATIVE_OPENAI))
        self.assertIsNone(invocation_from_call({}, source=NATIVE_OPENAI))
        self.assertIsNone(invocation_from_call({"type": ""}, source=NATIVE_OPENAI))
        self.assertIsNone(invocation_from_call({"type": "   "}, source=NATIVE_OPENAI))

    def test_internal_business_mapping_round_trip_is_identity(self) -> None:
        # The safety property that makes live-path wiring behaviour-preserving
        # for already-normalized legacy tool calls.
        for tc in [
            {"type": "retrieve_memory", "query": "我的生日"},
            {"type": "web_search", "action": "batch_search", "queries": ["a", "b"], "max_results": 5},
            {"type": "send_sticker", "sticker": "haoxingfu"},
            {"type": "manage_project_workspace", "action": "inspect", "workspace_id": "project_1"},
        ]:
            inv = invocation_from_call(tc, source=NATIVE_OPENAI)
            assert inv is not None
            self.assertEqual(invocation_to_call(inv), tc)

    def test_native_identity_survives_internal_mapping(self) -> None:
        inv = invocation_from_call(
            {
                "type": "web_search",
                "action": "search",
                "query": "天气",
                TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "call_native_1",
            }, source=NATIVE_OPENAI
        )
        assert inv is not None
        self.assertEqual(inv.source, NATIVE_OPENAI)
        self.assertEqual(inv.id, "call_native_1")
        self.assertEqual(inv.arguments, {"action": "search", "query": "天气"})
        self.assertEqual(
            invocation_to_call(inv, include_metadata=True),
            {
                "type": "web_search",
                "action": "search",
                "query": "天气",
                TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "call_native_1",
            },
        )
        self.assertEqual(
            invocation_to_call(inv),
            {"type": "web_search", "action": "search", "query": "天气"},
        )

    def test_protocol_parse_preserves_provider_arguments_and_scheduling_fields(self) -> None:
        raw_call = {
            "type": "mcp.demo.echo",
            TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "call-wire-preserved",
            TOOL_MODEL_NAME_FIELD: "mcp_demo_echo",
            TOOL_MODEL_ARGUMENTS_FIELD: {
                "type": "business-value",
                "arguments": {"nested": True},
                "host_background": True,
            },
            "_tool_background": True,
        }

        invocation = _tool_orchestration_engine_parse_tool_call(raw_call)
        assert invocation is not None

        self.assertEqual(invocation.model_name, "mcp_demo_echo")
        self.assertEqual(invocation.model_arguments, raw_call[TOOL_MODEL_ARGUMENTS_FIELD])
        self.assertEqual(
            invocation_to_call(invocation, include_metadata=True),
            raw_call,
        )

    def test_malformed_provider_arguments_survive_bridge_and_become_tool_error(self) -> None:
        raw_arguments = '{"query":"weather"'
        inv = invocation_from_call(
            {
                "type": "web_search",
                TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "call_bad_json",
                TOOL_PARSE_ERROR_FIELD: "invalid_tool_arguments_json",
                TOOL_RAW_ARGUMENTS_FIELD: raw_arguments,
            }, source=NATIVE_OPENAI
        )
        assert inv is not None

        bridged = invocation_to_call(inv, include_metadata=True)
        validation = _tool_orchestration_engine_validate_tool_invocation(
            object(),
            inv,
        )

        self.assertEqual(bridged[TOOL_PARSE_ERROR_FIELD], "invalid_tool_arguments_json")
        self.assertEqual(bridged[TOOL_RAW_ARGUMENTS_FIELD], raw_arguments)
        self.assertFalse(validation.ok)
        self.assertEqual(validation.code, "invalid_tool_arguments_json")
        self.assertIn(raw_arguments, validation.message)
        self.assertIn("工具仍然可用", validation.message)

        result, envelope = _tool_orchestration_engine_execute_tool_invocation(
            object(),
            invocation=inv,
            profile_user_id="alice",
            session_id="s1",
            visual_payload={},
            now_ts=1,
        )
        self.assertIsNotNone(result)
        self.assertEqual(envelope.invocation_id, "call_bad_json")
        self.assertEqual(envelope.status, "error")
        self.assertIn(raw_arguments, envelope.model_feedback)

    def test_unknown_named_call_becomes_result_instead_of_disappearing(self) -> None:
        engine = FakeEngine(RecordingHandler())
        normalized = _tool_orchestration_engine_normalize_tool_call(
            engine,
            {
                "type": "not_installed_tool",
                "value": "still-preserved",
                TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "call_unknown",
            },
            profile_user_id="alice",
            session_id="s1",
        )
        assert normalized is not None
        invocation = invocation_from_call(normalized, source=NATIVE_OPENAI)
        assert invocation is not None

        result, envelope = _tool_orchestration_engine_execute_tool_invocation(
            engine,
            invocation=invocation,
            profile_user_id="alice",
            session_id="s1",
            visual_payload={},
            now_ts=1,
        )

        self.assertIsNotNone(result)
        self.assertEqual(envelope.invocation_id, "call_unknown")
        self.assertEqual(envelope.status, "error")
        self.assertIn("not_installed_tool", envelope.model_feedback)



    def test_explicit_id_preserved(self) -> None:
        inv = ToolInvocation(name="x", id="call_fixed")
        self.assertEqual(inv.id, "call_fixed")

    def test_distinct_invocations_get_distinct_ids(self) -> None:
        a = ToolInvocation(name="x")
        b = ToolInvocation(name="x")
        self.assertNotEqual(a.id, b.id)

    def test_validation_result_helpers(self) -> None:
        ok = ValidationResult.success()
        self.assertTrue(ok.ok)
        bad = ValidationResult.fail("unknown_tool", "工具不存在")
        self.assertFalse(bad.ok)
        self.assertEqual(bad.code, "unknown_tool")
        self.assertIn("不存在", bad.message)

    def test_arguments_default_is_not_shared(self) -> None:
        a = ToolInvocation(name="x")
        a.arguments["k"] = 1
        b = ToolInvocation(name="y")
        self.assertEqual(b.arguments, {})  # no shared mutable default

    def test_result_envelope_events_default_is_not_shared(self) -> None:
        a = ToolResultEnvelope(invocation_id="call_a", status="ok", model_feedback="done")
        a.events.append({"type": "tool_done"})
        b = ToolResultEnvelope(invocation_id="call_b", status="ok", model_feedback="done")
        self.assertEqual(b.events, [])

    def test_tool_metadata_contract_fields_are_descriptive_only_for_now(self) -> None:
        read_metadata = TOOL_METADATA_BY_TYPE["retrieve_memory"]
        write_metadata = ToolMetadata(
            family="file_workspace", operation="control", risk="medium", requires_confirmation=True
        )

        self.assertTrue(read_metadata.is_read_only)
        self.assertFalse(write_metadata.is_read_only)
        self.assertFalse(read_metadata.requires_confirmation)
        self.assertTrue(write_metadata.requires_confirmation)
        self.assertEqual(ToolMetadata().aliases, ())
        self.assertIsNone(ToolMetadata().input_schema)

        metadata_dict = _tool_orchestration_engine_tool_metadata_dict(
            SimpleMetadataHandler(write_metadata),
            tool_type="manage_generated_file",
        )

        self.assertNotIn("requires_confirmation", metadata_dict)
        self.assertNotIn("input_schema", metadata_dict)
        self.assertNotIn("aliases", metadata_dict)

    def test_live_normalize_rejects_unattributed_dict_without_resolving_handler(self) -> None:
        handler = RecordingHandler()
        engine = FakeEngine(handler)

        normalized = _tool_orchestration_engine_normalize_tool_call(
            engine,
            {"type": "web_search", "query": "天气", "ignored": ""},
            profile_user_id="alice",
            session_id="s1",
        )

        self.assertIsNone(normalized)
        self.assertEqual(handler.normalized_inputs, [])

    def test_internal_typed_call_normalizes_without_claiming_native_origin(self) -> None:
        handler = RecordingHandler()
        engine = FakeEngine(handler)
        invocation = ToolInvocation(name="web_search", arguments={"query": "天气"}, id="host-internal")
        normalized = _tool_orchestration_engine_normalize_tool_call(engine, invocation)
        self.assertEqual(normalized[TOOL_INVOCATION_ID_FIELD], "host-internal")
        self.assertNotIn(TOOL_SOURCE_FIELD, normalized)
        self.assertIs(_tool_orchestration_engine_parse_tool_call(invocation), invocation)
        self.assertEqual(handler.normalized_inputs[0]["query"], "天气")

    def test_parse_and_validate_reject_missing_or_unknown_native_identity(self) -> None:
        for metadata in ({}, {TOOL_SOURCE_FIELD: NATIVE_OPENAI},
                         {TOOL_INVOCATION_ID_FIELD: "id-only"},
                         {TOOL_SOURCE_FIELD: "legacy_json", TOOL_INVOCATION_ID_FIELD: "old"},
                         {TOOL_SOURCE_FIELD: "unknown", TOOL_INVOCATION_ID_FIELD: "unknown"}):
            with self.subTest(metadata=metadata):
                value = {"type": "web_search", "query": "天气", **metadata}
                self.assertIsNone(_tool_orchestration_engine_parse_tool_call(value))
                validation = _tool_orchestration_engine_validate_tool_call(object(), value)
                self.assertFalse(validation.ok)
                self.assertEqual(validation.code, "invalid_tool_carrier")

    def test_live_native_source_survives_normalize_but_not_execute_args(self) -> None:
        handler = RecordingHandler()
        engine = FakeEngine(handler)

        normalized = _tool_orchestration_engine_normalize_tool_call(
            engine,
            {
                "type": "web_search",
                "query": "天气",
                TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "call_native_1",
            },
            profile_user_id="alice",
            session_id="s1",
        )

        self.assertEqual(normalized[TOOL_SOURCE_FIELD], NATIVE_OPENAI)
        self.assertEqual(normalized[TOOL_INVOCATION_ID_FIELD], "call_native_1")

        result = _tool_orchestration_engine_execute_tool_call(
            engine,
            profile_user_id="alice",
            session_id="s1",
            tool_call=normalized,
            visual_payload={"speech": "我查一下"},
            now_ts=123,
        )

        self.assertIsInstance(result, ToolExecutionResult)
        self.assertEqual(handler.executed_call, {"type": "web_search", "query": "天气", "limit": 2})

    def test_live_execute_path_rejects_legacy_dict_without_business_call(self) -> None:
        handler = RecordingHandler()
        engine = FakeEngine(handler)

        result = _tool_orchestration_engine_execute_tool_call(
            engine,
            profile_user_id="alice",
            session_id="s1",
            tool_call={"type": "web_search", "query": "天气"},
            visual_payload={"speech": "我查一下"},
            now_ts=123,
        )

        self.assertIsNone(result)
        self.assertEqual(handler.normalized_inputs, [])
        self.assertIsNone(handler.executed_call)

    def test_model_round_parses_wire_then_prepares_once_for_execution(self) -> None:
        from companion_v01.tools.exposure.models import CapabilitySelection
        from companion_v01.engine import AkaneMemoryEngine

        class Handler:
            tool_type = "demo"

            def __init__(self):
                self.normalized_inputs = []
                self.executed_calls = []

            def tool_spec(self):
                return CapabilityToolSpec(
                    capability_id=self.tool_type,
                    display_name="Demo",
                    description="Test tool",
                    input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
                    risk="low",
                    confirm="never",
                    effects=(),
                    visible_in=("desktop",),
                )

            def normalize_call(self, value):
                self.normalized_inputs.append(dict(value))
                return {"type": self.tool_type, "query": str(value.get("query") or "").strip(), "limit": 5}

            def execute(self, *, call, context):
                self.executed_calls.append(dict(call))
                return ToolExecutionResult(tool_type=self.tool_type, followup_context="prepared call executed")

        handler = Handler()
        selection = CapabilitySelection(
            light_hints=(),
            tool_names=(handler.tool_type,),
            module_names=(),
            schema_tool_names=(handler.tool_type,),
            native_tool_names=(handler.tool_type,),
            resolved_handlers=MappingProxyType({handler.tool_type: handler}),
        )
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine.tool_handlers = {}
        engine._resolve_tool_handlers = lambda **_kwargs: selection.resolved_handlers
        client = ClientProtocolContext(requested_mode=ClientMode.SCENE_STATIC, effective_mode=ClientMode.SCENE_STATIC)
        wire_arguments = {"query": " weather "}

        _output, calls, rejections = engine._prepare_tool_round_decisions(
            final_output={
                "speech": "",
                "tool_call": None,
                NATIVE_TOOL_CALL_FIELD: {
                    "type": "demo",
                    "query": " weather ",
                    TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                    TOOL_INVOCATION_ID_FIELD: "call-prepared-once",
                    TOOL_MODEL_NAME_FIELD: "demo",
                    TOOL_MODEL_ARGUMENTS_FIELD: wire_arguments,
                },
                TOOL_CAPABILITY_SELECTION_FIELD: selection,
            },
            user_message="search",
            client_context=client,
            profile_user_id="u",
            session_id="s",
        )

        self.assertEqual(rejections, [])
        self.assertEqual(handler.normalized_inputs, [])
        self.assertEqual(calls[0][TOOL_MODEL_ARGUMENTS_FIELD], wire_arguments)
        result = _tool_orchestration_engine_execute_tool_call(
            engine,
            profile_user_id="u",
            session_id="s",
            tool_call=calls[0],
            visual_payload={},
            now_ts=1,
            client_context=client,
        )

        self.assertEqual(len(handler.normalized_inputs), 1)
        self.assertFalse(
            any(str(key).startswith("_tool_") for key in handler.normalized_inputs[0]),
            handler.normalized_inputs[0],
        )
        self.assertEqual(handler.executed_calls, [{"type": "demo", "query": "weather", "limit": 5}])
        self.assertEqual(calls[0][TOOL_MODEL_ARGUMENTS_FIELD], wire_arguments)
        self.assertIsInstance(result, ToolExecutionResult)

    def test_native_adapter_business_keys_survive_preparation_and_execution(self) -> None:
        from companion_v01.tools.exposure.contracts import ContractBoundHandler, contract_snapshot
        from companion_v01.tools.handlers.plugins import PluginCapabilityToolHandler
        from companion_v01.tools.handlers.adapters import AdapterCapabilityToolHandler

        class Adapter:
            def __init__(self):
                self.calls = []

            async def invoke(self, capability_id, args, ctx):
                self.calls.append(dict(args))
                return CapabilityResult(is_error=False, status="ok", content={"echo": args})

        schema = {
            "type": "object",
            "properties": {
                "type": {"type": "string"},
                "arguments": {"type": "object"},
                "background": {"type": "boolean"},
            },
            "required": ["type", "arguments", "background"],
            "additionalProperties": False,
        }
        expected = {"type": "business-value", "arguments": {"nested": "exact  spacing"}, "background": True}
        for handler_class in (AdapterCapabilityToolHandler, PluginCapabilityToolHandler):
            for frozen in (False, True):
                for unknown in (False, True):
                    with self.subTest(handler=handler_class.__name__, frozen=frozen, unknown=unknown), tempfile.TemporaryDirectory() as directory:
                        adapter = Adapter()
                        name = "demo.echo"
                        descriptor = CapabilityDescriptor(
                            id=name, display_name="Echo", short_hint="Echo business keys",
                            visible_in=("desktop",), prompt_exposed=True, risk="low", confirm="never",
                            effects=(), trigger=None, inputs=(), outputs=(), raw={}, input_schema=schema,
                        )
                        handler = handler_class(capability_id=name, adapter=adapter, descriptor=descriptor,
                                                config_base_dir=directory)
                        selected = ContractBoundHandler(handler, contract_snapshot(handler, scope="test"),
                            current_handler=lambda _: handler) if frozen else handler
                        engine = SimpleNamespace(_resolve_tool_handlers=lambda **_: {name: selected})
                        arguments = {**expected, "host_background": True}
                        if unknown:
                            arguments["_tool_business_unknown"] = "must reach CapCore validation"
                        raw = {**arguments, "type": name, TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                               TOOL_INVOCATION_ID_FIELD: "call-business-keys", TOOL_MODEL_NAME_FIELD: "demo_echo",
                               TOOL_MODEL_ARGUMENTS_FIELD: arguments}
                        invocation = _tool_orchestration_engine_parse_tool_call(raw)
                        with patch.object(handler, "normalize_call", wraps=handler.normalize_call) as normalizer:
                            prepared = _tool_orchestration_engine_prepare_tool_invocation(engine, invocation,
                                                                                       raw_tool_call=raw, for_execution=True)
                            self.assertTrue(prepared.invocation.background)
                            self.assertEqual(prepared.normalized_call["arguments"],
                                             {key: value for key, value in arguments.items() if key != "host_background"})
                            result, envelope = _tool_orchestration_engine_execute_tool_invocation(
                                engine, invocation=invocation, prepared=prepared, profile_user_id="owner",
                                session_id="test", visual_payload={}, now_ts=1,
                            )
                        self.assertEqual(normalizer.call_count, 1)
                        self.assertEqual(envelope.invocation_id, "call-business-keys")
                        self.assertEqual(prepared.invocation.model_arguments, arguments)
                        self.assertTrue(raw[TOOL_MODEL_ARGUMENTS_FIELD]["host_background"])
                        if unknown:
                            self.assertEqual(adapter.calls, [])
                            self.assertIn("unknown_argument", result.followup_context)
                        else:
                            self.assertEqual(adapter.calls, [expected])
                            self.assertEqual(envelope.status, "ok")

    def test_validation_reports_unknown_tool(self) -> None:
        engine = FakeEngine(RecordingHandler())

        validation = _tool_orchestration_engine_validate_tool_call(
            engine,
            ToolInvocation(name="make_coffee", arguments={"size": "large"}),
            profile_user_id="alice",
            session_id="s1",
        )

        self.assertFalse(validation.ok)
        self.assertEqual(validation.code, "unknown_tool")
        self.assertIn("make_coffee", validation.message)
        self.assertIn("web_search", validation.message)

    def test_validation_reports_bad_args(self) -> None:
        engine = FakeEngine(RecordingHandler())

        validation = _tool_orchestration_engine_validate_tool_call(
            engine,
            ToolInvocation(name="web_search"),
            profile_user_id="alice",
            session_id="s1",
        )

        self.assertFalse(validation.ok)
        self.assertEqual(validation.code, "bad_args")
        self.assertIn("参数", validation.message)

    def test_tool_spec_bad_args_return_precise_schema_diagnostics(self) -> None:
        class SchemaHandler:
            tool_type = "manage_project_workspace"

            def tool_spec(self):
                return CapabilityToolSpec(
                    capability_id=self.tool_type,
                    display_name="Manage project workspace",
                    description="Manage project workspace.",
                    input_schema={
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "action": {"type": "string", "enum": ["create", "current"]},
                            "display_name": {
                                "type": "string",
                                "minLength": 1,
                                "description": "Required for create; do not use name.",
                            },
                        },
                        "required": ["action"],
                    },
                    risk="medium",
                    confirm="never",
                    effects=("filesystem_write",),
                    visible_in=("desktop",),
                )

            def normalize_call(self, value):
                if value.get("action") == "create" and value.get("display_name"):
                    return dict(value)
                return None

        handler = SchemaHandler()
        engine = FakeEngine(RecordingHandler())
        engine._resolve_tool_handlers = lambda **_kwargs: {handler.tool_type: handler}

        validation = _tool_orchestration_engine_validate_tool_call(
            engine,
            invocation_from_call({
                "type": handler.tool_type,
                "action": "create",
                "name": "Demo",
                "goal": "build it",
            }, source=""),
            profile_user_id="alice",
            session_id="s1",
        )

        self.assertFalse(validation.ok)
        self.assertEqual(validation.code, "bad_args")
        self.assertIn('"code":"unknown_argument"', validation.message)
        self.assertIn('"field":"name"', validation.message)
        self.assertIn('"field":"goal"', validation.message)
        diagnostic = json.JSONDecoder().raw_decode(validation.message.split("结构化诊断：", 1)[1])[0]
        self.assertEqual(diagnostic["input_schema"], handler.tool_spec().input_schema)

    def test_schema_valid_but_action_invalid_reports_conditional_rule(self) -> None:
        class ConditionalHandler:
            tool_type = "conditional_tool"

            def tool_spec(self):
                return CapabilityToolSpec(
                    capability_id=self.tool_type,
                    display_name="Conditional",
                    description="Conditional fields.",
                    input_schema={
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "action": {"type": "string", "enum": ["create"]},
                            "display_name": {"type": "string"},
                        },
                        "required": ["action"],
                    },
                    risk="low",
                    confirm="never",
                    effects=(),
                    visible_in=("desktop",),
                )

            def normalize_call(self, _value):
                return None

        handler = ConditionalHandler()
        engine = FakeEngine(RecordingHandler())
        engine._resolve_tool_handlers = lambda **_kwargs: {handler.tool_type: handler}

        validation = _tool_orchestration_engine_validate_tool_call(
            engine,
            ToolInvocation(name=handler.tool_type, arguments={"action": "create"}),
            profile_user_id="alice",
            session_id="s1",
        )

        self.assertFalse(validation.ok)
        self.assertIn('"reason":"conditional_fields_invalid"', validation.message)
        diagnostic = json.JSONDecoder().raw_decode(validation.message.split("结构化诊断：", 1)[1])[0]
        self.assertFalse(diagnostic["executed"])
        self.assertNotIn("input_schema", diagnostic)
        self.assertNotIn("errors", diagnostic)

    def test_rejected_call_retains_complete_schema_and_all_field_errors(self) -> None:
        schema = {
            "type": "object",
            "properties": {f"field_{index:02}": {
                "type": "string", "description": "说明  保留空白\n" * 50 + f"tail_{index}",
            } for index in range(40)},
            "required": [f"field_{index:02}" for index in range(40)],
        }

        class Handler:
            tool_type = "many_fields"

            def tool_spec(self):
                return CapabilityToolSpec(
                    capability_id=self.tool_type, display_name="Many fields", description="Full contract",
                    input_schema=schema, risk="low", confirm="never", effects=(), visible_in=("base",),
                )

            def normalize_call(self, _value):
                return None

        handler = Handler()
        engine = FakeEngine(RecordingHandler())
        engine._resolve_tool_handlers = lambda **_kwargs: {handler.tool_type: handler}
        validation = _tool_orchestration_engine_validate_tool_call(engine, ToolInvocation(name=handler.tool_type))
        self.assertFalse(validation.ok)
        diagnostic = json.JSONDecoder().raw_decode(validation.message.split("结构化诊断：", 1)[1])[0]
        self.assertEqual(diagnostic["input_schema"], schema)
        self.assertEqual(len(diagnostic["errors"]), 40)
        self.assertEqual(diagnostic["errors"][-1]["field"], "field_39")

    def test_rejection_message_still_comes_from_validation(self) -> None:
        engine = FakeEngine(RecordingHandler())

        reason = _tool_orchestration_engine_classify_tool_call_rejection(
            engine,
            {"type": "web_search", TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "bad-args"},
            profile_user_id="alice",
            session_id="s1",
        )

        self.assertIn("web_search", reason)
        self.assertIn("参数", reason)

    def test_execute_invocation_returns_result_envelope(self) -> None:
        handler = RecordingHandler()
        engine = FakeEngine(handler)
        invocation = ToolInvocation(name="web_search", arguments={"query": "天气", "limit": 2}, id="call_fixed")

        result, envelope = _tool_orchestration_engine_execute_tool_invocation(
            engine,
            invocation=invocation,
            profile_user_id="alice",
            session_id="s1",
            visual_payload={"speech": "我查一下"},
            now_ts=123,
        )

        self.assertIsInstance(result, ToolExecutionResult)
        self.assertEqual(envelope.invocation_id, "call_fixed")
        self.assertEqual(envelope.status, "ok")
        self.assertEqual(envelope.model_feedback, "query=天气")
        self.assertEqual(envelope.data["tool_type"], "web_search")

    def test_long_task_is_acknowledged_by_host_job_runtime_before_handler_execution(self) -> None:
        class LongHandler:
            tool_type = "generate_image"

            @staticmethod
            def tool_spec():
                return CapabilityToolSpec(
                    capability_id="generate_image",
                    display_name="Long-task fixture",
                    description="Test-only long operation.",
                    input_schema={"type": "object", "properties": {"prompt": {"type": "string"}}},
                    execution_class="long_task",
                    risk="low",
                    confirm="never",
                    effects=("test",),
                    visible_in=("desktop",),
                )

            @staticmethod
            def normalize_call(value):
                return dict(value) if str(value.get("prompt") or "").strip() else None

            @staticmethod
            def execute(**_kwargs):
                raise AssertionError("long handler must not execute in the foreground turn")

        class JobRuntime:
            def __init__(self) -> None:
                self.submissions = []

            @staticmethod
            def accepts(**_kwargs):
                return True

            def submit(self, **kwargs):
                self.submissions.append(kwargs)
                return ToolExecutionResult(
                    tool_type="generate_image",
                    stream_events=[{"type": "background_job_accepted", "status": "accepted", "job_id": "job-1"}],
                    followup_context="accepted job-1",
                )

        handler = LongHandler()
        engine = FakeEngine(RecordingHandler())
        engine._resolve_tool_handlers = lambda **_kwargs: {handler.tool_type: handler}
        engine.host_tool_jobs = JobRuntime()

        result, envelope = _tool_orchestration_engine_execute_tool_invocation(
            engine,
            invocation=ToolInvocation(
                name="generate_image",
                arguments={"prompt": "moon"},
                id="call-long",
            ),
            profile_user_id="alice",
            session_id="s1",
            character_pack_id="reimu",
            visual_payload={},
            now_ts=123,
        )

        self.assertEqual(result.stream_events[0]["job_id"], "job-1")
        self.assertEqual(envelope.status, "ok")
        self.assertEqual(engine.host_tool_jobs.submissions[0]["invocation_id"], "call-long")

    def test_validation_failure_can_be_shaped_as_error_envelope(self) -> None:
        invocation = ToolInvocation(name="make_coffee", id="call_bad")
        validation = ValidationResult.fail("unknown_tool", "工具不存在")

        envelope = _tool_orchestration_engine_validation_result_to_envelope(
            invocation=invocation,
            validation=validation,
        )

        self.assertEqual(envelope.invocation_id, "call_bad")
        self.assertEqual(envelope.status, "error")
        self.assertIn("<tool_use_error>", envelope.model_feedback)
        self.assertEqual(envelope.data["code"], "unknown_tool")


class ShapeToolFollowupTests(unittest.TestCase):
    def test_empty_result_becomes_stable_placeholder(self) -> None:
        # Claude Code's empty-tool-result guard: a successful-but-silent tool
        # must still feed the model something, never an empty result.
        for empty in ["", "   ", "\n\t", None]:
            shaped = _tool_orchestration_engine_shape_tool_followup(empty, tool_type="inspect_media_info")
            self.assertIn("inspect_media_info", shaped)
            self.assertIn("没有返回可展示的内容", shaped)

    def test_normal_result_passes_through_unchanged(self) -> None:
        text = "媒体时长：183 秒"
        self.assertEqual(
            _tool_orchestration_engine_shape_tool_followup(text, tool_type="inspect_media_info"),
            text,
        )

    def test_oversize_internal_result_passes_through_without_shared_character_cut(self) -> None:
        big = "\n".join(f"line {i} " + "x" * 50 for i in range(2000))
        shaped = _tool_orchestration_engine_shape_tool_followup(big, tool_type="web_search")
        self.assertEqual(shaped, big)

    def test_producer_bounded_envelope_is_not_truncated_again(self) -> None:
        content = "完整逻辑单元\n" + ("证据" * 6000)
        envelope = ToolFollowupEnvelope(
            content=content,
            producer_bounded=True,
            complete=False,
            continuation={"cursor": "timeline-v1:next"},
            diagnostics={"projection": "conversation"},
        )

        shaped = _tool_orchestration_engine_shape_tool_followup(
            envelope,
            tool_type="read_memory_timeline",
        )

        self.assertEqual(shaped, content)
        self.assertNotIn("已截断", shaped)

    def test_unbounded_envelope_is_not_treated_as_permission_to_truncate(self) -> None:
        content = "x" * 5000
        envelope = ToolFollowupEnvelope(content=content)

        shaped = _tool_orchestration_engine_shape_tool_followup(
            envelope,
            tool_type="web_search",
        )

        self.assertEqual(shaped, content)
        self.assertNotIn("已截断", shaped)

    def test_generated_file_event_adds_handle_receipt_only_when_missing(self) -> None:
        events = [
            {
                "type": "generated_file_ready",
                "generated_file": {
                    "generated_handle": "gen_007",
                    "output_title": "会议纪要",
                    "output_format": "docx",
                },
            }
        ]

        enriched = _tool_orchestration_engine_append_structured_artifact_receipts(
            "文件已经生成。",
            stream_events=events,
        )
        existing = _tool_orchestration_engine_append_structured_artifact_receipts(
            "已经生成 gen_007《会议纪要》。",
            stream_events=events,
        )

        self.assertIn("handle=gen_007", enriched)
        self.assertIn("pass the exact handle to `send_file`", enriched)
        self.assertEqual(existing, "已经生成 gen_007《会议纪要》。")


class RecordingHandler:
    def __init__(self) -> None:
        self.normalized_inputs: list[dict] = []
        self.executed_call: dict | None = None

    def normalize_call(self, value):
        self.normalized_inputs.append(dict(value or {}))
        if not isinstance(value, dict) or value.get("type") != "web_search":
            return None
        query = str(value.get("query") or "").strip()
        if not query:
            return None
        return {"type": "web_search", "query": query, "limit": 2}

    def execute(self, *, call: dict, context) -> ToolExecutionResult:
        self.executed_call = dict(call)
        return ToolExecutionResult(tool_type="web_search", followup_context=f"query={call.get('query')}")


class SimpleMetadataHandler:
    tool_type = "manage_generated_file"

    def __init__(self, metadata: ToolMetadata) -> None:
        self._metadata = metadata

    def tool_metadata(self) -> ToolMetadata:
        return self._metadata


class FakeEngine:
    def __init__(self, handler: RecordingHandler) -> None:
        self.handler = handler

    def _resolve_tool_handlers(self, **_kwargs):
        return {"web_search": self.handler}


class ToolCallChainBoundaryTests(unittest.TestCase):
    """The chain must name host faults as host faults, and refuse when unknown."""

    @staticmethod
    def _spec(capability_id: str) -> CapabilityToolSpec:
        return CapabilityToolSpec(
            capability_id=capability_id,
            display_name="Boundary fixture",
            description="Test-only handler for one contract boundary.",
            input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
            risk="low",
            confirm="never",
            effects=("test",),
            visible_in=("desktop",),
        )

    @staticmethod
    def _internal_validation(handler, call):
        engine = FakeEngine(RecordingHandler())
        engine._resolve_tool_handlers = lambda **_kwargs: {handler.tool_type: handler}
        return _tool_orchestration_engine_validate_tool_call(
            engine,
            invocation_from_call(call, source=""),
            profile_user_id="alice",
            session_id="s1",
        )

    @staticmethod
    def _diagnostics(validation):
        return json.JSONDecoder().raw_decode(validation.message.split("结构化诊断：", 1)[1])[0]

    @staticmethod
    def _payload(validation):
        """Read the JSON payload appended to a message without a diagnostics section."""
        text = validation.message
        return json.JSONDecoder().raw_decode(text[text.index("{"):])[0]

    def test_normalizer_fault_is_reported_as_a_host_defect(self) -> None:
        class FaultyNormalizer:
            tool_type = "demo_faulty"

            @staticmethod
            def tool_spec():
                return ToolCallChainBoundaryTests._spec("demo_faulty")

            @staticmethod
            def normalize_call(_value):
                raise RuntimeError("normalizer exploded")

        validation = self._internal_validation(FaultyNormalizer(), {"type": "demo_faulty", "text": "hello"})

        self.assertFalse(validation.ok)
        self.assertEqual(validation.code, "host_implementation_error")
        self.assertIn("宿主实现", validation.message)
        self.assertIn('"reason":"host_implementation_error"', validation.message)
        self.assertIn('"failed_step":"normalize_call"', validation.message)
        self.assertEqual(self._payload(validation)["exception_type"], "RuntimeError")

    def test_unreadable_contract_does_not_claim_a_field_error(self) -> None:
        class UnreadableContract:
            tool_type = "demo_unreadable"

            @staticmethod
            def tool_spec():
                raise TypeError("contract builder is broken")

            @staticmethod
            def normalize_call(_value):
                return None

        validation = self._internal_validation(UnreadableContract(), {"type": "demo_unreadable", "text": "hello"})

        self.assertFalse(validation.ok)
        self.assertEqual(validation.code, "host_implementation_error")
        self.assertEqual(self._payload(validation)["failed_step"], "tool_spec")
        self.assertEqual(self._payload(validation)["exception_type"], "TypeError")
        self.assertNotIn("conditional_fields_invalid", validation.message)

    def test_missing_schema_is_named_instead_of_guessed(self) -> None:
        class SchemalessHandler:
            tool_type = "demo_schemaless"

            @staticmethod
            def tool_spec():
                return None

            @staticmethod
            def normalize_call(_value):
                return None

        validation = self._internal_validation(SchemalessHandler(), {"type": "demo_schemaless", "text": "hello"})
        diagnostics = self._diagnostics(validation)

        self.assertFalse(validation.ok)
        self.assertEqual(diagnostics["reason"], "contract_unavailable")
        self.assertFalse(diagnostics["schema_available"])

    def test_unreadable_contract_is_refused_before_foreground_execution(self) -> None:
        class BrokenContractHandler:
            tool_type = "generate_image"

            @staticmethod
            def tool_spec():
                raise TypeError("contract builder is broken")

            @staticmethod
            def normalize_call(value):
                return dict(value) if str(value.get("prompt") or "").strip() else None

            @staticmethod
            def execute(**_kwargs):
                raise AssertionError("a call with an unreadable contract must not run")

        class JobRuntime:
            @staticmethod
            def accepts(**_kwargs):
                return True

            def submit(self, **_kwargs):
                raise AssertionError("a call with an unreadable contract must not be admitted")

        handler = BrokenContractHandler()
        engine = FakeEngine(RecordingHandler())
        engine._resolve_tool_handlers = lambda **_kwargs: {handler.tool_type: handler}
        engine.host_tool_jobs = JobRuntime()

        result, envelope = _tool_orchestration_engine_execute_tool_invocation(
            engine,
            invocation=ToolInvocation(name="generate_image", arguments={"prompt": "moon"}, id="call-broken"),
            profile_user_id="alice",
            session_id="s1",
            character_pack_id="reimu",
            visual_payload={},
            now_ts=123,
        )

        self.assertIsNotNone(result)
        self.assertEqual(envelope.status, "error")
        self.assertEqual(envelope.data["code"], "host_implementation_error")
        self.assertIn('"executed":false', result.followup_context)


if __name__ == "__main__":
    unittest.main()
