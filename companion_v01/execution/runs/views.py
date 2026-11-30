"""Bounded, literal views over captured command output; no semantic summaries."""
from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from .models import ExecMappedResult
from .feedback import _OPEN_OUTPUT_MARKER, _sanitize_model_text
from ..contracts import EXEC_REASON_OUTPUT_OPEN_AFTER_EXIT

OUTPUT_VIEWS = ("since", "head", "tail", "head_tail", "range", "search")
VIEW_MAX_SCAN_BYTES = 8 * 1024 * 1024
VIEW_TAIL_SCAN_BYTES = 256 * 1024
VIEW_MAX_BYTES = 28 * 1024


def normalize_output_query(call: dict[str, Any]) -> dict[str, Any]:
    view = str(call.get("output_view") or "since")
    if view not in OUTPUT_VIEWS:
        raise ValueError("invalid_output_view")
    result: dict[str, Any] = {"output_view": view}
    for name, default, upper in (("line_count", 80, 1000), ("start_line", 1, 2_147_483_647), ("context_lines", 2, 20)):
        value = call.get(name, default)
        if type(value) is not int or not (0 if name == "context_lines" else 1) <= value <= upper:
            raise ValueError("invalid_output_" + name)
        result[name] = value
    query = call.get("query", "")
    if not isinstance(query, str) or len(query) > 4096 or (view == "search" and not query):
        raise ValueError("output_query_required" if view == "search" else "invalid_output_query")
    result["query"] = query
    if view != "since" and call.get("cursor"):
        raise ValueError("cursor_requires_since_view")
    return result


