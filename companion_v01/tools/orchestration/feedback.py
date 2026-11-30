"""Bounded model presentation of the program's chosen return and host receipts."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any


_PAGE_TOOLS = frozenset({"project_inspect", "run_command", "read_task_output"})
_ACTIVE = frozenset({"accepted", "queued", "running", "paused", "cancelling"})
_PREVIEW_NOTE = "本项仅显示预览。"
_CONTROL_ESCAPES = {code: f"\\u{code:04x}" for code in (*range(32), 127) if code not in (9, 10)}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _fingerprint(value: dict) -> bytes:
    # Keep no additional copy of a child's body. JavaScript object key order
    # can differ from the host order without changing the selected data.
    text = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).digest()


def _is_page(data: object) -> bool:
    return isinstance(data, dict) and (
        data.get("action") == "read" and isinstance(data.get("lines"), list) or isinstance(data.get("output"), str)
    )


class ReturnedPages:
    """Associate unchanged returned pages with actual child receipts, never by position."""

    def __init__(self) -> None:
        self._calls: dict[bytes, str | None] = {}

    def observe(self, response: dict) -> None:
        result = response.get("result") if response.get("kind") in ("task_handle", "task_status") else response
        if not isinstance(result, dict) or result.get("tool_name") not in _PAGE_TOOLS:
            return
        data = result.get("data")
        ref = result.get("call_ref")
        if isinstance(ref, str) and ref and _is_page(data):
            key = _fingerprint(data)
            if self._calls.setdefault(key, ref) != ref:
                self._calls[key] = None  # Two identical pages are not distinguishable by body.

    def call_ref(self, value: Any) -> str | None:
        return self._calls.get(_fingerprint(value)) if _is_page(value) else None


def _one_line(value: str, limit: int = 240) -> str:
    line = " ".join(value.splitlines()).translate(_CONTROL_ESCAPES)
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _literal_text(value: str) -> str:
    return value.replace("\r\n", "\n").translate(_CONTROL_ESCAPES)


def _return_text(value: Any) -> str:
    """Print normal data compactly, then any nested multiline text as its own block.

    JSON escapes line breaks, so a selected file body would otherwise arrive as
    one unreadable line. The compact copy keeps the structure and refers to the
    block; only the block repeats the text the caller chose to return.
    """
    blocks: list[tuple[str, str]] = []

    def separate(item: Any, where: str) -> Any:
        if isinstance(item, str) and ("\n" in item or "\r" in item):
            blocks.append((where, _literal_text(item)))
            return f"〈见下正文 {len(blocks)}〉"
        if isinstance(item, list):
            return [separate(child, f"{where}[{i}]") for i, child in enumerate(item)]
        if isinstance(item, dict):
            return {key: separate(child, f"{where}.{key}" if where else str(key)) for key, child in item.items()}
        return item

    if isinstance(value, str):
        return _literal_text(value) or '""'
    rendered = _json(separate(value, ""))
    return "\n\n".join([rendered, *(f"〈正文 {i}：{where}〉\n{text}" for i, (where, text) in enumerate(blocks, 1))])


def _value_label(name: Any, where: str = "") -> str:
    """Name a returned value by its own key/index, never as an opaque position."""
    key = _one_line(_json(name), 80)
    return f"程序返回 {where}{key}"


def _pair_body(item: Any) -> tuple[str, str] | None:
    """A returned ``[name, text]`` pair: the name is a heading, not a payload line.

    Naming the pair is what makes a list of per-file results readable; the
    text belongs directly under that name rather than repeated in a JSON row.
    """
    if isinstance(item, list) and len(item) == 2 and isinstance(item[0], str) and isinstance(item[1], str):
        name = item[0].strip()
        if name and len(name) <= 160 and "\n" not in name:
            return name, item[1]
    return None


def _item_label(item: Any, index: int) -> str:
    """Use a returned pair's own path; an index alone says nothing about the file."""
    pair = _pair_body(item)
    if pair is not None:
        return f"程序返回 {_one_line(pair[0], 160)}"
    return _value_label(f"[{index}]")


def _is_section_worthy(item: Any) -> bool:
    """Would this value read better under its own name than inside one blob?

    Only a child receipt or a body that needs real line breaks qualifies.
    Plain scalars and small objects stay grouped so a data return is not
    shredded into a dozen headings.
    """
    if isinstance(item, dict):
        return "call_ref" in item or _is_page(item)
    return isinstance(item, str) and ("\n" in item or "\r" in item)


