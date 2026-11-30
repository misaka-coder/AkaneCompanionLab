"""Public browser business values, independent of model feedback and pixels."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from .managed.models import BrowserPageResult


BROWSER_PAGE_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "backend": {"type": "string", "enum": ["managed", "personal_chrome"]},
        "action": {"type": "string"},
        "status": {"type": "string"},
        "reason": {"type": "string"},
        "action_state": {"type": "string", "description": "Input execution fact, not task success. executed/unknown must not be replayed blindly."},
        "observation_state": {"type": "string", "description": "Observation completeness is independent of the input execution state."},
        "text": {"type": "string", "description": "This page of captured evidence, without model feedback headers. Page through continuation, not by repeating the original action."},
        "complete": {"type": "boolean", "description": "All pages of this captured view have been consumed; not a guarantee that the entire website or AX tree was captured."},
        "continuation": {"type": ["object", "null"], "description": "Exact next read call. Remove type before tools.call('browser_page', args); retain all other fields.", "additionalProperties": True},
        "url": {"type": "string"},
        "title": {"type": "string"},
        "snapshot_id": {"type": "string", "description": "Managed frozen capture ID; continuation never refreshes it."},
        "observation_id": {"type": "string", "description": "Target evidence ID, not authorization. A new observation is needed after state-changing actions."},
        "page_revision": {"type": "string"},
        "shown_chars": {"type": "integer", "minimum": 0},
        "total_chars": {"type": "integer", "minimum": 0},
        "screenshot_id": {"type": "string"},
        "screenshot_handle": {"type": "string", "description": "Registered managed screenshot, not proof of delivery. Pixels are supplied separately to the model."},
        "viewport": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
        "screenshot_dimensions": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
        "visual_status": {"type": "string"},
        "page_changed": {"type": "string"},
        "retryable": {"type": "boolean", "description": "A recovery hint, never permission to repeat an executed or unknown input."},
        "next_action": {"type": "string"},
        "candidates": {"type": "array", "description": "Managed visible link candidates. Candidate indexes belong to the returned observation only.", "items": {
            "type": "object", "properties": {
                "candidate_index": {"type": "integer", "minimum": 1},
                "kind": {"type": "string"}, "title": {"type": "string"},
                "url": {"type": "string"}, "ref": {"type": "string"},
            }, "required": ["candidate_index", "kind", "title", "url"], "additionalProperties": False,
        }},
        "elements": {"type": "array", "description": "Personal Chrome AX rows (snapshot/elements view); fields are backend supplied. Read_text uses text instead.", "items": {
            "type": "object", "properties": {
                "ref": {"type": "string"}, "role": {"type": "string"}, "name": {"type": "string"},
                "value": {}, "url": {"type": "string"}, "details_omitted": {"type": "boolean"},
            }, "additionalProperties": True,
        }},
        "browser_session_id": {"type": "string"}, "device_epoch": {"type": "string"},
        "view": {"type": "string"}, "total": {"type": "integer"},
        "next_cursor": {"type": ["string", "null"]},
        "tabs": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "tab_id": {"type": "string"}, "request_key": {"type": "string"},
        "input_ready": {"type": "boolean"},
        "download_id": {"type": "string"}, "download_status": {"type": "string"},
        "download_filename": {"type": "string"}, "attachment_handle": {"type": "string"},
        "attachment_id": {"type": "string"},
        "step_results": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "dialog_events": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "capabilities": {"type": "object", "additionalProperties": True},
    },
    "required": ["ok", "backend", "action_state", "observation_state"],
    "additionalProperties": True,
}


def managed_browser_value(result: BrowserPageResult, *, text: str, url: str = "", title: str = "",
                          continuation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Copy captured evidence, never the instructional/model rendering."""
    return {
        "ok": result.ok, "backend": "managed", "action": result.action, "status": result.status,
        "url": url, "title": title, "text": text, "reason": result.reason,
        "action_state": result.action_state, "observation_state": result.observation_state,
        "complete": result.complete, "continuation": deepcopy(continuation),
        "snapshot_id": result.snapshot_id, "observation_id": result.observation_id,
        "page_revision": result.page_revision, "shown_chars": result.shown_chars,
        "total_chars": result.total_chars, "screenshot_id": result.screenshot_id,
        "viewport": list(result.viewport), "screenshot_dimensions": list(result.screenshot_dimensions),
        "visual_status": result.visual_status, "page_changed": result.page_changed,
        "retryable": result.retryable, "next_action": result.next_action,
        "candidates": deepcopy(list(result.candidates)),
        "download_id": result.download_id, "download_status": result.download_status,
        "download_filename": result.download_filename, "attachment_handle": result.attachment_handle,
        "attachment_id": result.attachment_id, "dialog_events": deepcopy(list(result.dialog_events)),
        "step_results": deepcopy(list(result.step_results)),
    }
