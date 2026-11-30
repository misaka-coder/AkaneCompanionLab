from __future__ import annotations

from capcore import CapabilityToolSpec

from ...project_workspaces.writing import PROJECT_PATCH_MAX_CHARS, PROJECT_WRITE_MAX_CHARS


MANAGE_PROJECT_WORKSPACE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="manage_project_workspace",
    display_name="Manage coding project workspace",
    description=(
        "Manage durable coding directories; registration is optional for inspect/write/patch. create requires display_name and makes a managed directory; open requires an existing host path, including user-specified Desktop locations. "
        "The catalog is user-wide; selection is conversation-local and shared within a QQ group. Actor permissions still apply. Selection sets the default cwd and alias:project; explicit cwd overrides one call. close clears selection without changing files or permissions."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "create", "open", "select", "archive", "current", "close"],
                "description": "Operation selector; each action uses only its declared action-specific fields.",
            },
            "workspace_id": {"type": "string", "pattern": "^proj_[a-f0-9]{32}$"},
            "display_name": {
                "type": "string",
                "minLength": 1,
                "maxLength": 80,
                "description": "Required for create; optional label for open. Do not use name, title, goal, or steps.",
            },
            "path": {
                "type": "string",
                "minLength": 1,
                "maxLength": 2048,
                "description": "open 时使用的真实宿主绝对目录；必须先由 Shell 输出确认，不要猜测。",
            },
            "include_archived": {"type": "boolean"},
        },
        "required": ["action"],
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "reason": {"type": "string"},
            "workspace_id": {"type": "string"},
            "selected_workspace_id": {"type": "string"},
            "alias": {"type": "string"},
            "working_directory": {"type": "string"},
            "workspaces": {"type": "array", "items": {"type": "object"}},
        },
        "required": ["status"],
        "additionalProperties": True,
    },
    risk="medium",
    confirm="never",
    effects=("project_workspace_state",),
    visible_in=("desktop", "qq"),
    spec_version="1.3.0",
    schema_version=3,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=32 * 1024,
)


