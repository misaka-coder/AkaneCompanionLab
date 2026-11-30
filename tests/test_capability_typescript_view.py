from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from capcore import CapabilityToolSpec

from companion_v01.tools.definitions.builtins import TOOL_SPEC_BY_TYPE
from companion_v01.tools.exposure.typescript_view import (
    render_json_schema_typescript,
    render_tool_output_description,
    render_tool_spec_typescript,
    render_tool_specs_typescript,
)
from companion_v01.tools.scheduling.parameters import scheduled_tool_spec


def _spec(
    capability_id: str = "demo.tool",
    *,
    display_name: str = "Demo Tool",
    description: str = "A demo tool.",
    input_schema: dict | None = None,
    output_schema: dict | None = None,
) -> CapabilityToolSpec:
    return CapabilityToolSpec(
        capability_id=capability_id,
        display_name=display_name,
        description=description,
        input_schema=input_schema
        if input_schema is not None
        else {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        output_schema=output_schema if output_schema is not None else {},
        risk="low",
        confirm="never",
        effects=(),
        visible_in=("desktop",),
    )


class CapabilityTypescriptViewTests(unittest.TestCase):
    def test_all_builtin_tool_specs_render_cleanly_without_mutation(self) -> None:
        specs = [TOOL_SPEC_BY_TYPE[key] for key in sorted(TOOL_SPEC_BY_TYPE)]
        snapshot_before = [spec.as_dict() for spec in specs]

        rendered = render_tool_specs_typescript(specs)
        self.assertTrue(rendered)
        for spec in specs:
            self.assertIn(f"@capability_id {spec.capability_id}", rendered)
            single = render_tool_spec_typescript(spec)
            self.assertIn(f"@capability_id {spec.capability_id}", single)
            self.assertIn(spec.description, single)

        self.assertEqual([spec.as_dict() for spec in specs], snapshot_before)

    def test_unknown_output_schema_renders_unknown_without_fabrication(self) -> None:
        empty_out = render_tool_spec_typescript(_spec("demo.unknown_out", output_schema={}))
        self.assertIn("type DemoUnknownOutOutput = unknown;", empty_out)

        open_obj_out = render_tool_spec_typescript(
            _spec("demo.open_out", output_schema={"type": "object", "additionalProperties": True})
        )
        self.assertIn("type DemoOpenOutOutput = Record<string, unknown>;", open_obj_out)

        self.assertEqual(render_json_schema_typescript({}, type_name="Empty"), "type Empty = unknown;")
        self.assertEqual(render_json_schema_typescript(None, type_name="NoneVal"), "type NoneVal = unknown;")
        self.assertEqual(render_json_schema_typescript(True, type_name="AnyVal"), "type AnyVal = unknown;")
        self.assertEqual(render_json_schema_typescript(False, type_name="NeverVal"), "type NeverVal = never;")

    def test_enum_and_const_preserve_bool_null_and_literals(self) -> None:
        ts = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "mode": {"type": "string", "enum": ["fast", "accurate"]},
                    "mixed": {"enum": ["auto", 0, 1, True, False, None]},
                    "version": {"const": 2},
                    "enabled": {"const": True},
                    "disabled": {"const": False},
                    "empty_enum": {"enum": []},
                    "structured": {"const": {"kind": "timer", "count": 3}},
                },
                "required": ["mode", "version"],
            },
            type_name="Literals",
        )
        self.assertIn('mode: "fast" | "accurate";', ts)
        self.assertIn('mixed?: "auto" | 0 | 1 | true | false | null;', ts)
        self.assertIn("version: 2;", ts)
        self.assertIn("enabled?: true;", ts)
        self.assertIn("disabled?: false;", ts)
        self.assertIn("empty_enum?: never;", ts)
        self.assertIn('structured?: { kind: "timer", count: 3 };', ts)

    def test_required_optional_non_identifier_keys_and_missing_required(self) -> None:
        ts = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "req_field": {"type": "string"},
                    "opt_field": {"type": "integer"},
                    "x-header-key": {"type": "string"},
                },
                "required": ["req_field", "x-header-key"],
            },
            type_name="Props",
        )
        self.assertIn("req_field: string;", ts)
        self.assertIn("opt_field?: number;", ts)
        self.assertIn('"x-header-key": string;', ts)

        open_missing = render_json_schema_typescript(
            {
                "type": "object",
                "properties": {"a": {"type": "string"}},
                "required": ["a", "extra_req"],
            },
            type_name="OpenReq",
        )
        self.assertIn("a: string;", open_missing)
        self.assertIn("extra_req: unknown;", open_missing)

    def test_arrays_and_tuples_preserve_items_and_constraints(self) -> None:
        ts = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "tags": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1, "maxLength": 32},
                        "minItems": 1,
                        "maxItems": 8,
                        "uniqueItems": True,
                    },
                    "untyped_items": {"type": "array"},
                    "closed_tuple": {
                        "type": "array",
                        "prefixItems": [{"type": "integer"}, {"type": "string"}],
                        "items": False,
                    },
                    "variadic_tuple": {
                        "type": "array",
                        "prefixItems": [{"type": "string"}],
                        "items": {"type": "number"},
                    },
                    "empty_array": {"type": "array", "items": False},
                },
            },
            type_name="Arrays",
        )
        self.assertIn("tags?: string[];", ts)
        self.assertIn("@minItems 1 | @maxItems 8 | @uniqueItems", ts)
        self.assertIn("@items @minLength 1 | @maxLength 32", ts)
        self.assertIn("untyped_items?: unknown[];", ts)
        self.assertIn("closed_tuple?: [number, string];", ts)
        self.assertIn("variadic_tuple?: [string, ...number[]];", ts)
        self.assertIn("empty_array?: [];", ts)

    def test_unions_nullable_and_combinators(self) -> None:
        ts = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "maybe_str": {"type": ["string", "null"]},
                    "maybe_int": {"type": ["integer", "null"], "minimum": 0},
                    "maybe_items": {
                        "type": ["array", "null"],
                        "items": {"type": "string"},
                        "maxItems": 5,
                    },
                    "legacy_nullable": {"type": "boolean", "nullable": True},
                    "either": {
                        "anyOf": [
                            {"type": "string", "pattern": "^[a-z]+$"},
                            {"type": "integer", "minimum": 1},
                        ]
                    },
                    "exclusive": {
                        "oneOf": [
                            {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False},
                            {"type": "object", "properties": {"b": {"type": "number"}}, "required": ["b"], "additionalProperties": False},
                        ]
                    },
                    "combined": {
                        "allOf": [
                            {"anyOf": [{"type": "string"}, {"type": "number"}]},
                            {"const": "only"},
                        ]
                    },
                },
            },
            type_name="Unions",
        )
        self.assertIn("maybe_str?: string | null;", ts)
        self.assertIn("maybe_int?: number | null;", ts)
        self.assertIn("@integer | @minimum 0", ts)
        self.assertIn("maybe_items?: string[] | null;", ts)
        self.assertIn("@maxItems 5", ts)
        self.assertIn("legacy_nullable?: boolean | null;", ts)
        self.assertIn("either?: string | number;", ts)
        self.assertIn("@anyOf[1] @pattern ^[a-z]+$", ts)
        self.assertIn("@oneOf (must match exactly one branch)", ts)
        self.assertIn('combined?: (string | number) & "only";', ts)

    def test_additional_properties_modes(self) -> None:
        closed_empty = render_json_schema_typescript(
            {"type": "object", "properties": {}, "additionalProperties": False},
            type_name="ClosedEmpty",
        )
        self.assertEqual(closed_empty, "type ClosedEmpty = Record<string, never>;")

        open_empty = render_json_schema_typescript(
            {"type": "object", "additionalProperties": True},
            type_name="OpenEmpty",
        )
        self.assertEqual(open_empty, "type OpenEmpty = Record<string, unknown>;")

        typed_map = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": {"type": "string", "pattern": "^rev[0-9]+$"},
            },
            type_name="RevMap",
        )
        self.assertIn("@additionalProperties @pattern ^rev[0-9]+$", typed_map)
        self.assertIn("type RevMap = Record<string, string>;", typed_map)

        open_with_props = render_json_schema_typescript(
            {
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
                "additionalProperties": True,
            },
            type_name="OpenProps",
        )
        self.assertIn("[key: string]: unknown;", open_with_props)

        closed_with_props = render_json_schema_typescript(
            {
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
                "additionalProperties": False,
            },
            type_name="ClosedProps",
        )
        self.assertNotIn("[key: string]", closed_with_props)

        mixed_typed_addl = render_json_schema_typescript(
            {
                "type": "object",
                "properties": {"count": {"type": "integer"}},
                "required": ["count"],
                "additionalProperties": {"type": "string", "minLength": 1},
            },
            type_name="MixedAddl",
        )
        self.assertIn("count: number;", mixed_typed_addl)
        self.assertIn("& Record<string, string>;", mixed_typed_addl)
        self.assertIn("@additionalProperties @minLength 1", mixed_typed_addl)

    def test_constraints_conditionals_and_comment_safety(self) -> None:
        ts = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": False,
                "minProperties": 1,
                "maxProperties": 5,
                "properties": {
                    "kind": {"type": "string", "enum": ["single", "text"], "default": "single"},
                    "options": {"type": "array", "items": {"type": "string"}, "minItems": 2},
                    "glob": {"type": "string", "pattern": "^[^*]*\\*+([^/*][^*]*\\*+)*/$", "description": "e.g. a*/b"},
                    "payload": {"type": "string", "x-capcore-kind": "bytes", "x-capcore-max_bytes": 1024},
                },
                "if": {"properties": {"kind": {"const": "single"}}, "required": ["kind"]},
                "then": {"required": ["options"]},
                "else": {"not": {"required": ["options"]}},
                "dependentRequired": {"options": ["kind"]},
            },
            type_name="Conditional",
        )
        self.assertIn("@minProperties 1 | @maxProperties 5", ts)
        self.assertIn('@default "single"', ts)
        self.assertIn("@condition if ", ts)
        self.assertIn("then ", ts)
        self.assertIn("else ", ts)
        self.assertIn('@dependentRequired {"options":["kind"]}', ts)
        self.assertIn("@kind bytes | @maxBytes 1024", ts)
        # Comment containing `*/` falls back to `//` line comments so block comments cannot break.
        self.assertIn("// e.g. a*/b", ts)
        self.assertIn("// @pattern ^[^*]*\\*+([^/*][^*]*\\*+)*/$", ts)

    def test_defs_and_recursive_refs_and_unresolved_fallback(self) -> None:
        ts = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": False,
                "$defs": {
                    "TreeNode": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "label": {"type": "string"},
                            "children": {"type": "array", "items": {"$ref": "#/$defs/TreeNode"}},
                        },
                        "required": ["label"],
                    }
                },
                "properties": {
                    "root": {"$ref": "#/$defs/TreeNode"},
                    "broken": {"$ref": "#/$defs/Missing"},
                },
                "required": ["root"],
            },
            type_name="TreeSpec",
        )
        self.assertIn("interface TreeSpec_TreeNode {", ts)
        self.assertIn("children?: TreeSpec_TreeNode[];", ts)
        self.assertIn("root: TreeSpec_TreeNode;", ts)
        self.assertIn("broken?: unknown /* unresolved $ref: #/$defs/Missing */;", ts)

    def test_mapping_payload_usage_guide_and_batch_collision_avoidance(self) -> None:
        spec_a = _spec("foo.bar", display_name="Foo Dot Bar")
        payload_a = spec_a.as_dict()
        payload_a["usage_guide"] = {"version": "2", "text": "Use exact id."}
        ts_single = render_tool_spec_typescript(payload_a)
        self.assertIn("@usage_guide (v2):", ts_single)
        self.assertIn("Use exact id.", ts_single)
        self.assertIn('// capability_id: "foo.bar"', ts_single)

        ts_no_meta = render_tool_spec_typescript(spec_a, include_metadata=False)
        self.assertIn("@capability_id foo.bar", ts_no_meta)
        self.assertNotIn("@risk", ts_no_meta)

        spec_b = _spec("foo_bar", display_name="Foo Underscore Bar")
        batch = render_tool_specs_typescript([spec_a, spec_b], usage_guides={"foo_bar": "Second guide"})
        self.assertIn("interface FooBarInput {", batch)
        self.assertIn("interface FooBar_2Input {", batch)
        self.assertIn("interface ToolCallResult<T>", batch)
        self.assertIn("interface ToolArtifactReference", batch)
        self.assertIn("artifacts: ToolArtifactReference[];", batch)
        self.assertIn("handle: string;", batch)
        self.assertIn("data?: T;", batch)
        self.assertIn("declare function foo_bar(args: FooBarInput): ToolCallResult<FooBarOutput>;", batch)
        self.assertIn("declare function foo_bar_2(args: FooBar_2Input): ToolCallResult<FooBar_2Output>;", batch)
        self.assertIn("@capability_id foo.bar", batch)
        self.assertIn("@capability_id foo_bar", batch)
        self.assertIn("@usage_guide Second guide", batch)
        self.assertEqual(render_tool_specs_typescript([]), "")

    def test_invalid_inputs_raise_explicit_errors(self) -> None:
        with self.assertRaises(TypeError):
            render_tool_spec_typescript("not a spec")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            render_tool_spec_typescript({"capability_id": "  ", "input_schema": {}})
        with self.assertRaises(TypeError):
            render_tool_spec_typescript({"capability_id": "x", "input_schema": "bad"})
        with self.assertRaises(TypeError):
            render_tool_spec_typescript({"capability_id": "x", "input_schema": {}, "output_schema": 123})
        with self.assertRaises(TypeError):
            render_tool_specs_typescript({"capability_id": "x"})  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            render_json_schema_typescript(123)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            render_json_schema_typescript({}, type_name="   ")

    def test_scheduled_tool_spec_background_and_collision(self) -> None:
        raw_browse = TOOL_SPEC_BY_TYPE["browse_memory"]
        self.assertNotIn("background", raw_browse.input_schema.get("properties", {}))

        scheduled_browse = scheduled_tool_spec(raw_browse)
        ts_browse = render_tool_spec_typescript(scheduled_browse)
        self.assertIn("background?: boolean;", ts_browse)
        self.assertIn("Return a task ID immediately without foreground waiting. Defaults to false.", ts_browse)
        # Original canonical spec remains untouched.
        self.assertNotIn("background", raw_browse.input_schema.get("properties", {}))

        # Direct task lifecycle tools keep their own schema untouched by scheduled_tool_spec.
        raw_run = TOOL_SPEC_BY_TYPE["run_command"]
        self.assertIs(scheduled_tool_spec(raw_run), raw_run)

        # Business field named `background` triggers `host_background` without stealing it.
        business_bg = _spec(
            "demo.bg_collision",
            input_schema={
                "type": "object",
                "properties": {
                    "background": {"type": "string", "description": "Canvas background color."},
                },
                "required": ["background"],
                "additionalProperties": False,
            },
        )
        ts_collision = render_tool_spec_typescript(scheduled_tool_spec(business_bg))
        self.assertIn("background: string;", ts_collision)
        self.assertIn("Canvas background color.", ts_collision)
        self.assertIn("host_background?: boolean;", ts_collision)

    def test_ref_comments_and_description_no_miss_no_duplicate(self) -> None:
        # 1) $defs + $anchor: named declaration carries its own doc once; site keeps only its own doc.
        ts_defs = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": False,
                "$defs": {
                    "Node": {
                        "$anchor": "node_anchor",
                        "type": "object",
                        "description": "Shared node definition.",
                        "additionalProperties": False,
                        "properties": {
                            "id": {"type": "string", "description": "Node identifier."},
                        },
                        "required": ["id"],
                    }
                },
                "properties": {
                    "primary": {"$ref": "#/$defs/Node"},
                    "anchored": {"$ref": "#node_anchor", "description": "Anchored reference site."},
                },
                "required": ["primary"],
            },
            type_name="RefDoc",
        )
        self.assertEqual(ts_defs.count("Shared node definition."), 1)
        self.assertEqual(ts_defs.count("Node identifier."), 1)
        self.assertEqual(ts_defs.count("Anchored reference site."), 1)
        self.assertIn("primary: RefDoc_Node;", ts_defs)
        self.assertIn("anchored?: RefDoc_Node;", ts_defs)

        # 2) Inlined local $ref preserves target constraints and fallback description without duplication.
        ts_inline_ref = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "source": {
                        "type": "string",
                        "description": "Canonical source token.",
                        "pattern": "^[a-z]+$",
                        "minLength": 2,
                    },
                    "alias_no_desc": {"$ref": "#/properties/source"},
                    "alias_with_desc": {
                        "$ref": "#/properties/source",
                        "description": "Override alias description.",
                    },
                },
            },
            type_name="InlineRef",
        )
        self.assertIn("alias_no_desc?: string;", ts_inline_ref)
        self.assertIn("alias_with_desc?: string;", ts_inline_ref)
        # Canonical description appears on `source` and as fallback on `alias_no_desc`, not on `alias_with_desc`.
        self.assertEqual(ts_inline_ref.count("Canonical source token."), 2)
        self.assertEqual(ts_inline_ref.count("Override alias description."), 1)
        self.assertEqual(ts_inline_ref.count("@pattern ^[a-z]+$ | @minLength 2"), 3)

        # 3) Plain object items preserves item-level description/constraints without repeating child fields.
        ts_items = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "entries": {
                        "type": "array",
                        "description": "List of entries.",
                        "items": {
                            "type": "object",
                            "description": "Single entry object.",
                            "minProperties": 1,
                            "additionalProperties": False,
                            "properties": {
                                "key": {"type": "string", "description": "Entry key."},
                            },
                        },
                    }
                },
            },
            type_name="PlainItemDesc",
        )
        self.assertIn("@items Single entry object. | @minProperties 1", ts_items)
        self.assertEqual(ts_items.count("Entry key."), 1)

        # 4) Standalone schema with matching description arg does not duplicate schema.description.
        ts_standalone = render_json_schema_typescript(
            {"type": "string", "description": "Top description.", "minLength": 1},
            type_name="Standalone",
            description="Top description.",
        )
        self.assertEqual(ts_standalone.count("Top description."), 1)
        self.assertIn("@minLength 1", ts_standalone)

        # 5) Union branch with properties preserves branch-level description without duplicating child properties.
        ts_branch = render_json_schema_typescript(
            {
                "anyOf": [
                    {
                        "type": "object",
                        "description": "Branch A summary.",
                        "additionalProperties": False,
                        "properties": {"a": {"type": "string", "description": "Field A."}},
                        "required": ["a"],
                    }
                ]
            },
            type_name="BranchDoc",
        )
        self.assertEqual(ts_branch.count("Branch A summary."), 1)
        self.assertEqual(ts_branch.count("Field A."), 1)

    def test_rendered_declarations_compile_with_tsc_when_available(self) -> None:
        tsc_bin = _find_tsc_binary()
        if tsc_bin is None:
            self.skipTest("tsc binary not available in environment")

        scheduled_specs = [scheduled_tool_spec(TOOL_SPEC_BY_TYPE[k]) for k in sorted(TOOL_SPEC_BY_TYPE)]
        builtins_dts = render_tool_specs_typescript(scheduled_specs)
        complex_dts = render_json_schema_typescript(
            {
                "type": "object",
                "additionalProperties": False,
                "$defs": {
                    "Node": {
                        "$anchor": "tree_node",
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "label": {"type": "string"},
                            "children": {"type": "array", "items": {"$ref": "#/$defs/Node"}},
                        },
                        "required": ["label"],
                    }
                },
                "properties": {
                    "root": {"$ref": "#/$defs/Node"},
                    "anchored": {"$ref": "#tree_node"},
                    "inline_ref": {"$ref": "#/properties/root"},
                    "broken_ref": {"$ref": "#/$defs/Missing"},
                    "tuple_field": {
                        "type": "array",
                        "prefixItems": [{"type": "integer"}, {"type": "string"}],
                        "items": {"type": "boolean"},
                    },
                    "mixed_addl": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}},
                        "required": ["id"],
                        "additionalProperties": {"type": "number"},
                    },
                    "union_field": {
                        "anyOf": [{"type": "string"}, {"type": "integer"}],
                        "nullable": True,
                    },
                    "x-custom": {"type": "string", "description": "contains */ token"},
                },
                "required": ["root"],
            },
            type_name="ComplexCompileCheck",
        )
        # Compile the actual return-only fragments shipped in native descriptions,
        # separately from the full loaded interfaces (which declare the same names).
        native_output_dts = "\n\n".join(
            render_tool_output_description(spec).split("```ts\n", 1)[1].rsplit("\n```", 1)[0]
            for spec in scheduled_specs
        )
        source = f"{builtins_dts}\n\n{complex_dts}\ndeclare namespace NativeOutput {{\n{native_output_dts}\n}}\n"
        with tempfile.TemporaryDirectory() as tmpdir:
            dts_path = Path(tmpdir) / "capabilities.d.ts"
            dts_path.write_text(source, encoding="utf-8")
            # A .ts module is checked even with skipLibCheck, so these actual
            # native return fragments get semantic as well as syntax validation.
            native_path = Path(tmpdir) / "native_outputs.ts"
            native_path.write_text("export {};\n" + native_output_dts, encoding="utf-8")
            proc = subprocess.run(
                [tsc_bin, "--noEmit", "--strict", "--skipLibCheck", str(dts_path), str(native_path)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(
                proc.returncode,
                0,
                msg=f"tsc failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}",
            )


def _find_tsc_binary() -> str | None:
    on_path = shutil.which("tsc")
    if on_path:
        return on_path
    repo_root = Path(__file__).resolve().parents[1]
    for candidate in (
        repo_root / "desktop_pet_next" / "node_modules" / ".bin" / "tsc.cmd",
        repo_root / "desktop_pet_next" / "node_modules" / ".bin" / "tsc",
    ):
        if candidate.is_file():
            return str(candidate)
    return None


if __name__ == "__main__":
    unittest.main()
