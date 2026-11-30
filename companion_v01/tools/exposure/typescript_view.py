"""Pure TypeScript declaration rendering from canonical ToolSpec and JSON Schema.

Derives model-readable TypeScript interfaces, type aliases, and ambient
function signatures without mutating inputs, introducing a second schema
authority, or fabricating unknown return types.

Coverage profile against the 47 builtin ToolSpecs (with ``scheduled_tool_spec``):
- [BUILTIN-REQUIRED] Used by the 47 builtins: ToolSpec normalization,
  ``usage_guide``/metadata JSDoc headers, collision-free naming, empty/omitted
  ``output_schema`` -> ``unknown``, ``object``/``string``/``array``/``boolean``/
  ``integer``/``["...", "null"]`` types, ``properties``/``required``,
  ``additionalProperties`` (``False``/``True``/omitted/typed map on empty
  ``properties``), string ``enum``, ``items`` constraints, ``minProperties``,
  ``default``, scalar bounds/patterns, and ``*/`` -> ``//`` comment safety
  (e.g. ``project_inspect.file_glob``).
- [GENERAL-SCHEMA] Defensive JSON Schema / external MCP / capability fallbacks
  not exercised by the current 47 builtins (kept for schema fidelity; avoid
  expanding further unless real schemas require it): ``const``, non-string
  ``enum``, ``nullable: true``, ``anyOf``/``oneOf``/``allOf``,
  ``$defs``/``definitions``/``$ref``/``$dynamicRef``/``$anchor``, tuple arrays
  (``prefixItems``/list ``items``), mixed ``properties`` + typed
  ``additionalProperties``, missing-property ``required`` synthesis,
  non-identifier keys, and conditional/extended annotation tags.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
import math
import re
from typing import Any

from capcore import CapabilityToolSpec


_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_SPLIT_WORDS_RE = re.compile(r"[^A-Za-z0-9]+")
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")

# The value returned by ``await tools.call(...)`` is an envelope.  Keeping this
# small shared view beside every generated tool declaration makes the
# ``.data`` boundary explicit without inventing per-tool error DTOs.
_TOOL_CALL_RESULT_DECLARATION = """interface ToolCallError {
  code: string;
  message: string;
  task_ref?: string;
  [key: string]: unknown;
}

interface ToolArtifactReference {
  handle: string;
  source: string;
  sha256?: string;
  delivery_mode?: "file" | "voice" | "both";
  send_to_user?: boolean;
}

