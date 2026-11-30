"""Canonical model-facing contracts for progressive Akane skills."""

from __future__ import annotations

from capcore import CapabilityToolSpec


# A loaded skill carries its real instructions and execution coordinates so a
# program can read the guide without parsing the XML-ish model text.
LOAD_SKILL_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "description": "loaded, not_found or error."},
        "name": {"type": "string"},
        "revision": {"type": "string"},
        "resource": {"type": "string"},
        "source": {"type": "string"},
        "execution_cwd": {"type": "string"},
        "execution_path": {"type": "string"},
        "files": {"type": "array", "items": {"type": "string"}},
        "content": {"type": "string", "description": "Skill or resource text actually read."},
        "reason": {"type": "string"},
        "available": {"type": "array", "items": {"type": "string"}},
        "documents": {
            "type": "array",
            "items": {"type": ["object", "string"]},
            "description": "Instruction documents accepted for this load; empty when rejected.",
        },
        "accepted_ids": {"type": "array", "items": {"type": "string"}},
        "accepted_members": {"type": "array", "items": {"type": "object"}},
        "bundle_bytes": {"type": "integer"},
        "missing_capability_ids": {"type": "array", "items": {"type": "string"}},
        "recovery_hint": {"type": "string"},
    },
    "required": ["status", "name"],
}


# Nothing is installed unless the operation really reported valid/published.
MANAGE_SKILL_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "description": "valid, published, or the real rejection status."},
        "name": {"type": "string"},
        "revision": {"type": "string"},
        "replaced": {"type": "boolean"},
        "catalog_revision": {"type": "string"},
        "reason": {"type": "string"},
        "action": {"type": "string"},
        "draft_path": {"type": "string"},
    },
    "required": ["status"],
}


LOAD_SKILL_TOOL_SPEC = CapabilityToolSpec(
    capability_id="load_skill",
    display_name="Load a task skill",
    description=(
        "Read one skill's files from the available-Skills catalog: its SKILL.md instructions, a single "
        "references/ guide, or a script. This is the only skill loader that returns "
        "execution_cwd/execution_path for the files it reads. "
        "Omit resource to load the complete SKILL.md and required tool/manual dependency closure as one "
        "instruction bundle; any unavailable dependency or exceeded budget rejects the whole load "
        "without truncation. "
        "Pass resource with a path relative to the skill directory, such as references/format.md, to read "
        "that one text file. "
        "capability_load(skill:<name>) can also deliver the SKILL.md, bundled together with tool schemas; "
        "prefer that when the instructions and the tool interfaces are wanted in one shot, and use "
        "load_skill when sub-resource files or on-disk execution paths are needed. Do not load the same "
        "skill through both in one turn. "
        "Match the task to the skill description first; do not load every skill. "
        "Scripts are not new tools: execute them through run_command, setting cwd to execution_cwd and "
        "using the execution_path returned for that script resource (SKILL.md's execution_path is not a "
        "script)."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
                "description": "Exact skill name from the available-Skills catalog.",
            },
            "resource": {
                "type": "string",
                "maxLength": 512,
                "description": (
                    "Optional path relative to the skill directory, such as references/format.md. "
                    "Omit it to load SKILL.md."
                ),
            },
        },
        "required": ["name"],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq", "web"),
    output_schema=LOAD_SKILL_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=320 * 1024,
)


MANAGE_SKILL_TOOL_SPEC = CapabilityToolSpec(
    capability_id="manage_skill",
    display_name="Validate or publish an Akane skill",
    description=(
        "Validate or atomically publish a draft under skill_drafts/<name> in the execution workspace. A draft needs UTF-8 SKILL.md with YAML name/description and may include references, scripts and assets. Validate before publishing; publication hot-reloads the next request and grants no permissions. "
        "This tool has no delete action. To remove a managed skill, load_skill to verify its source and execution_cwd, then delete only that exact relative directory under alias:skills and verify. Bundled release skills cannot be deleted. Management requires the trusted desktop or configured owner QQ account."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {
                "type": "string",
                "enum": ["validate", "publish"],
                "description": "Validate without changing the catalog, or atomically publish the draft.",
            },
            "draft_path": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "description": "Directory relative to the execution workspace, normally skill_drafts/<name>.",
            },
            "replace": {
                "type": "boolean",
                "description": "For publish only: replace an existing managed skill with the same name.",
            },
        },
        "required": ["action", "draft_path"],
    },
    risk="medium",
    confirm="never",
    effects=("skill_install",),
    visible_in=("desktop", "qq"),
    output_schema=MANAGE_SKILL_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="idempotent",
    max_result_bytes=8192,
)