def select_output_view(
    data: bytes, *, view: str, first_line: int = 1, total_lines: int | None = None,
    leading_partial: bool = False, trailing_partial: bool = False,
    line_count: int = 80, start_line: int = 1, query: str = "", context_lines: int = 2,
    scan_complete: bool = True, max_bytes: int = VIEW_MAX_BYTES,
) -> dict[str, Any]:
    # A bounded byte window can start/end inside UTF-8. Only those incomplete
    # boundary characters are omitted; the captured source is unchanged.
    text = data.decode("utf-8", errors="ignore")
    rows = text.split("\n")
    if rows and not rows[-1]:
        rows.pop()
    rows = [row[:-1] if row.endswith("\r") else row for row in rows]
    if not data:
        rows = []
    count = len(rows)
    byte_starts: list[int] = []
    position = 0
    for raw_row in text.split("\n")[:count]:
        byte_starts.append(position)
        position += len(raw_row.encode("utf-8")) + 1
    indices: set[int] = set()
    match_lines: list[int] = []
    if view == "search":
        for index, row in enumerate(rows):
            if first_line + index < start_line or query not in row:
                continue
            match_lines.append(first_line + index)
            indices.update(range(max(0, index - context_lines), min(count, index + context_lines + 1)))
            if len(match_lines) >= line_count:
                scan_complete = False
                break
    elif view == "range":
        begin = max(0, start_line - first_line)
        indices.update(range(begin, min(count, begin + line_count)))
    elif view == "head":
        indices.update(range(min(count, line_count)))
    elif view == "tail":
        indices.update(range(max(0, count - line_count), count))
    elif view == "head_tail":
        if count <= line_count and scan_complete:
            indices.update(range(count))
        else:
            head_count = min(10, max(1, line_count // 4))
            indices.update(range(min(count, head_count)))
            indices.update(range(max(0, count - (line_count - head_count)), count))
    else:
        raise ValueError("invalid_output_view")

    selected: dict[int, str] = {}
    fragments: list[dict[str, Any]] = []
    byte_ends: dict[int, int] = {}

    def fit(candidates: list[int], budget: int, *, suffix: bool = False) -> None:
        used = 0
        for index in candidates:
            if index in selected:
                continue
            number = first_line + index
            prefix = f"{number} | "
            available = budget - used - len(prefix.encode("utf-8")) - 1
            if available <= 0:
                break
            row = rows[index]
            encoded = row.encode("utf-8")
            if len(encoded) > available and used:
                break
            partial = len(encoded) > available
            shown = (encoded[-available:] if suffix else encoded[:available]).decode("utf-8", errors="ignore")
            selected[index] = prefix + shown
            byte_ends[index] = byte_starts[index] + (len(encoded) if suffix else len(shown.encode("utf-8")))
            if not partial and byte_ends[index] < len(data):
                byte_ends[index] += int(data[byte_ends[index]:byte_ends[index]+1] == b"\r")
                byte_ends[index] += int(data[byte_ends[index]:byte_ends[index]+1] == b"\n")
            used += len(selected[index].encode("utf-8")) + 1
            boundary_partial = (index == 0 and leading_partial) or (index == count - 1 and trailing_partial)
            if partial or boundary_partial:
                fragments.append({"line": number, "partial_line": True,
                    "start_column": None if index == 0 and leading_partial else (len(row) - len(shown) + 1 if suffix else 1),
                    "end_column": None if index == 0 and leading_partial else (len(row) if suffix else len(shown))})

    ordered = sorted(indices)
    if view == "head_tail" and count > line_count:
        split = min(10, max(1, line_count // 4))
        head = [i for i in ordered if i < split]
        fit(head, max_bytes // 2)
        fit(list(reversed([i for i in ordered if i not in head])), max_bytes // 2, suffix=True)
    else:
        fit(list(reversed(ordered)) if view == "tail" else ordered, max_bytes, suffix=view == "tail")

    ranges: list[list[int]] = []
    for index in sorted(selected):
        number = first_line + index
        if ranges and ranges[-1][1] + 1 == number:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    all_source_shown = total_lines is not None and len(selected) == total_lines and not fragments
    return {"output_view": view, "output": "\n".join(selected[i] for i in sorted(selected)),
            "shown_log_lines": ranges, "total_log_lines": total_lines, "partial_lines": fragments,
            "has_omitted_output": not all_source_shown, "scan_complete": bool(scan_complete),
            "matched_log_lines": match_lines, "display_complete": len(selected) == len(indices) and not fragments,
            "next_byte_offset": byte_ends[max(selected)] if selected else len(data)}


def with_output_view(mapped: ExecMappedResult, provider: Any, owner: Any, call: dict[str, Any], *, default: str = "since") -> ExecMappedResult:
    """Apply a view only to a real owned command; never rerun its side effect."""
    view = str(call.get("output_view") or default)
    if view == "since" or not mapped.data.get("run_id") or mapped.event_status in {"unknown", "unavailable", "execution_unknown"}:
        return mapped
    availability = provider.availability()
    if view not in availability.output_views:
        if "output_view" not in call:
            return mapped
        return replace(mapped, model_feedback=mapped.model_feedback + "\noutput_view_unavailable: " + view)
    query = normalize_output_query({**call, "output_view": view})
    result = provider.read_output(owner=owner, run_id=mapped.data["run_id"], **query)
    if not result.get("ok"):
        return replace(mapped, model_feedback=mapped.model_feedback + "\noutput_view_unavailable: " + str(result["reason"]))
    result["output_source"] = "command_log"
    reason = _sanitize_model_text(result["reason"])
    result["reason"] = reason
    feedback = output_view_feedback(result, mapped.data["run_id"], call)
    info = {key: value for key, value in result.items() if key not in {"output", "ok", "next_byte_offset"}}
    return replace(mapped, model_feedback=feedback,
        reason=reason, event_status=result["task_status"],
        event={**mapped.event, "status": result["task_status"], "reason": reason},
        data={**mapped.data, "status": result["task_status"], "exit_code": result["exit_code"], "reason": reason,
              "next_cursor": result["next_cursor"], "output": result["output"], "output_view": info,
              "progress": result.get("progress", {})})


def output_view_feedback(result: dict[str, Any], task_id: str, call: dict[str, Any]) -> str:
    """Use the same factual rendering for command logs and stored tool results."""
    query = normalize_output_query({**call, "output_view": result["output_view"]})
    view = result["output_view"]
    # This is a model projection, not a serialization of the provider's view DTO.
    # Keep the complete DTO (including byte/scan diagnostics) in the caller's
    # state; only actionable display facts belong in every model-facing page.
    metadata = {"task_ref": task_id, **{key: result[key] for key in (
        "output_view", "shown_log_lines", "total_log_lines", "has_omitted_output",
        "task_status", "exit_code", "output_source", "progress",
    ) if key in result}}
    reason = _sanitize_model_text(result.get("reason", ""))
    if reason:
        metadata["reason"] = reason
    for key in ("scan_complete", "display_complete"):
        if result.get(key) is False:
            metadata[key] = False
    if result.get("partial_lines"):
        metadata["partial_lines"] = result["partial_lines"]
    if view == "search" or result.get("matched_log_lines"):
        metadata["matched_log_lines"] = result["matched_log_lines"]
    output = result["output"]
    if not output:
        if view == "search":
            output = "(no matching output)" if result["scan_complete"] else "(no matching output in scanned portion)"
        elif result["total_log_lines"] == 0 and result.get("task_status") == "running":
            output = "(no output yet; task is still running)"
        elif result["total_log_lines"] == 0 and result.get("task_status") in {
            "completed", "failed", "timed_out", "cancelled", "succeeded",
        }:
            output = "(task ended with no output)"
        else:
            output = "(no output in requested view)"
    lines = [json.dumps(metadata, ensure_ascii=False, separators=(",", ":")), output]
    if reason == EXEC_REASON_OUTPUT_OPEN_AFTER_EXIT:
        lines.append(_OPEN_OUTPUT_MARKER)
    ranges = result["shown_log_lines"]
    if result["has_omitted_output"] and ranges:
        next_line = ranges[0][1] + 1 if view in {"head", "head_tail"} else ranges[-1][1] + 1
        if view == "tail":
            next_line = max(1, ranges[0][0] - query["line_count"])
        more = {"task_ref": task_id, "output_view": "range", "start_line": next_line, "line_count": query["line_count"]}
        if view == "head_tail" and len(ranges) > 1 and not result["partial_lines"]:
            # Bound this hint to the complete-line gap, not the already shown tail.
            gap_lines = ranges[1][0] - next_line
            if gap_lines > 0:
                more["line_count"] = min(more["line_count"], gap_lines)
        if view == "search" and (not result["scan_complete"] or not result["display_complete"]):
            more.update(output_view="search", query=query["query"], context_lines=query["context_lines"])
        if result["total_log_lines"] is None or next_line <= result["total_log_lines"]:
            lines.append("read_output: read_task_output(" + json.dumps(more, separators=(",", ":")) + ")")
    if result.get("next_cursor"):
        more = {"task_ref": task_id, "cursor": result["next_cursor"], "output_view": "since"}
        # EOF on a live stream is an available future observation, not a page
        # the model must read next. Waiting policy has one owner in scheduling.
        label = "status_query" if result.get("task_status") == "running" and not result["has_omitted_output"] else "next_call"
        lines.append(label + ": read_task_output(" + json.dumps(more, separators=(",", ":")) + ")")
    return "\n".join(lines)