interface ToolCallResult<T> {
  kind: "ok" | "error";
  call_ref: string;
  tool_name: string;
  status: string;
  task_ref?: string;
  /** Registered outputs; use exact handles for delivery. Registration is not delivery. */
  artifacts: ToolArtifactReference[];
  data?: T;
  error?: ToolCallError;
  complete?: boolean;
  continuation?: Record<string, unknown>;
}"""

_TS_RESERVED_WORDS = frozenset({
    "any", "as", "async", "await", "bigint", "boolean", "break", "case",
    "catch", "class", "const", "continue", "debugger", "declare", "default",
    "delete", "do", "else", "enum", "export", "extends", "false", "finally",
    "for", "from", "function", "get", "if", "implements", "import", "in",
    "infer", "instanceof", "interface", "is", "keyof", "let", "module",
    "namespace", "never", "new", "null", "number", "object", "of", "package",
    "private", "protected", "public", "readonly", "require", "return", "set",
    "static", "string", "super", "switch", "symbol", "this", "throw", "true",
    "try", "type", "typeof", "undefined", "unique", "unknown", "var", "void",
    "while", "with", "yield",
})

_CONSTRAINT_KEYS = (
    "format",
    "pattern",
    "minLength",
    "maxLength",
    "minimum",
    "exclusiveMinimum",
    "maximum",
    "exclusiveMaximum",
    "multipleOf",
    "minItems",
    "maxItems",
    "uniqueItems",
    "minProperties",
    "maxProperties",
    "contentEncoding",
    "contentMediaType",
    "x-capcore-kind",
    "x-capcore-max_bytes",
)


def render_tool_spec_typescript(
    spec: CapabilityToolSpec | Mapping[str, Any],
    *,
    usage_guide: Any = None,
    include_metadata: bool = True,
    indent: str = "  ",
) -> str:
    """Render one ToolSpec or spec payload mapping as TypeScript declarations."""

    normalized = _extract_tool_spec_record(spec, usage_guide=usage_guide)
    return _render_single_tool_record(
        normalized,
        pascal_prefix=_pascal_identifier(normalized["capability_id"], fallback="Tool"),
        fn_name=_function_identifier(normalized["capability_id"]),
        include_metadata=include_metadata,
        indent=indent,
    )


def render_tool_specs_typescript(
    specs: Iterable[CapabilityToolSpec | Mapping[str, Any]],
    *,
    usage_guides: Mapping[str, Any] | None = None,
    include_metadata: bool = True,
    indent: str = "  ",
) -> str:
    """Render multiple ToolSpecs into one collision-free TypeScript block."""

    if isinstance(specs, (str, bytes, Mapping)):
        raise TypeError("specs must be an iterable of CapabilityToolSpec or Mapping")
    records: list[dict[str, Any]] = []
    guides = usage_guides if isinstance(usage_guides, Mapping) else {}
    for item in specs:
        record = _extract_tool_spec_record(item)
        cap_id = record["capability_id"]
        if cap_id in guides and guides[cap_id] is not None:
            record["usage_guide"] = guides[cap_id]
        records.append(record)
    if not records:
        return ""

    used_prefixes: set[str] = set()
    used_fn_names: set[str] = set()
    blocks: list[str] = []
    for record in records:
        base_prefix = _pascal_identifier(record["capability_id"], fallback="Tool")
        prefix = _claim_unique_name(base_prefix, used_prefixes)
        base_fn = _function_identifier(record["capability_id"])
        fn_name = _claim_unique_name(base_fn, used_fn_names)
        blocks.append(
            _render_single_tool_record(
                record,
                pascal_prefix=prefix,
                fn_name=fn_name,
                include_metadata=include_metadata,
                indent=indent,
            )
        )
    return "\n\n".join(blocks)


def render_tool_output_description(spec: CapabilityToolSpec) -> str:
    """Return-only documentation for native descriptions, not another contract.

    Keep direct native presentation distinct from the orchestration envelope.
    Reuse the full interface renderer's schema semantics without repeating input
    parameters, metadata, usage guides, or the shared envelope interfaces.
    """
    if not isinstance(spec, CapabilityToolSpec):
        raise TypeError("canonical_tool_spec_required")
    output_name = f"{_pascal_identifier(spec.capability_id, fallback='Tool')}Output"
    declaration = render_json_schema_typescript(spec.output_schema, type_name=output_name)
    notes = [
        "Return contract (TypeScript; capability_exec result.data value, not native display):",
    ]
    if spec.output_schema is None or spec.output_schema == {}:
        notes.append("No structured output schema is declared; business fields are unknown.")
    return "\n".join([*notes, "```ts", declaration, "```"])


def render_json_schema_typescript(
    schema: Mapping[str, Any] | bool | None,
    *,
    type_name: str = "Schema",
    description: str = "",
    indent: str = "  ",
) -> str:
    """Render a standalone JSON Schema as a named TypeScript declaration."""

    if schema is not None and not isinstance(schema, (Mapping, bool)):
        raise TypeError("schema must be a Mapping, bool, or None")
    raw_name = str(type_name or "").strip()
    if not raw_name:
        raise ValueError("type_name must be non-empty")
    safe_name = _safe_type_name(raw_name, fallback="Schema")
    ctx = _RenderContext(root_schema=schema if isinstance(schema, Mapping) else {}, prefix=f"{safe_name}_", indent=indent)
    lines: list[str] = []
    if isinstance(schema, Mapping):
        def_blocks = ctx.render_root_defs()
        if def_blocks:
            lines.extend(def_blocks)
    decl = ctx.render_named_declaration(safe_name, schema, extra_doc=description)
    lines.append(decl)
    return "\n\n".join(part for part in lines if part)


def _extract_tool_spec_record(
    spec: CapabilityToolSpec | Mapping[str, Any],
    *,
    usage_guide: Any = None,
) -> dict[str, Any]:
    if isinstance(spec, CapabilityToolSpec):
        raw: dict[str, Any] = {
            "capability_id": spec.capability_id,
            "display_name": spec.display_name,
            "description": spec.description,
            "input_schema": spec.input_schema,
            "output_schema": spec.output_schema,
            "risk": spec.risk,
            "confirm": spec.confirm,
            "effects": tuple(spec.effects),
            "visible_in": tuple(spec.visible_in),
            "spec_version": spec.spec_version,
            "schema_version": spec.schema_version,
            "execution_class": spec.execution_class,
            "idempotency": spec.idempotency,
            "max_result_bytes": spec.max_result_bytes,
            "usage_guide": usage_guide,
        }
    elif isinstance(spec, Mapping):
        raw = dict(spec)
        if usage_guide is not None:
            raw["usage_guide"] = usage_guide
    else:
        raise TypeError("spec must be CapabilityToolSpec or Mapping")

    capability_id = str(raw.get("capability_id") or "").strip()
    if not capability_id:
        raise ValueError("capability_id is required")

    input_schema = raw.get("input_schema")
    if input_schema is not None and not isinstance(input_schema, (Mapping, bool)):
        raise TypeError("input_schema must be a Mapping, bool, or None")

    output_schema = raw.get("output_schema")
    if output_schema is not None and not isinstance(output_schema, (Mapping, bool)):
        raise TypeError("output_schema must be a Mapping, bool, or None")

    return {
        "capability_id": capability_id,
        "display_name": str(raw.get("display_name") or "").strip(),
        "description": str(raw.get("description") or "").strip(),
        "input_schema": input_schema,
        "output_schema": output_schema,
        "risk": str(raw.get("risk") or "").strip(),
        "confirm": str(raw.get("confirm") or "").strip(),
        "effects": tuple(str(x) for x in (raw.get("effects") or ()) if str(x or "").strip()),
        "visible_in": tuple(str(x) for x in (raw.get("visible_in") or ()) if str(x or "").strip()),
        "spec_version": str(raw.get("spec_version") or "").strip(),
        "schema_version": raw.get("schema_version"),
        "execution_class": str(raw.get("execution_class") or "").strip(),
        "idempotency": str(raw.get("idempotency") or "").strip(),
        "max_result_bytes": raw.get("max_result_bytes"),
        "usage_guide": raw.get("usage_guide"),
    }


def _render_single_tool_record(
    record: dict[str, Any],
    *,
    pascal_prefix: str,
    fn_name: str,
    include_metadata: bool,
    indent: str,
) -> str:
    cap_id = record["capability_id"]
    input_name = f"{pascal_prefix}Input"
    output_name = f"{pascal_prefix}Output"

    sections: list[str] = []

    input_schema = record["input_schema"]
    input_root = input_schema if isinstance(input_schema, Mapping) else {}
    input_ctx = _RenderContext(root_schema=input_root, prefix=f"{pascal_prefix}Input_", indent=indent)
    input_defs = input_ctx.render_root_defs()
    sections.extend(input_defs)

    header_lines = _build_tool_header_lines(record, include_metadata=include_metadata)
    if input_schema is None or (isinstance(input_schema, Mapping) and len(input_schema) == 0):
        input_decl = input_ctx.render_named_declaration(
            input_name,
            None,
            extra_header_lines=header_lines,
        )
    else:
        input_decl = input_ctx.render_named_declaration(
            input_name,
            input_schema,
            extra_header_lines=header_lines,
        )
    sections.append(input_decl)

    sections.append(render_json_schema_typescript(record["output_schema"], type_name=output_name, indent=indent))

    sections.append(_TOOL_CALL_RESULT_DECLARATION)
    fn_line = f"declare function {fn_name}(args: {input_name}): ToolCallResult<{output_name}>;"
    if fn_name != cap_id:
        fn_line += f" // capability_id: {json.dumps(cap_id, ensure_ascii=False)}"
    sections.append(fn_line)
    return "\n\n".join(part for part in sections if part)


def _build_tool_header_lines(record: Mapping[str, Any], *, include_metadata: bool) -> list[str]:
    lines: list[str] = []
    cap_id = record["capability_id"]
    display_name = record["display_name"]
    description = record["description"]

    if display_name and display_name != cap_id:
        lines.append(f"{display_name} ({cap_id})")
    else:
        lines.append(cap_id)

    if description:
        if lines:
            lines.append("")
        lines.extend(description.splitlines())

    guide_lines = _format_usage_guide_lines(record.get("usage_guide"))
    if guide_lines:
        lines.append("")
        lines.extend(guide_lines)

    lines.append("")
    lines.append(f"@capability_id {cap_id}")
    if include_metadata:
        meta_parts: list[str] = []
        if record["risk"]:
            meta_parts.append(f"@risk {record['risk']}")
        if record["confirm"]:
            meta_parts.append(f"@confirm {record['confirm']}")
        if record["execution_class"]:
            meta_parts.append(f"@execution_class {record['execution_class']}")
        if record["idempotency"]:
            meta_parts.append(f"@idempotency {record['idempotency']}")
        if record["effects"]:
            meta_parts.append(f"@effects {', '.join(record['effects'])}")
        if record["visible_in"]:
            meta_parts.append(f"@visible_in {', '.join(record['visible_in'])}")
        max_bytes = record["max_result_bytes"]
        if isinstance(max_bytes, int) and not isinstance(max_bytes, bool):
            meta_parts.append(f"@max_result_bytes {max_bytes}")
        if record["spec_version"]:
            meta_parts.append(f"@spec_version {record['spec_version']}")
        schema_ver = record["schema_version"]
        if isinstance(schema_ver, int) and not isinstance(schema_ver, bool) and schema_ver > 0:
            meta_parts.append(f"@schema_version {schema_ver}")
        if meta_parts:
            lines.append(" | ".join(meta_parts))
    return lines


def _format_usage_guide_lines(guide: Any) -> list[str]:
    if guide is None or guide == "":
        return []
    if isinstance(guide, str):
        text = guide.strip()
        if not text:
            return []
        split = text.splitlines()
        return [f"@usage_guide {split[0]}", *split[1:]]
    if isinstance(guide, Mapping):
        version = str(guide.get("version") or "").strip()
        text = str(guide.get("text") or "").strip()
        if text:
            header = f"@usage_guide (v{version}):" if version else "@usage_guide:"
            return [header, *text.splitlines()]
        serialized = _safe_json(dict(guide))
        return [f"@usage_guide {serialized}"]
    return [f"@usage_guide {_safe_json(guide)}"]


class _RenderContext:
    def __init__(self, *, root_schema: Mapping[str, Any], prefix: str, indent: str) -> None:
        self.root_schema = root_schema
        self.prefix = prefix
        self.indent = indent
        self._def_names: dict[str, str] = {}
        self._anchors: dict[str, Mapping[str, Any] | bool] = {}
        self._active_refs: list[str] = []
        self._register_defs_and_anchors()

    def _register_defs_and_anchors(self) -> None:
        # [GENERAL-SCHEMA] Register $defs / definitions and $anchor aliases.
        used_names: set[str] = set()
        for container_key in ("$defs", "definitions"):
            defs = self.root_schema.get(container_key)
            if isinstance(defs, Mapping):
                for raw_name, sub_schema in defs.items():
                    pointer = f"#/{container_key}/{_escape_pointer_segment(str(raw_name))}"
                    ts_name = _claim_unique_name(
                        f"{self.prefix}{_pascal_identifier(str(raw_name), fallback='Def')}",
                        used_names,
                    )
                    self._def_names[pointer] = ts_name
                    if isinstance(sub_schema, Mapping):
                        anchor = sub_schema.get("$anchor")
                        if isinstance(anchor, str) and anchor.strip():
                            self._def_names.setdefault(f"#{anchor.strip()}", ts_name)
        self._collect_anchors(self.root_schema)

    def _collect_anchors(self, node: Any) -> None:
        if not isinstance(node, Mapping):
            return
        anchor = node.get("$anchor")
        if isinstance(anchor, str) and anchor.strip():
            self._anchors[f"#{anchor.strip()}"] = node
        for key in ("$defs", "definitions", "properties", "patternProperties", "dependentSchemas"):
            child_map = node.get(key)
            if isinstance(child_map, Mapping):
                for child in child_map.values():
                    self._collect_anchors(child)
        for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
            child_list = node.get(key)
            if isinstance(child_list, list):
                for child in child_list:
                    self._collect_anchors(child)
        for key in ("items", "additionalProperties", "contains", "not", "if", "then", "else", "propertyNames"):
            if key in node:
                self._collect_anchors(node[key])

    def render_root_defs(self) -> list[str]:
        blocks: list[str] = []
        for container_key in ("$defs", "definitions"):
            defs = self.root_schema.get(container_key)
            if not isinstance(defs, Mapping):
                continue
            for raw_name, sub_schema in defs.items():
                pointer = f"#/{container_key}/{_escape_pointer_segment(str(raw_name))}"
                ts_name = self._def_names[pointer]
                self._active_refs.append(pointer)
                try:
                    blocks.append(self.render_named_declaration(ts_name, sub_schema))
                finally:
                    self._active_refs.pop()
        return blocks

    def render_named_declaration(
        self,
        name: str,
        schema: Any,
        *,
        extra_doc: str = "",
        extra_header_lines: list[str] | None = None,
    ) -> str:
        comment_lines = list(extra_header_lines or [])
        has_extra_doc = bool(str(extra_doc or "").strip())
        if has_extra_doc and not comment_lines:
            comment_lines.extend(str(extra_doc).splitlines())
        schema_notes = self._schema_comment_lines(
            schema,
            include_description=not bool(extra_header_lines or has_extra_doc),
        )
        if schema_notes:
            if comment_lines:
                comment_lines.append("")
            comment_lines.extend(schema_notes)
        header = _format_comment_block(comment_lines, indent="")

        if self._is_plain_interface_object(schema):
            assert isinstance(schema, Mapping)
            body = self._render_object_body(schema, level=0)
            decl = f"interface {name} {body}"
        else:
            ts_type = self.render_type(schema, level=0)
            decl = f"type {name} = {ts_type};"

        return f"{header}\n{decl}" if header else decl

    def _is_plain_interface_object(self, schema: Any) -> bool:
        if not isinstance(schema, Mapping):
            return False
        if any(k in schema for k in ("$ref", "$dynamicRef", "anyOf", "oneOf", "allOf", "const", "enum")):
            return False
        schema_type = schema.get("type")
        if isinstance(schema_type, list):
            return False
        if schema_type is not None and schema_type != "object":
            return False
        if schema_type is None and not any(k in schema for k in ("properties", "required")):
            return False
        if schema.get("nullable") is True:
            return False
        props = schema.get("properties")
        addl = schema.get("additionalProperties")
        has_props = isinstance(props, Mapping) and len(props) > 0
        has_missing_req = self._has_synthesized_required(schema)
        if not has_props and not has_missing_req:
            # Empty objects are rendered more accurately as Record<string, never> / Record<string, ...>.
            return False
        if isinstance(addl, Mapping) and len(addl) > 0:
            # Use `{ ... } & Record<string, V>` so TS2411 index-signature conflicts never occur.
            return False
        return True

    def _has_synthesized_required(self, schema: Mapping[str, Any]) -> bool:
        props = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
        req = schema.get("required") if isinstance(schema.get("required"), list) else []
        addl = schema.get("additionalProperties")
        return addl is not False and any(isinstance(k, str) and k not in props for k in req)

    def render_type(self, schema: Any, *, level: int = 0) -> str:
        if schema is None or schema is True:
            return "unknown"
        if schema is False:
            return "never"
        if not isinstance(schema, Mapping):
            return "unknown"
        if len(schema) == 0:
            return "unknown"

        parts: list[str] = []

        # [GENERAL-SCHEMA] Literal / combinator / $ref dispatch; 47 builtins only hit enum + structural.
        if "$ref" in schema or "$dynamicRef" in schema:
            ref_key = "$ref" if "$ref" in schema else "$dynamicRef"
            ref_type = self._render_ref(str(schema[ref_key]))
            parts.append(ref_type)

        if "const" in schema:
            parts.append(_render_literal(schema["const"]))
        elif "enum" in schema:
            parts.append(_render_enum(schema["enum"]))
        else:
            combinator_types: list[str] = []
            if "allOf" in schema and isinstance(schema["allOf"], list):
                all_members = [
                    self.render_type(branch, level=level)
                    for branch in schema["allOf"]
                ]
                non_unknown = [m for m in all_members if m != "unknown"]
                chosen = non_unknown or (["unknown"] if all_members else [])
                if chosen:
                    combinator_types.append(_join_intersection(chosen))

            if "anyOf" in schema and isinstance(schema["anyOf"], list):
                any_members = [self.render_type(branch, level=level) for branch in schema["anyOf"]]
                if any_members:
                    combinator_types.append(_join_union(any_members))

            if "oneOf" in schema and isinstance(schema["oneOf"], list):
                one_members = [self.render_type(branch, level=level) for branch in schema["oneOf"]]
                if one_members:
                    combinator_types.append(_join_union(one_members))

            base_type = self._render_structural_type(schema, level=level)
            if base_type is not None:
                if combinator_types:
                    # Combine base constraints/properties with combinator branches.
                    if base_type != "unknown":
                        parts.append(base_type)
                else:
                    parts.append(base_type)

            parts.extend(combinator_types)

        if not parts:
            result = "unknown"
        elif len(parts) == 1:
            result = parts[0]
        else:
            non_unknown = [p for p in parts if p != "unknown"]
            result = _join_intersection(non_unknown or ["unknown"])

        if schema.get("nullable") is True and not _union_contains_null(result):
            result = _join_union([result, "null"])
        return result

    def _render_ref(self, ref: str) -> str:
        ref_str = str(ref or "").strip()
        if ref_str in self._def_names:
            return self._def_names[ref_str]
        if ref_str in self._active_refs:
            return f"unknown /* circular $ref: {ref_str} */"
        target = self._resolve_local_ref(ref_str)
        if target is None:
            return f"unknown /* unresolved $ref: {ref_str} */"
        self._active_refs.append(ref_str)
        try:
            return self.render_type(target, level=0)
        finally:
            self._active_refs.pop()

    def _resolve_local_ref(self, ref: str) -> Any:
        if ref == "#":
            return self.root_schema
        if ref in self._anchors:
            return self._anchors[ref]
        if not ref.startswith("#/"):
            return None
        current: Any = self.root_schema
        for raw_segment in ref[2:].split("/"):
            segment = raw_segment.replace("~1", "/").replace("~0", "~")
            if isinstance(current, Mapping) and segment in current:
                current = current[segment]
            elif isinstance(current, list):
                try:
                    idx = int(segment)
                    current = current[idx]
                except (ValueError, IndexError):
                    return None
            else:
                return None
        return current

    def _render_structural_type(self, schema: Mapping[str, Any], *, level: int) -> str | None:
        raw_type = schema.get("type")
        if isinstance(raw_type, list):
            if not raw_type:
                return "never"
            members = [self._render_single_json_type(str(t), schema, level=level) for t in raw_type]
            return _join_union(members)
        if isinstance(raw_type, str):
            return self._render_single_json_type(raw_type, schema, level=level)

        # Infer structural object or array when `type` is omitted.
        if any(k in schema for k in ("properties", "additionalProperties", "required", "patternProperties", "minProperties", "maxProperties")):
            return self._render_object_type(schema, level=level)
        if any(k in schema for k in ("items", "prefixItems", "minItems", "maxItems", "uniqueItems", "contains")):
            return self._render_array_type(schema, level=level)
        return None

    def _render_single_json_type(self, json_type: str, schema: Mapping[str, Any], *, level: int) -> str:
        t = str(json_type or "").strip()
        if t == "string":
            return "string"
        if t in ("number", "integer"):
            return "number"
        if t == "boolean":
            return "boolean"
        if t == "null":
            return "null"
        if t == "array":
            return self._render_array_type(schema, level=level)
        if t == "object":
            return self._render_object_type(schema, level=level)
        return "unknown"

    def _render_array_type(self, schema: Mapping[str, Any], *, level: int) -> str:
        prefix_items = schema.get("prefixItems")
        items = schema.get("items")

        # [GENERAL-SCHEMA] Draft 2020-12 prefixItems & Draft-07 list-items tuple syntax (unused by 47 builtins).
        if isinstance(prefix_items, list):
            tuple_parts = [self.render_type(item, level=level) for item in prefix_items]
            if items is False:
                return f"[{', '.join(tuple_parts)}]"
            if items is None or items is True:
                max_items = schema.get("maxItems")
                if isinstance(max_items, int) and not isinstance(max_items, bool) and max_items == len(prefix_items):
                    return f"[{', '.join(tuple_parts)}]"
                tuple_parts.append("...unknown[]")
                return f"[{', '.join(tuple_parts)}]"
            rest_type = self.render_type(items, level=level)
            tuple_parts.append(f"...{_format_array_of(rest_type)}")
            return f"[{', '.join(tuple_parts)}]"

        # Draft-07 tuple syntax: items as list
        if isinstance(items, list):
            tuple_parts = [self.render_type(item, level=level) for item in items]
            additional_items = schema.get("additionalItems")
            if additional_items is False:
                return f"[{', '.join(tuple_parts)}]"
            if additional_items is not None and additional_items is not True:
                rest_type = self.render_type(additional_items, level=level)
                tuple_parts.append(f"...{_format_array_of(rest_type)}")
                return f"[{', '.join(tuple_parts)}]"
            tuple_parts.append("...unknown[]")
            return f"[{', '.join(tuple_parts)}]"

        if items is False:
            return "[]"
        if items is None or items is True or (isinstance(items, Mapping) and len(items) == 0):
            return "unknown[]"
        elem_type = self.render_type(items, level=level)
        return _format_array_of(elem_type)

    def _render_object_type(self, schema: Mapping[str, Any], *, level: int) -> str:
        props = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
        addl = schema.get("additionalProperties")
        has_missing_req = self._has_synthesized_required(schema)

        if not props and not has_missing_req:
            if addl is False:
                return "Record<string, never>"
            if isinstance(addl, Mapping) and len(addl) > 0:
                val_type = self.render_type(addl, level=level)
                return f"Record<string, {val_type}>"
            return "Record<string, unknown>"

        body = self._render_object_body(schema, level=level)
        if isinstance(addl, Mapping) and len(addl) > 0:
            val_type = self.render_type(addl, level=level)
            if val_type != "unknown":
                return f"{body} & Record<string, {val_type}>"
        return body

    def _render_object_body(self, schema: Mapping[str, Any], *, level: int) -> str:
        props = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
        raw_required = schema.get("required") if isinstance(schema.get("required"), list) else []
        required_set = {item for item in raw_required if isinstance(item, str)}
        addl = schema.get("additionalProperties")

        member_indent = self.indent * (level + 1)
        closing_indent = self.indent * level
        lines: list[str] = ["{"]

        for prop_name, prop_schema in props.items():
            key_str = _format_property_key(str(prop_name))
            optional = "" if prop_name in required_set else "?"
            prop_notes = self._schema_comment_lines(prop_schema, include_description=True)
            if prop_notes:
                lines.append(_format_comment_block(prop_notes, indent=member_indent))
            prop_ts = self.render_type(prop_schema, level=level + 1)
            lines.append(f"{member_indent}{key_str}{optional}: {prop_ts};")

        # Synthesize required keys omitted from `properties` when object is not closed.
        if addl is not False:
            for req_key in raw_required:
                if isinstance(req_key, str) and req_key not in props:
                    key_str = _format_property_key(req_key)
                    if isinstance(addl, Mapping) and len(addl) > 0:
                        req_ts = self.render_type(addl, level=level + 1)
                    else:
                        req_ts = "unknown"
                    lines.append(f"{member_indent}{key_str}: {req_ts};")

        # Open object index signature when additionalProperties is true, omitted, or unknown-typed schema.
        if addl is True or addl is None:
            lines.append(f"{member_indent}[key: string]: unknown;")
        elif isinstance(addl, Mapping):
            if len(addl) == 0 or self.render_type(addl, level=level + 1) == "unknown":
                lines.append(f"{member_indent}[key: string]: unknown;")

        lines.append(f"{closing_indent}}}")
        return "\n".join(lines)

    def _schema_comment_lines(
        self,
        schema: Any,
        *,
        include_description: bool,
        _seen_refs: frozenset[str] = frozenset(),
    ) -> list[str]:
        if not isinstance(schema, Mapping):
            return []
        lines: list[str] = []
        has_own_desc = False
        if include_description:
            title = str(schema.get("title") or "").strip()
            desc = str(schema.get("description") or "").strip()
            if title and title != desc:
                lines.append(title)
                has_own_desc = True
            if desc:
                lines.extend(desc.splitlines())
                has_own_desc = True

        tags = self._collect_constraint_tags(schema)
        if tags:
            lines.append(" | ".join(tags))

        # Preserve nested constraints for arrays, unions, intersections, and conditionals.
        extra_lines = self._collect_nested_constraint_lines(schema)
        lines.extend(extra_lines)

        # [GENERAL-SCHEMA] Inlined local $ref (not a named $defs declaration):
        # preserve target constraints (and target description if site has none).
        for ref_key in ("$ref", "$dynamicRef"):
            if ref_key not in schema:
                continue
            ref_str = str(schema[ref_key] or "").strip()
            if not ref_str or ref_str in self._def_names or ref_str in _seen_refs:
                continue
            target = self._resolve_local_ref(ref_str)
            if isinstance(target, Mapping):
                lines.extend(
                    self._schema_comment_lines(
                        target,
                        include_description=include_description and not has_own_desc,
                        _seen_refs=_seen_refs | {ref_str},
                    )
                )
        return lines

    def _collect_constraint_tags(self, schema: Mapping[str, Any]) -> list[str]:
        tags: list[str] = []
        if schema.get("deprecated") is True:
            tags.append("@deprecated")
        if schema.get("readOnly") is True:
            tags.append("@readonly")
        if schema.get("writeOnly") is True:
            tags.append("@writeOnly")

        raw_type = schema.get("type")
        if raw_type == "integer" or (isinstance(raw_type, list) and "integer" in raw_type):
            tags.append("@integer")

        for key in _CONSTRAINT_KEYS:
            if key not in schema:
                continue
            val = schema[key]
            if key == "uniqueItems":
                if val is True:
                    tags.append("@uniqueItems")
                continue
            if key == "x-capcore-kind":
                if str(val or "").strip() in ("bytes",) or str(val or "").endswith("_bytes"):
                    tags.append(f"@kind {val}")
                continue
            if key == "x-capcore-max_bytes":
                tags.append(f"@maxBytes {val}")
                continue
            if key == "pattern":
                tags.append(f"@pattern {val}")
                continue
            tags.append(f"@{key} {val}")

        if "default" in schema:
            tags.append(f"@default {_safe_json(schema['default'])}")
        if "examples" in schema and isinstance(schema["examples"], list) and schema["examples"]:
            tags.append(f"@examples {_safe_json(schema['examples'])}")

        # If additionalProperties is False and schema has required keys missing from properties, note it.
        props = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
        req = schema.get("required") if isinstance(schema.get("required"), list) else []
        if schema.get("additionalProperties") is False:
            missing_req = [k for k in req if isinstance(k, str) and k not in props]
            if missing_req:
                tags.append(f"@required {', '.join(missing_req)}")

        return tags

    def _collect_nested_constraint_lines(self, schema: Mapping[str, Any]) -> list[str]:
        lines: list[str] = []

        # [BUILTIN-REQUIRED] Array element description & constraints (for plain object
        # items, only item-level description/tags are emitted; child properties are inline).
        items = schema.get("items")
        if isinstance(items, Mapping):
            item_tags = self._collect_constraint_tags(items)
            item_desc = str(items.get("description") or "").strip()
            if item_tags or item_desc:
                parts: list[str] = []
                if item_desc:
                    parts.append(item_desc)
                parts.extend(item_tags)
                lines.append(f"@items {' | '.join(parts)}")
            lines.extend(self._collect_nested_constraint_lines(items))

        # additionalProperties schema constraints
        addl = schema.get("additionalProperties")
        if isinstance(addl, Mapping):
            addl_tags = self._collect_constraint_tags(addl)
            addl_desc = str(addl.get("description") or "").strip()
            if addl_tags or addl_desc:
                parts = ([addl_desc] if addl_desc else []) + addl_tags
                lines.append(f"@additionalProperties {' | '.join(parts)}")
            lines.extend(self._collect_nested_constraint_lines(addl))

        # [GENERAL-SCHEMA] patternProperties / propertyNames / contains / oneOf / anyOf / allOf /
        # if-then-else / dependent* / not (not present in current 47 builtins).
        pattern_props = schema.get("patternProperties")
        if isinstance(pattern_props, Mapping) and pattern_props:
            entries = [
                f"{pat}: {self.render_type(sub, level=0)}"
                for pat, sub in pattern_props.items()
            ]
            lines.append(f"@patternProperties {', '.join(entries)}")

        # propertyNames
        prop_names = schema.get("propertyNames")
        if prop_names is False:
            lines.append("@propertyNames never")
        elif isinstance(prop_names, Mapping) and prop_names:
            lines.append(f"@propertyNames {_safe_json(prop_names)}")

        # contains
        if "contains" in schema:
            c_parts = [f"@contains {_safe_json(schema['contains'])}"]
            if "minContains" in schema:
                c_parts.append(f"@minContains {schema['minContains']}")
            if "maxContains" in schema:
                c_parts.append(f"@maxContains {schema['maxContains']}")
            lines.append(" | ".join(c_parts))

        # oneOf mutual exclusion + branch constraints
        if isinstance(schema.get("oneOf"), list):
            lines.append("@oneOf (must match exactly one branch)")
            for idx, branch in enumerate(schema["oneOf"], start=1):
                b_notes = self._branch_summary_note(branch)
                if b_notes:
                    lines.append(f"@oneOf[{idx}] {b_notes}")

        # anyOf branch constraints
        if isinstance(schema.get("anyOf"), list):
            for idx, branch in enumerate(schema["anyOf"], start=1):
                b_notes = self._branch_summary_note(branch)
                if b_notes:
                    lines.append(f"@anyOf[{idx}] {b_notes}")

        # allOf branch constraints
        if isinstance(schema.get("allOf"), list):
            for idx, branch in enumerate(schema["allOf"], start=1):
                b_notes = self._branch_summary_note(branch)
                if b_notes:
                    lines.append(f"@allOf[{idx}] {b_notes}")

        # Conditionals: if / then / else
        if "if" in schema:
            cond_parts = [f"if {_safe_json(schema['if'])}"]
            if "then" in schema:
                cond_parts.append(f"then {_safe_json(schema['then'])}")
            if "else" in schema:
                cond_parts.append(f"else {_safe_json(schema['else'])}")
            lines.append(f"@condition {' '.join(cond_parts)}")

        # dependentRequired / dependentSchemas / dependencies
        dep_req = schema.get("dependentRequired")
        if isinstance(dep_req, Mapping) and dep_req:
            lines.append(f"@dependentRequired {_safe_json(dict(dep_req))}")

        dep_schemas = schema.get("dependentSchemas")
        if isinstance(dep_schemas, Mapping) and dep_schemas:
            lines.append(f"@dependentSchemas {_safe_json(dict(dep_schemas))}")

        deps = schema.get("dependencies")
        if isinstance(deps, Mapping) and deps:
            lines.append(f"@dependencies {_safe_json(dict(deps))}")

        # not
        if "not" in schema:
            lines.append(f"@not {_safe_json(schema['not'])}")

        return lines

    def _branch_summary_note(self, branch: Any) -> str:
        # [GENERAL-SCHEMA] Branch notes for oneOf/anyOf/allOf.
        if not isinstance(branch, Mapping):
            return ""
        tags = self._collect_constraint_tags(branch)
        desc = str(branch.get("description") or "").strip()
        parts: list[str] = []
        if desc:
            parts.append(desc)
        parts.extend(tags)
        if "if" in branch:
            parts.append(f"if {_safe_json(branch['if'])}")
        if "not" in branch:
            parts.append(f"not {_safe_json(branch['not'])}")
        # Avoid repeating nested object properties already rendered inline.
        has_inline_props = isinstance(branch.get("properties"), Mapping) and bool(branch.get("properties"))
        if not has_inline_props and not parts and "required" in branch and isinstance(branch["required"], list):
            parts.append(f"required: {_safe_json(branch['required'])}")
        return " | ".join(parts)


def _format_comment_block(lines: list[str], *, indent: str) -> str:
    cleaned = [str(line).rstrip() for line in lines]
    while cleaned and not cleaned[0]:
        cleaned.pop(0)
    while cleaned and not cleaned[-1]:
        cleaned.pop()
    if not cleaned:
        return ""
    # If any line contains `*/`, emit `//` line comments so regexes and globs remain verbatim.
    if any("*/" in line for line in cleaned):
        return "\n".join(f"{indent}// {line}" if line else f"{indent}//" for line in cleaned)
    if len(cleaned) == 1:
        return f"{indent}/** {cleaned[0]} */"
    out = [f"{indent}/**"]
    for line in cleaned:
        out.append(f"{indent} * {line}" if line else f"{indent} *")
    out.append(f"{indent} */")
    return "\n".join(out)


def _render_enum(values: Any) -> str:
    if not isinstance(values, list) or not values:
        return "never"
    rendered: list[str] = []
    seen: set[str] = set()
    for item in values:
        lit = _render_literal(item)
        if lit not in seen:
            seen.add(lit)
            rendered.append(lit)
    return " | ".join(rendered)


def _render_literal(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value):
            return repr(value) if not value.is_integer() else str(int(value)) if value == int(value) else repr(value)
        return "number"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        items = ", ".join(_render_literal(item) for item in value)
        return f"[{items}]"
    if isinstance(value, Mapping):
        if not value:
            return "{}"
        entries = ", ".join(f"{_format_property_key(str(k))}: {_render_literal(v)}" for k, v in value.items())
        return f"{{ {entries} }}"
    return "unknown"


def _format_property_key(name: str) -> str:
    if _IDENTIFIER_RE.fullmatch(name):
        return name
    return json.dumps(name, ensure_ascii=False)


def _format_array_of(elem_type: str) -> str:
    if "\n" in elem_type or " | " in elem_type or " & " in elem_type:
        return f"Array<{elem_type}>"
    return f"{elem_type}[]"


def _join_union(parts: list[str]) -> str:
    flat: list[str] = []
    seen: set[str] = set()
    for part in parts:
        item = str(part or "").strip() or "unknown"
        if item not in seen:
            seen.add(item)
            flat.append(item)
    return " | ".join(flat) if flat else "never"


def _join_intersection(parts: list[str]) -> str:
    flat: list[str] = []
    seen: set[str] = set()
    for part in parts:
        item = str(part or "").strip() or "unknown"
        # Parenthesize unions inside intersections so TS precedence is preserved.
        if " | " in item and not (item.startswith("(") and item.endswith(")")) and "\n" not in item:
            item = f"({item})"
        if item not in seen:
            seen.add(item)
            flat.append(item)
    return " & ".join(flat) if flat else "unknown"


def _union_contains_null(ts_type: str) -> bool:
    return ts_type == "null" or " | null" in ts_type or ts_type.startswith("null | ")


def _pascal_identifier(raw: str, *, fallback: str = "Item") -> str:
    spaced = _CAMEL_BOUNDARY_RE.sub(r"\1 \2", str(raw or ""))
    tokens = [tok for tok in _SPLIT_WORDS_RE.split(spaced) if tok]
    if not tokens:
        return fallback
    joined = "".join(tok[0].upper() + tok[1:] for tok in tokens)
    if joined[0].isdigit():
        joined = f"{fallback}{joined}"
    return joined


def _safe_type_name(raw: str, *, fallback: str = "Schema") -> str:
    if _IDENTIFIER_RE.fullmatch(raw) and raw not in _TS_RESERVED_WORDS:
        return raw
    return _pascal_identifier(raw, fallback=fallback)


def _function_identifier(capability_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_$]+", "_", str(capability_id or "").strip()).strip("_")
    if not cleaned:
        cleaned = "capability"
    if cleaned[0].isdigit():
        cleaned = f"_{cleaned}"
    if cleaned in _TS_RESERVED_WORDS:
        cleaned = f"{cleaned}_"
    return cleaned


def _claim_unique_name(base: str, used: set[str]) -> str:
    if base not in used:
        used.add(base)
        return base
    idx = 2
    while f"{base}_{idx}" in used:
        idx += 1
    candidate = f"{base}_{idx}"
    used.add(candidate)
    return candidate


def _escape_pointer_segment(segment: str) -> str:
    return segment.replace("~", "~0").replace("/", "~1")


def _safe_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    except Exception:
        return str(value)


__all__ = [
    "render_json_schema_typescript",
    "render_tool_spec_typescript",
    "render_tool_specs_typescript",
]