def _reader_call(candidate: Any) -> str:
    if not isinstance(candidate, dict):
        return ""
    tool = candidate.get("type")
    if tool not in {"project_inspect", "read_task_output"}:
        return ""
    call = f"{tool}({_json({key: val for key, val in candidate.items() if key != 'type'})})"
    return call if len(call) <= 1200 else ""


def _native_page(data: dict) -> tuple[str, str]:
    """Use the producer's line/column or numbered log, not synthetic line numbers."""
    continuation = _reader_call(data.get("continuation"))
    partial = data.get("complete") is False
    if data.get("action") == "read":
        rows = data["lines"]
        source = _one_line(str(data.get("path") or ""))
        revision = _one_line(str(data.get("revision") or ""), 40)
        header = f"文件：{source} · {revision}" if revision else f"文件：{source}"
        if rows:
            header += f" · 原页源码行 {rows[0]['line']}–{rows[-1]['line']}"
        lines = [header]
        for row in rows:
            column = f":{row['column'] + 1}" if row["column"] else ""
            lines.append(f"{row['line']}{column} | {_literal_text(row['text'])}")
        if not rows:
            lines.append("（本页没有源码行）")
        if not continuation:
            continuation = _reader_call(data.get("diagnostics", {}).get("next_range_call"))
            if continuation:
                return "\n".join(lines), f"下一源码范围：{continuation}"
    else:
        fields = {
            key: data[key]
            for key in (
                "status",
                "exit_code",
                "reason",
                "artifact_status",
                "artifact_reason",
                "generated_resources",
                "feedback_notes",
            )
            if data.get(key) is not None
        }
        lines = [f"日志/任务：{_json(fields)}", _literal_text(data["output"]) or "（本页无日志输出）"]
        view = data.get("output_view") or {}
        if view.get("has_omitted_output"):
            lines.append("原日志视图只显示部分行。")
        if not continuation and data.get("next_cursor") and data.get("task_ref"):
            continuation = _reader_call(
                {"type": "read_task_output", "task_ref": data["task_ref"], "cursor": data["next_cursor"]}
            )
    if continuation:
        return "\n".join(lines), f"原工具后续页：{continuation}"
    if partial:
        return "\n".join(lines), "原工具页未完整返回；未提供可展示的续读调用。"
    return "\n".join(lines), ""


@dataclass(frozen=True)
class _Section:
    heading: str
    body: str = ""
    footer: str = ""

    @property
    def overhead(self) -> int:
        return len(self.heading) + len(self.footer) + 4 + (len(_PREVIEW_NOTE) + 1 if self.body else 0)

    def render(self, budget: int) -> tuple[str, bool]:
        body = self.body
        omitted = len(body) > budget
        if omitted:
            end = body.rfind("\n", 0, budget)
            # Keep complete numbered lines when they fit. Still show a useful
            # start for a source with extremely long first lines.
            body = body[:end] if end > budget // 3 else body[: max(0, budget - 1)] + ("…" if budget else "")
            body = (body + "\n" if body else "") + _PREVIEW_NOTE
        return "\n".join(part for part in (self.heading, body, self.footer) if part), omitted


def _bound_sections(header: str, sections: list[_Section], budget: int) -> tuple[str, bool]:
    # Reserve headings and readback before allocating bodies. A large first
    # child cannot use the rest of the batch's display allowance.
    remaining = budget - len(header) - 60  # Reserve the omitted-items notice.
    visible: list[_Section] = []
    for section in sections:
        if section.overhead > remaining:
            break
        visible.append(section)
        remaining -= section.overhead
    short_first = sorted(len(section.body) for section in visible if section.body)
    share = remaining
    for i, size in enumerate(short_first):
        share = remaining // (len(short_first) - i)
        if size > share:
            break
        remaining -= size
    rendered = [header]
    omitted = len(visible) < len(sections)
    for section in visible:
        text, clipped = section.render(share)
        rendered.append(text)
        omitted |= clipped
    if len(visible) < len(sections):
        rendered.append(f"本页未展示其余 {len(sections) - len(visible)} 项。")
    return "\n\n".join(rendered), omitted


