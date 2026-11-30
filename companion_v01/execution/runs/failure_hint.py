"""Bounded recovery cue for an actual failed command; never infer status from stdout."""
from __future__ import annotations

import json
import re

from ...credential_redaction import redact_credentials


_DIAGNOSTIC = re.compile(r"(?:\b\w*(?:error|exception)\b\s*:|\bassert(?:ion)?\s+failed\b|\bnot ok\s+\d|^\s*(?:FAIL(?:ED)?[:\s]|✗|✖)|错误[:：]|断言失败)", re.I)


def command_failure_hint(result, *, status, sanitize):
    if result.tool_type not in {"run_command", "read_task_output"} or status not in {"error", "failed", "timed_out"}:
        return ""
    state = result.state_updates.get("capability_execution") or {}
    ref = str(state.get("task_ref") or "")
    if not re.fullmatch(r"cmd[1-9]\d{0,15}", ref) or state.get("status") not in {"failed", "timed_out"}:
        return ""
    exit_code = state.get("exit_code")
    facts = [f"exit_code={exit_code}"] if type(exit_code) is int else []
    view = 'output_view="tail"'
    excerpt = ""
    # Use only the already selected log view, not a second disk scan. A snippet is
    # quoted evidence, never a guessed cause. Lack of a match does not block recovery.
    for line in str(state.get("output") or "").splitlines():
        prefix = re.match(r"^\s*(\d{1,12})\s*\|\s*", line)
        text = line[prefix.end():].strip() if prefix else line.strip()
        if _DIAGNOSTIC.search(text):
            safe = redact_credentials(sanitize(text))
            snippet = " ".join(safe.split())[:124]
            excerpt = "log=" + json.dumps(snippet, ensure_ascii=False)
            if prefix and state.get("output_view", {}).get("output_source") == "command_log":
                view = f'output_view="range", start_line={max(1, int(prefix[1])-1)}, line_count=4'
            break
    facts.append(f'read_task_output(task_ref="{ref}", {view})')
    if excerpt:
        facts.append(excerpt)
    return "; ".join(facts)