PROJECT_INSPECT_TOOL_SPEC = CapabilityToolSpec(
    capability_id="project_inspect",
    display_name="Inspect project source",
    description=(
        "List paths, search source, or read UTF-8 line ranges with revisions. Omitted cwd uses the selected project or execution root; pass one of cwd, workspace_id, or an absolute path to target another location. "
        "Send only the selected action's fields. Search skips standard dependency/cache/build directories but ignores .gitignore. Follow returned continuation calls for remaining content; cursors bind the original location, session and source. next_range_call starts a new range before EOF."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {"type": "string", "enum": ["list", "search", "read"]},
            "workspace_id": {"type": "string", "pattern": "^proj_[a-f0-9]{32}$"},
            "cwd": {
                "type": "string",
                "maxLength": 512,
                "description": "Optional execution cwd. Uses the same relative, alias, and absolute-directory rules as run_command.",
            },
            "path": {
                "type": "string",
                "minLength": 1,
                "maxLength": 1024,
                "description": "Required for read; file path relative to cwd/project, or an absolute host path. list/search default to . for the selected root.",
            },
            "pattern": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "description": "list only: basename glob at any depth, or root-relative path glob. * stays within a segment; ** matches zero or more directories. Both / and Windows separators are accepted.",
            },
            "max_depth": {"type": "integer", "minimum": 0, "maximum": 20, "description": "list only: traversal depth; default 2."},
            "query": {"type": "string", "minLength": 1, "maxLength": 4096, "description": "Required for search: non-empty content to match."},
            "file_glob": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "description": "search only: basename glob (*.py) or root-relative path glob (src/**/*.ts). * stays within a segment; ** matches zero or more directories. Both / and Windows separators are accepted.",
            },
            "match_mode": {"type": "string", "enum": ["literal", "regex"], "description": "search only: query syntax; default literal. Regex uses the Python regex engine."},
            "result_mode": {"type": "string", "enum": ["lines", "files", "count"], "description": "search only: matching lines, matching file paths, or matching-line count per file; default lines."},
            "context_lines": {"type": "integer", "minimum": 0, "maximum": 10, "description": "search only: neighboring lines around each match; default 0."},
            "case_sensitive": {"type": "boolean", "description": "search only: match letter case; default true."},
            "include_hidden": {"type": "boolean", "description": "list/search only: include hidden files and directories; default false."},
            "start_line": {"type": "integer", "minimum": 1, "description": "read only: first source line, 1-based; default 1."},
            "line_count": {"type": "integer", "minimum": 1, "maximum": 2000, "description": "read only: requested source lines; default 400. Does not limit search matches."},
            "cursor": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Continuation token returned by a previous page; omit on the first call. Repeat the same action and selectors with this cursor; "
                    "the cursor never embeds source text or the search query."
                ),
            },
        },
        "required": ["action"],
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "action": {"type": "string"},
            "workspace_id": {"type": "string"},
            "effective_cwd": {"type": "string"},
            "path": {"type": "string"},
            "sha256": {"type": "string"},
            "complete": {"type": "boolean"},
            "next_cursor": {"type": "string"},
            "revision": {"type": "string"},
            "lines": {"type": "array", "description": "Read page fragments. line is 1-based, column is a 0-based character offset; complete marks the end of this source line. Join text fragments without display headers.",
                "items": {"type": "object", "properties": {"line": {"type": "integer"}, "column": {"type": "integer"}, "text": {"type": "string"}, "complete": {"type": "boolean"}}, "required": ["line", "column", "text", "complete"], "additionalProperties": False}},
            "entries": {"type": "array", "description": "Program list/search page. Each entry has index and value, or json_fragment/offset/next_offset/complete for oversized entries. Concatenate fragments by index then JSON.parse; never parse display text.", "items": {"type": "object"}},
            "continuation": {"type": ["object", "null"], "description": "Next call arguments, including type. Remove type when passing arguments to tools.call."},
            "diagnostics": {"type": "object", "description": "Range/scan metadata; next_range_call starts a new read range and reached_eof distinguishes range completion from file end."},
        },
        "required": ["status"],
        "additionalProperties": True,
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq"),
    spec_version="1.6.0",
    schema_version=4,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=64 * 1024,
)


WORKSPACE_EDIT_TOOL_SPEC = CapabilityToolSpec(
    capability_id="edit",
    display_name="Replace literal text in a project file",
    description=(
        "Replace one literal occurrence of old_string with new_string in an existing UTF-8 file. "
        "This is the preferred single-file edit: write the current text, not a diff. old_string is tried literally first, then with relaxed trailing whitespace, indentation and inner spacing, so a near-miss on formatting still applies; it must still locate exactly one place unless replace_all is true, and should include a few surrounding lines when the text is short or repeated. "
        "Use write_file to create a file or replace its whole content, and apply_patch for multi-file or structural changes. "
        "expected_revision is optional: omit it for a normal edit, or pass the revision returned by project_inspect or a prior edit/write to reject an intervening change. "
        "Omitted cwd uses the selected project or execution root; pass one of cwd, workspace_id, or an absolute path to target another location."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "workspace_id": {"type": "string", "pattern": "^proj_[a-f0-9]{32}$"},
            "cwd": {
                "type": "string",
                "maxLength": 512,
                "description": "Optional execution cwd using the same path rules as run_command.",
            },
            "path": {
                "type": "string",
                "minLength": 1,
                "maxLength": 1024,
                "description": "Path relative to cwd/project, or an absolute host file path.",
            },
            "old_string": {
                "type": "string",
                "minLength": 1,
                "maxLength": PROJECT_WRITE_MAX_CHARS,
                "description": "Current text to replace. Matched literally first; whitespace and indentation differences fall back to looser matching, and a looser match is reported as matched_by.",
            },
            "new_string": {
                "type": "string",
                "maxLength": PROJECT_WRITE_MAX_CHARS,
                "description": "Replacement text; an empty string deletes the matched text.",
            },
            "replace_all": {
                "type": "boolean",
                "default": False,
                "description": "Replace every matched occurrence instead of requiring a unique match.",
            },
            "expected_revision": {
                "type": "string",
                "pattern": "^(?:rev[1-9][0-9]*|[a-fA-F0-9]{64})$",
                "description": "Optional revision from project_inspect or a prior edit/write; rejects an intervening change.",
            },
        },
        "required": ["path", "old_string", "new_string"],
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["succeeded", "failed", "rejected"]},
            "reason": {"type": "string"},
            "workspace_id": {"type": "string"},
            "effective_cwd": {"type": "string"},
            "path": {"type": "string"},
            "replacements": {"type": "integer", "minimum": 1},
            "matched_by": {
                "type": "string",
                "enum": ["exact_crlf", "exact_lf", "unescaped", "line_trimmed", "line_stripped", "whitespace_collapsed"],
                "description": "Present only when the text did not match byte-for-byte; names the relaxed rule that applied.",
            },
            "bytes": {"type": "integer"},
            "sha256": {"type": "string"},
            "revision": {"type": "string"},
        },
        "required": ["status"],
        "additionalProperties": True,
    },
    risk="medium",
    confirm="never",
    effects=("project_file_write",),
    visible_in=("desktop", "qq"),
    spec_version="1.1.0",
    schema_version=3,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=16 * 1024,
)


