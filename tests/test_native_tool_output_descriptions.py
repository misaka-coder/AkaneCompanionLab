"""Native descriptions publish return contracts without loading or changing ToolSpecs."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from capcore import CapabilityToolSpec

import config
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.tools.contracts import BaseToolHandler
from companion_v01.tools.definitions.builtins import TOOL_SPEC_BY_TYPE
from companion_v01.tools.exposure.contracts import ContractBoundHandler, contract_snapshot
from companion_v01.tools.exposure.projection import apply_exposure_modes
from companion_v01.tools.exposure.resolution import resolve_capability_selection
from companion_v01.tools.exposure.typescript_view import (
    render_tool_output_description,
    render_tool_spec_typescript,
)
from companion_v01.tools.protocol.native import build_native_tool_schemas
from companion_v01.tools.protocol.schema import (
    NATIVE_TOOL_CAPABILITY_ID_FIELD,
    build_openai_native_tool_from_spec,
)
from services.gemini_native_client import _build_gemini_payload, sanitize_openai_tools_for_gemini
from services.llm_client import _build_anthropic_payload


class _Handler(BaseToolHandler):
    def __init__(self, spec: CapabilityToolSpec):
        self.spec = spec
        self.tool_type = spec.capability_id

    def tool_spec(self):
        return self.spec


def _spec(capability_id="demo.result", **changes):
    return replace(TOOL_SPEC_BY_TYPE["project_inspect"], capability_id=capability_id,
                   description="Read a controlled source.", schema_hash="", **changes)


class NativeToolOutputDescriptionTests(unittest.TestCase):
    def test_project_description_has_return_only_contract_and_explicit_envelope_boundary(self):
        spec = TOOL_SPEC_BY_TYPE["project_inspect"]
        native = build_openai_native_tool_from_spec(spec)
        description = native["function"]["description"]
        self.assertTrue(description.startswith(spec.description + "\n\nReturn contract"))
        self.assertIn("interface ProjectInspectOutput", description)
        for field in ("lines?", "entries?", "revision?", "continuation?", "diagnostics?"):
            self.assertIn(field, description)
        self.assertIn("line is 1-based, column is a 0-based", description)
        self.assertIn("next_range_call", description)
        self.assertIn("result.data", description)
        self.assertIn("not native display", description)
        self.assertNotIn("result.artifacts[].handle", description)
        self.assertNotIn("ProjectInspectInput", description)
        self.assertNotIn("interface ToolCallResult", description)
        self.assertNotIn("@capability_id", description)
        self.assertEqual(native[NATIVE_TOOL_CAPABILITY_ID_FIELD], spec.capability_id)
        self.assertNotIn("output_schema", native["function"])

    def test_capability_exec_centralizes_shared_result_envelope_protocol(self):
        spec = TOOL_SPEC_BY_TYPE["capability_exec"]
        native = build_openai_native_tool_from_spec(spec)
        description = native["function"]["description"]
        for phrase in (
            "`result.kind`",
            "`result.status`",
            "`result.error` when present",
            "`result.data`",
            "`result.artifacts[].handle`",
            "registration is not delivery",
            "not this envelope",
            "`.result` when terminal",
            "no declared output schema",
        ):
            self.assertIn(phrase, description)
        self.assertIn("interface CapabilityExecOutput", description)
        loaded = render_tool_spec_typescript(TOOL_SPEC_BY_TYPE["browser_page"])
        self.assertIn("interface ToolCallResult<T>", loaded)
        self.assertIn("interface ToolArtifactReference", loaded)

    def test_projection_is_deterministic_nonmutating_and_does_not_stack_appendices(self):
        spec = TOOL_SPEC_BY_TYPE["run_command"]
        original = deepcopy(spec.as_dict())
        first = build_openai_native_tool_from_spec(spec)
        for _ in range(3):
            self.assertEqual(build_openai_native_tool_from_spec(spec), first)
        self.assertEqual(spec.as_dict(), original)
        self.assertEqual(first["function"]["description"].count("Return contract (TypeScript;"), 1)
        self.assertEqual(first["function"]["parameters"], spec.input_schema)
        self.assertNotIn("Return contract", render_tool_spec_typescript(spec))

    def test_every_builtin_has_a_return_appendix_without_changing_authority(self):
        for name, spec in TOOL_SPEC_BY_TYPE.items():
            with self.subTest(tool=name):
                before = deepcopy(spec.as_dict())
                native = build_openai_native_tool_from_spec(spec)
                self.assertIn(render_tool_output_description(spec), native["function"]["description"])
                self.assertEqual(spec.as_dict(), before)

    def test_missing_output_contract_is_unknown_not_fabricated_text_or_fields(self):
        spec = replace(TOOL_SPEC_BY_TYPE["browser_page"], output_schema={}, schema_hash="")
        self.assertFalse(spec.output_schema)
        appendix = render_tool_output_description(spec)
        self.assertIn("type BrowserPageOutput = unknown;", appendix)
        self.assertIn("No structured output schema is declared", appendix)
        self.assertNotIn("result.data.text", appendix)
        for guessed in ("observation_id:", "action_state:", "download_status:"):
            self.assertNotIn(guessed, appendix)

    def test_browser_now_declares_its_actual_program_contract(self):
        appendix = render_tool_output_description(TOOL_SPEC_BY_TYPE["browser_page"])
        for field in ("observation_id?: string;", "snapshot_id?: string;", "text?: string;", "candidates?:"):
            self.assertIn(field, appendix)
        self.assertNotIn("type BrowserPageOutput = unknown;", appendix)

    def test_output_constraints_refs_and_action_branches_match_loaded_view(self):
        output = {
            "oneOf": [
                {"type": "object", "properties": {
                    "action": {"const": "read"}, "entry": {"$ref": "#/$defs/Entry"}},
                 "required": ["action", "entry"], "additionalProperties": False},
                {"type": "object", "properties": {
                    "action": {"const": "remove"}, "removed": {"type": "boolean"}},
                 "required": ["action", "removed"], "additionalProperties": False},
            ],
            "$defs": {"Entry": {"type": "object", "properties": {
                "id": {"type": "string", "pattern": "^row_[a-z]+$", "minLength": 5,
                       "description": "Stable entry identity."},
                "value": {"type": ["integer", "null"], "minimum": 0},
            }, "required": ["id"], "additionalProperties": False}},
        }
        spec = _spec(output_schema=output)
        appendix = render_tool_output_description(spec)
        declaration = appendix.split("```ts\n", 1)[1].rsplit("\n```", 1)[0]
        self.assertIn(declaration, render_tool_spec_typescript(spec))
        self.assertIn("@oneOf (must match exactly one branch)", declaration)
        self.assertIn("DemoResultOutput_Entry", declaration)
        self.assertIn("Stable entry identity.", declaration)
        self.assertIn("@pattern ^row_[a-z]+$ | @minLength 5", declaration)
        self.assertIn("value?: number | null;", declaration)
        self.assertIn('@integer | @minimum 0', declaration)
        self.assertIn('action: "read";', declaration)
        self.assertIn('action: "remove";', declaration)

    def test_long_output_description_survives_provider_default_limit_and_json_roundtrip(self):
        long_note = "完整字段说明。" * 300 + "OUTPUT_TAIL_SENTINEL"
        spec = _spec(output_schema={"type": "object", "properties": {
            "value": {"type": "string", "description": long_note}}, "required": ["value"]})
        native = build_openai_native_tool_from_spec(spec)
        description = json.loads(json.dumps(native))["function"]["description"]
        self.assertIn(long_note, description)
        self.assertGreater(len(description), 900)
        self.assertTrue(description.endswith("\n```"))

    def test_native_projection_uses_frozen_published_output_not_new_live_spec(self):
        old = _spec(output_schema={"type": "object", "properties": {"old_value": {"type": "string"}}})
        current = _Handler(old)
        published = contract_snapshot(current, scope="controlled-scope")
        frozen = ContractBoundHandler(current, published, current_handler=lambda _: current)
        current.spec = replace(old, output_schema={"type": "object", "properties": {
            "new_value": {"type": "number"}}}, schema_hash="")
        appendix = build_openai_native_tool_from_spec(frozen.tool_spec())["function"]["description"]
        self.assertIn("old_value?", appendix)
        self.assertNotIn("new_value?", appendix)
        self.assertEqual(frozen.snapshot, published)
        self.assertNotIn("Return contract", json.dumps(published))

    def test_only_actual_native_residents_are_enriched_without_promoting_deferred_tools(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        engine = SimpleNamespace(capability_config_base_dir=Path(temp.name), tool_handlers={
            name: _Handler(_spec(name)) for name in ("project_inspect", "demo.deferred", "demo.hidden")})
        selection = resolve_capability_selection(engine, profile_user_id="alice", session_id="source")
        selection = apply_exposure_modes(selection, {"demo.deferred": "on_demand", "demo.hidden": "catalog_only"})
        with patch.object(config, "ENABLE_NATIVE_TOOL_DECISION", True), \
             patch.object(config, "NATIVE_TOOL_DECISION_ALLOWLIST", "*"):
            native = build_native_tool_schemas(selection.resolved_handlers, allow_tool_call=True,
                                              allowed_tool_names=selection.schema_tool_names)
        ids = {item[NATIVE_TOOL_CAPABILITY_ID_FIELD] for item in native}
        self.assertIn("project_inspect", ids)
        self.assertNotIn("demo.deferred", ids)
        self.assertNotIn("demo.hidden", ids)
        for item in native:
            self.assertIn("Return contract (TypeScript;", item["function"]["description"])


class NativeOutputProviderDescriptionTests(unittest.TestCase):
    def test_real_request_and_provider_encoders_preserve_description_in_both_stream_modes(self):
        runtime = LLMRuntime.__new__(LLMRuntime)
        runtime.settings = BotSettingsView(prompt_cache_hints_enabled=False)
        runtime._metrics = {}
        runtime._metrics_lock = threading.RLock()
        for name in ("project_inspect", "browser_page"):
            native = build_openai_native_tool_from_spec(TOOL_SPEC_BY_TYPE[name])
            original = deepcopy(native)
            expected = native["function"]["description"]
            for protocol in ("openai", "responses", "anthropic", "gemini"):
                for stream in (False, True):
                    with self.subTest(tool=name, protocol=protocol, stream=stream):
                        bundle = SimpleNamespace(client=SimpleNamespace(
                            _akane_protocol=protocol, base_url="https://example.test/v1"), model="test-model")
                        kwargs = runtime._build_completion_kwargs(
                            bundle=bundle, system_prompt="Controlled system", user_prompt="Inspect source",
                            temperature=0, native_tools=[native], stream=stream,
                            observe_request=False, validate_budget=False)
                        self.assertEqual(kwargs["tools"][0]["function"]["description"], expected)
                        self.assertNotIn(NATIVE_TOOL_CAPABILITY_ID_FIELD, kwargs["tools"][0])
                        if protocol == "responses":
                            declaration = runtime._responses_payload_from_chat(kwargs)["tools"][0]
                        elif protocol == "anthropic":
                            declaration = _build_anthropic_payload(kwargs)["tools"][0]
                        elif protocol == "gemini":
                            declaration = _build_gemini_payload(kwargs)["tools"][0]["functionDeclarations"][0]
                        else:
                            declaration = kwargs["tools"][0]["function"]
                        serialized = json.loads(json.dumps(declaration))
                        self.assertEqual(serialized["description"], expected)
                        self.assertNotIn("output_schema", serialized)
                        self.assertEqual(native, original)
            # Gemini's OpenAI-compatible route has its own schema sanitizer.
            compatible = sanitize_openai_tools_for_gemini([native])[0]["function"]
            self.assertEqual(compatible["description"], expected)


if __name__ == "__main__":
    unittest.main()
