"""Device business values; model-only columns-v1 rendering is not this contract."""

ELEMENT = {
    "type": "object",
    "properties": {
        "element_id": {"type": "string"}, "name": {"type": ["string", "null"]},
        "role": {"type": "integer", "description": "Windows UIA control type ID, not a role label."}, "automation_id": {"type": "string"},
        "value": {}, "text": {}, "enabled": {"type": ["boolean", "null"]},
        "stable_identity": {"type": "boolean", "description": "False/missing is not an actionable element identity. Use actual screenshot evidence when appropriate."},
    },
    "additionalProperties": True,
}

COMPUTER_USE_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "action_state": {"type": "string", "description": "Input fact, independent of observation: not_started, executed or unknown. Never replay executed/unknown inputs blindly."},
        "observation_state": {"type": "string", "description": "Observation evidence state, not task success (complete/partial/failed/unstable)."},
        "reason": {"type": "string"}, "next_action": {"type": "string"},
        "recovery_hint": {"type": "string"}, "retry_after_ms": {"type": "integer"},
        "windows": {"type": "array", "description": "Live list_windows page, not a frozen enumeration. Deduplicate by window_id; lists may change between pages.", "items": {
            "type": "object", "properties": {
                "window_id": {"type": "string"}, "title": {"type": "string"},
            }, "additionalProperties": True,
        }},
        "total": {"type": "integer", "description": "Current live enumeration count; not a stable cross-page total."},
        "input_enabled": {"type": "boolean"},
        "next_offset": {"type": ["integer", "null"], "description": "Next live list_windows offset, when present."},
        "context_ref": {"type": "string", "description": "Immutable binding to this window/observation/screenshot, never an alias for the latest scene."},
        "window_id": {"type": "string"}, "title": {"type": "string"},
        "owner_window_id": {"type": "string"}, "control_session_id": {"type": "string"},
        "device_epoch": {"type": "string"}, "observation_id": {"type": "string"},
        "captured_at": {"type": "integer"}, "foreground_matches": {"type": "boolean"},
        "window_bounds": {"type": "object", "additionalProperties": True},
        "client_bounds": {"type": "object", "additionalProperties": True},
        "coordinate_space": {"type": "string", "description": "Screenshot inputs use screenshot_pixels; manage_window movement uses desktop coordinates instead."},
        "dpi": {"type": "integer"}, "ax_status": {"type": "string"},
        "text_complete": {"type": "boolean"},
        "focus_evidence": {"type": "object", "additionalProperties": True},
        "elements": {"type": "array", "items": ELEMENT, "description": "Raw UIA object rows in program results, not the model's compressed columns-v1 table. Missing/null/false differ."},
        "detail": {"type": "object", "additionalProperties": True, "description": "Read-only read_element subtree/text with completeness evidence; does not create new operation references."},
        "screenshots": {"type": "array", "items": {
            "type": "object", "properties": {
                "screenshot_id": {"type": "string"}, "width": {"type": "integer"},
                "height": {"type": "integer"}, "coordinate_bounds": {"type": "object", "additionalProperties": True},
            }, "additionalProperties": True,
        }, "description": "Screenshot metadata; pixels are supplied separately to the model. Metadata alone does not mean pixels were viewed."},
        "operation_id": {"type": "string"}, "workflow_id": {"type": "string"},
        "workflow_state": {"type": "string"}, "completed_steps": {"type": "integer"},
        "workflow_kind": {"type": "string", "description": "visual_actions or verified_steps; expect checks do not prove the overall task succeeded."},
        "next_step": {"type": "integer"}, "task_verified": {"type": "boolean"},
        "steps": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "effect_evidence": {"type": "object", "additionalProperties": True},
        "message_target": {"type": "object", "additionalProperties": True},
        "occluder": {"type": "object", "additionalProperties": True},
    },
    "required": ["ok", "action_state", "observation_state"],
    "additionalProperties": True,
}