WORKSPACE_WRITE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="write_file",
    display_name="Write a project file atomically",
    description=(
        "Atomically create or replace one UTF-8 file, optionally guarded by its prior revision. For a local single-file change, prefer edit; use apply_patch for multi-file or structural changes. Omitted cwd uses the selected project or execution root; pass one of cwd, workspace_id, or an absolute path to target another location. Registration is optional."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "workspace_id": {"type": "string", "pattern": "^proj_[a-f0-9]{32}$"},
            "cwd": {
                "type": "string",
                "maxLength": 512,
                "description": "Optional execution cwd using the same path rules as run_command.",
            },
            "path": {
                "type": "string",
                "minLength": 1,
                "maxLength": 1024,
                "description": "Path relative to cwd/project, or an absolute host file path.",
            },
            "content": {"type": "string", "maxLength": PROJECT_WRITE_MAX_CHARS},
            "expected_revision": {"type": "string", "pattern": "^(?:rev[1-9][0-9]*|[a-fA-F0-9]{64})$", "description": "Revision returned by project_inspect/read or a prior write; rejects intervening changes."},
            "mode": {
                "type": "string",
                "enum": ["create", "replace", "create_or_replace"],
                "description": "Write mode; default create_or_replace. create fails if the file already exists; replace requires an existing file.",
            },
        },
        "required": ["path", "content"],
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["succeeded", "failed", "rejected"]},
            "reason": {"type": "string"},
            "workspace_id": {"type": "string"},
            "effective_cwd": {"type": "string"},
            "path": {"type": "string"},
            "created": {"type": "boolean"},
            "replaced": {"type": "boolean"},
            "bytes": {"type": "integer"},
            "sha256": {"type": "string"},
            "revision": {"type": "string"},
        },
        "required": ["status"],
        "additionalProperties": True,
    },
    risk="medium",
    confirm="never",
    effects=("project_file_write",),
    visible_in=("desktop", "qq"),
    spec_version="1.3.0",
    schema_version=3,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=16 * 1024,
)


