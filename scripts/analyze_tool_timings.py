#!/usr/bin/env python3
"""Summarize Akane ``tool_execution_timing`` records from a log file.

The script streams the log line by line, keeps only the timing records it can
actually parse, and never copies command bodies or unrelated log text into the
report. Standard library only, no third-party dependencies.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from heapq import heappush, heappushpop
from pathlib import Path

MARKER = "tool_execution_timing"
DEFAULT_TOP = 5

_DECODER = json.JSONDecoder()


def _as_number(value):
    """Return a real number as float; None for bools, strings and other types."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _as_text(value):
    return value if isinstance(value, str) else ""


def _fmt_ms(value):
    return "{:.3f}".format(value)


def parse_marker_line(line):
    """Classify one raw log line as ``skip`` / ``malformed`` / ``record``."""
    index = line.find(MARKER)
    if index < 0:
        return "skip", None
    payload = line[index + len(MARKER):].strip()
    if not payload:
        return "malformed", None
    try:
        data, _ = _DECODER.raw_decode(payload)
    except ValueError:
        return "malformed", None
    if not isinstance(data, dict):
        return "malformed", None
    return "record", data


def normalize_record(data):
    """Return the reportable view of one decoded record, or None if unusable."""
    tool_type = data.get("tool_type")
    if not isinstance(tool_type, str) or not tool_type.strip():
        return None
    duration_ms = _as_number(data.get("duration_ms"))
    if duration_ms is None or duration_ms < 0:
        return None
    started_at = _as_number(data.get("started_at"))
    finished_at = _as_number(data.get("finished_at"))
    interval = None
    if started_at is not None and finished_at is not None and finished_at > started_at:
        interval = (started_at, finished_at)
    return {
        "tool_type": tool_type,
        "scope_id": _as_text(data.get("scope_id")),
        "call_id": _as_text(data.get("call_id")),
        "duration_ms": duration_ms,
        "interval": interval,
    }


def peak_concurrency(intervals):
    """Maximum number of calls open at the same time, using half-open intervals.

    A call whose finish equals the next call's start does not overlap with it.
    """
    events = []
    for start, end in intervals:
        events.append((start, 1))
        events.append((end, -1))
    events.sort(key=lambda item: (item[0], item[1]))
    current = peak = 0
    for _moment, delta in events:
        current += delta
        if current > peak:
            peak = current
    return peak