def render_orchestration_feedback(payload: dict, pages: ReturnedPages, *, budget: int) -> tuple[str, bool]:
    """Render only the worker's selected value plus the actual subcall index."""
    header = f"【capability_exec】脚本 {payload['status']} · {payload['execution_id']}"
    ledger = payload.get("subcalls", [])
    refs = {entry["call_ref"]: entry for entry in ledger}
    selected: dict[str, tuple[str, str]] = {}
    other: list[_Section] = []

    def present(value: Any, label: str) -> None:
        # A returned envelope explicitly names the child. Program-made values
        # can choose its display text but cannot mint a host status or cursor.
        is_envelope = (
            isinstance(value, dict)
            and "call_ref" in value
            and value.get("kind")
            in (
                "ok",
                "error",
                "task_handle",
            )
        )
        native_ref = pages.call_ref(value)
        ref = value.get("call_ref") if is_envelope else native_ref
        entry = refs.get(ref) if isinstance(ref, str) else None
        if (
            entry is not None
            and ref not in selected
            and (not is_envelope or value.get("tool_name") == entry["tool_name"])
        ):
            data = value.get("data") if is_envelope else value
            if native_ref == ref or pages.call_ref(data) == ref:
                body, footer = _native_page(data)
            elif is_envelope and value["kind"] == "ok" and "data" in value:
                body, footer = _return_text(data), ""
            elif is_envelope and value["kind"] == "error":
                body, footer = _return_text(value.get("error")), ""
            else:
                body, footer = _return_text(value), ""
            if is_envelope and value.get("artifacts"):
                body += "\n产物：" + _return_text(value["artifacts"])
            # Keep the continuation hint out of the body: a preview can clip the
            # body, and losing the only page-forward path would strand the reader.
            selected[ref] = (label, body, footer)
        else:
            # The heading already carries a returned pair's own name, so only
            # its text belongs underneath; repeating the name in a JSON row was
            # the noise this rendering is meant to remove.
            pair = None if is_envelope else _pair_body(value)
            other.append(_Section(label, _return_text(pair[1] if pair else value)))

    if "value" in payload:
        value = payload["value"]
        if isinstance(value, list) and value and all(isinstance(item, (dict, list, str)) for item in value):
            for i, item in enumerate(value, 1):
                present(item, _item_label(item, i))
        elif (
            isinstance(value, dict)
            and "kind" not in value
            and any(_is_section_worthy(item) for item in value.values())
            and not _is_page(value)
        ):
            # A script that maps readable names to what it read should show each
            # name as its own heading, not one anonymous "程序返回" block.
            for name, item in value.items():
                present(item, _value_label(name))
        else:
            present(value, "程序返回")
    elif "error" in payload:
        other.append(_Section("脚本错误", _return_text(payload["error"])))

    sections = []
    for entry in ledger:
        ref = entry["call_ref"]
        # Auto-wait can leave both a wait and a call receipt with the same ref.
        # Pair the program body only with the final receipt for that operation.
        if refs[ref] is not entry:
            continue
        tool, status = (_one_line(str(entry[key]), 100) for key in ("tool_name", "status"))
        heading = f"【子调用 {_one_line(ref, 64)}】{tool or '任务'} · {entry['operation']} · {status}"
        if entry.get("error_code"):
            heading += f" · {_one_line(str(entry['error_code']), 120)}"
        label, body, next_page = selected.get(ref, ("", "", ""))
        footer = []
        task_ref = entry.get("task_ref")
        if task_ref and not task_ref.startswith("sync:"):
            action = "查询状态" if status in _ACTIVE else "回读本项"
            footer.append(f"{action}：read_task_output({_json({'task_ref': task_ref})})")
        if next_page:
            footer.append(next_page)
        section_body = "\n".join(part for part in (label, body) if part)
        sections.append(_Section(heading, section_body, "\n".join(footer)))
    if payload.get("console"):
        console = "\n".join(f"{row['level']} | {_literal_text(row['message'])}" for row in payload["console"])
        dropped = payload.get("console_dropped_count")
        sections.append(_Section("控制台" + (f"（另省略 {dropped} 条）" if dropped else ""), console))
    workspace = payload.get("workspace", {})
    if workspace.get("status") not in (None, "unchanged", "committed") or workspace.get("ok") is False:
        sections.append(_Section("工作区状态", _return_text(workspace)))
    diagnostics = payload.get("diagnostics", {})
    if diagnostics.get("unsettled_inflight_calls") or diagnostics.get("cleanup_results"):
        sections.append(
            _Section(
                "清理与未结算调用",
                _return_text(
                    {
                        key: diagnostics[key]
                        for key in ("unsettled_inflight_calls", "cleanup_results")
                        if key in diagnostics
                    }
                ),
            )
        )
    return _bound_sections(header, ([*other, *sections] if "error" in payload else [*sections, *other]), budget)