WORKSPACE_PATCH_TOOL_SPEC = CapabilityToolSpec(
    capability_id="apply_patch",
    display_name="Apply a count-free source patch",
    description=(
        "For one literal replacement in one existing file, prefer edit: it takes old_string/new_string and needs no diff syntax. "
        "Apply a count-free UTF-8 patch bounded by *** Begin Patch / *** End Patch. Use one *** Update File:, *** Add File: or *** Delete File: section per file; hunks follow original source order. Rename with *** Move to: after Update File. "
        "Update hunks use @@ or @@ <anchor>, space-prefixed context, - removals and + additions. Add File lines all start with +; Delete File has no body. *** End of File anchors to EOF. A context-only hunk can position a following insertion; updates otherwise require an edit or rename. Existing context and final-newline convention are preserved. "
        "Use enough context to select the intended occurrence; matching tolerates whitespace and common punctuation variants. Context lines are compared as whole lines, so quote a row in full when you can; a fragment of a single very long row (a table row, a minified record) still matches when it fits exactly one row, and the hunk then rewrites that whole row. A fragment fitting several rows is reported, never guessed. On mismatch, inspect substring_candidates for rows containing your text and similar_regions for nearby lines; when expected_context_truncated is true, read the file because the echoed context is shortened. All paths, revisions and hunks are checked before writing; rejection changes no file. On rollback_failed, inspect failed_paths before retrying. "
        "Omitted cwd uses the selected project or execution root; pass either cwd or workspace_id to override it. Registration is optional."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "workspace_id": {"type": "string", "pattern": "^proj_[a-f0-9]{32}$"},
            "cwd": {
                "type": "string",
                "maxLength": 512,
                "description": "Optional execution cwd using the same path rules as run_command; patch paths stay relative to it.",
            },
            "patch": {
                "type": "string",
                "minLength": 1,
                "maxLength": PROJECT_PATCH_MAX_CHARS,
                "description": (
                    "Count-free patch text bounded by *** Begin Patch and *** End Patch. Never include numeric "
                    "unified-diff ranges such as @@ -10,2 +10,3 @@. Example: *** Begin Patch\\n*** Update File: "
                    "src/app.py\\n@@\\n-old_value\\n+new_value\\n*** End Patch"
                ),
            },
            "expected_files": {
                "type": "object",
                "additionalProperties": {"type": "string", "pattern": "^(?:rev[1-9][0-9]*|[a-fA-F0-9]{64})$"},
                "description": "Map each original file path to its last returned revision, e.g. {\"src/app.py\":\"rev1\"}; all versions are checked before commit. Unused paths and conflicting guards for the same file are rejected.",
            },
        },
        "required": ["patch"],
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["succeeded", "failed", "rejected"]},
            "reason": {"type": "string"},
            "workspace_id": {"type": "string"},
            "effective_cwd": {"type": "string"},
            "files": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "path": {"type": "string"},
                        "source_path": {
                            "type": "string",
                            "description": "Original project-relative path for rename operations.",
                        },
                        "operation": {
                            "type": "string",
                            "enum": ["update", "create", "delete", "rename"],
                        },
                        "bytes": {"type": "integer", "minimum": 0},
                        "sha256": {
                            "type": "string",
                            "pattern": "^$|^[a-f0-9]{64}$",
                            "description": "Result SHA-256, or an empty string after deletion.",
                        },
                        "revision": {"type": "string", "description": "Scoped revision reference replacing SHA-256 in public and program results."},
                        "changed_ranges": {"type": "array", "items": {"type": "object"}},
                        "change_ranges_complete": {"type": "boolean"},
                        "change_ranges_reason": {"type": "string"},
                        "byte_content_changed": {"type": "boolean"},
                        "line_terminators_changed": {"type": "boolean"},
                    },
                    "required": ["path", "operation", "bytes"],
                    "anyOf": [{"required": ["sha256"]}, {"required": ["revision"]}],
                },
            },
        },
        "required": ["status"],
        "additionalProperties": True,
    },
    risk="medium",
    confirm="never",
    effects=("project_file_write",),
    visible_in=("desktop", "qq"),
    spec_version="2.6.0",
    schema_version=5,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=32 * 1024,
)


__all__ = [
    "MANAGE_PROJECT_WORKSPACE_TOOL_SPEC",
    "PROJECT_INSPECT_TOOL_SPEC",
    "WORKSPACE_EDIT_TOOL_SPEC",
    "WORKSPACE_PATCH_TOOL_SPEC",
    "WORKSPACE_WRITE_TOOL_SPEC",
]