def analyze(paths, scopes=(), top=DEFAULT_TOP):
    """Stream ``paths`` and build the timing report."""
    report = {
        "files": [str(path) for path in paths],
        "scope_filters": list(scopes),
        "lines_read": 0,
        "records_seen": 0,
        "valid_calls": 0,
        "malformed_records": 0,
        "invalid_records": 0,
        "excluded_by_scope": 0,
        "peak_concurrency": 0,
        "tools": [],
        "scopes_seen": [],
        "slowest_calls": [],
    }
    scope_set = set(scopes)
    tool_totals = {}
    scope_counts = {}
    slowest = []
    intervals = []
    order = 0

    for path in paths:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                report["lines_read"] += 1
                kind, data = parse_marker_line(line)
                if kind == "skip":
                    continue
                report["records_seen"] += 1
                if kind == "malformed":
                    report["malformed_records"] += 1
                    continue
                call = normalize_record(data)
                if call is None:
                    report["invalid_records"] += 1
                    continue
                scope_id = call["scope_id"]
                scope_counts[scope_id] = scope_counts.get(scope_id, 0) + 1
                if scope_set and scope_id not in scope_set:
                    report["excluded_by_scope"] += 1
                    continue

                report["valid_calls"] += 1
                totals = tool_totals.setdefault(
                    call["tool_type"], {"calls": 0, "total_ms": 0.0, "min_ms": None, "max_ms": None})
                totals["calls"] += 1
                totals["total_ms"] += call["duration_ms"]
                if totals["min_ms"] is None or call["duration_ms"] < totals["min_ms"]:
                    totals["min_ms"] = call["duration_ms"]
                if totals["max_ms"] is None or call["duration_ms"] > totals["max_ms"]:
                    totals["max_ms"] = call["duration_ms"]
                if call["interval"] is not None:
                    intervals.append(call["interval"])

                order += 1
                row = {
                    "duration_ms": call["duration_ms"],
                    "tool_type": call["tool_type"],
                    "scope_id": scope_id,
                    "call_id": call["call_id"],
                }
                if top > 0:
                    if len(slowest) < top:
                        heappush(slowest, (row["duration_ms"], order, row))
                    else:
                        heappushpop(slowest, (row["duration_ms"], order, row))

    report["peak_concurrency"] = peak_concurrency(intervals)
    report["tools"] = [
        {
            "tool_type": name,
            "calls": item["calls"],
            "total_ms": round(item["total_ms"], 3),
            "avg_ms": round(item["total_ms"] / item["calls"], 3),
            "min_ms": round(item["min_ms"], 3),
            "max_ms": round(item["max_ms"], 3),
        }
        for name, item in tool_totals.items()
    ]
    report["tools"].sort(key=lambda item: (-item["total_ms"], item["tool_type"]))
    report["scopes_seen"] = [
        {"scope_id": name, "calls": calls}
        for name, calls in sorted(scope_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    report["slowest_calls"] = [
        entry[2] for entry in sorted(slowest, key=lambda item: (-item[0], item[1]))
    ]
    return report


def render_text(report):
    """Render the report as a short, human readable block."""
    lines = ["Tool timing report"]
    lines.append("files: " + (", ".join(report["files"]) if report["files"] else "(none)"))
    lines.append("scope filter: " + (", ".join(report["scope_filters"]) if report["scope_filters"] else "all"))
    lines.append("lines read: {}".format(report["lines_read"]))
    lines.append("timing records: {}".format(report["records_seen"]))
    lines.append("valid calls: {}".format(report["valid_calls"]))
    lines.append("malformed records: {}".format(report["malformed_records"]))
    lines.append("invalid records: {}".format(report["invalid_records"]))
    lines.append("excluded by scope filter: {}".format(report["excluded_by_scope"]))
    lines.append("peak concurrency: {}".format(report["peak_concurrency"]))
    lines.append("")

    if report["tools"]:
        lines.append("By tool:")
        width = max(len(item["tool_type"]) for item in report["tools"])
        for item in report["tools"]:
            lines.append(
                "  {name:<{width}}  {calls:>4} call(s)  total {total:>12} ms  avg {avg:>11} ms"
                "  min {low:>11} ms  max {high:>11} ms".format(
                    name=item["tool_type"], width=width, calls=item["calls"],
                    total=_fmt_ms(item["total_ms"]), avg=_fmt_ms(item["avg_ms"]),
                    low=_fmt_ms(item["min_ms"]), high=_fmt_ms(item["max_ms"])))
    else:
        lines.append("By tool: (no valid calls)")
    lines.append("")

    if report["scopes_seen"]:
        lines.append("Scopes seen (before filter):")
        for item in report["scopes_seen"]:
            lines.append("  {name}  {calls}".format(name=item["scope_id"] or "(none)", calls=item["calls"]))
        lines.append("")

    if report["slowest_calls"]:
        lines.append("Slowest {} call(s):".format(len(report["slowest_calls"])))
        for rank, row in enumerate(report["slowest_calls"], 1):
            lines.append("  {rank}. {ms} ms  {tool}  scope={scope}  call={call}".format(
                rank=rank, ms=_fmt_ms(row["duration_ms"]), tool=row["tool_type"],
                scope=row["scope_id"] or "(none)", call=row["call_id"] or "(none)"))
    else:
        lines.append("Slowest calls: (none)")
    return "\n".join(lines)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="analyze_tool_timings.py",
        description="Summarize tool_execution_timing records from Akane logs.",
        epilog="Only timing records are read; command bodies and other log text are ignored.")
    parser.add_argument("logs", nargs="+", metavar="LOG",
                        help="log file(s) to scan; each file is streamed line by line")
    parser.add_argument("--scope", action="append", default=[], metavar="SCOPE_ID",
                        help="restrict the report to this scope_id (repeatable, matches any)")
    parser.add_argument("--top", type=int, default=DEFAULT_TOP, metavar="N",
                        help="how many of the slowest calls to list (default: {})".format(DEFAULT_TOP))
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    return parser


def _write(text):
    stream = sys.stdout
    try:
        stream.write(text + "\n")
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "utf-8"
        stream.write(text.encode(encoding, "backslashreplace").decode(encoding, "replace") + "\n")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.top < 0:
        parser.error("--top must be zero or greater")
    paths = [Path(item) for item in args.logs]
    for path in paths:
        if not path.is_file():
            print("error: not a readable file: {}".format(path), file=sys.stderr)
            return 2
    try:
        report = analyze(paths, scopes=tuple(args.scope), top=args.top)
    except OSError as exc:
        print("error: {}".format(exc), file=sys.stderr)
        return 2
    text = json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_text(report)
    _write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
