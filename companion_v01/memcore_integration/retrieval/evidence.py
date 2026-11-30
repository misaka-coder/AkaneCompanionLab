"""Keep selected native evidence records for host-only display, before flattening.

This call-local adapter forwards the real read exactly once. Native validation,
pagination, selection and receipts still use the unmodified result. No second query
or persistent display ledger is introduced.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Mapping


class MemoryEvidenceCapture:
    """The two native read methods and config required by their dispatcher."""

    def __init__(self, system: Any) -> None:
        self.system = system
        self.result: Mapping[str, Any] | None = None
        self.timeline = False

    @property
    def config(self):
        return self.system.config

    def read_timeline(self, **arguments):
        result = self.system.read_timeline(**arguments)
        self.timeline = True
        self.result = result
        return result

    def open_memory(self, **arguments):
        result = self.system.open_memory(**arguments)
        self.result = result
        return result

    def attach(self, projected: dict[str, Any]) -> dict[str, Any]:
        raw = self.result
        if raw is None or not projected.get("ok"):
            return projected
        if not self.timeline and raw.get("view") != "sources":
            # content.result is arbitrary user evidence, not a navigation DTO.
            return projected
        keyword = raw.get("source_mode") == "keyword_filtered"
        batch = (raw.get("result") or {}).get("items")
        items = batch if isinstance(batch, list) else [raw]
        blocks = []
        for item in items:
            payload = item.get("result") or {}
            rows = (item.get("messages") if "messages" in item else payload.get("messages"))
            if rows is None:
                rows = [row for unit in payload.get("source_units", []) for row in unit["entries"]]
            if not rows:
                # Semantic-card sources are not raw dialogues. Leave their
                # native text and metadata untouched rather than invent rows.
                if batch:
                    blocks.append({"memory_id": item.get("memory_id", ""), "rows": [],
                                   "empty_text": item.get("reason") or "child episode cards are listed in sources"})
                continue
            evidence = []
            for row in rows:
                copy = dict(row)
                evidence.append(copy)
            blocks.append({"memory_id": item.get("memory_id", ""), "rows": evidence})
        if not blocks:
            return projected
        return {**projected, "_host_evidence": {"timezone": self.system.timezone, "batch": isinstance(batch, list),
            "keyword": keyword, "blocks": blocks}}


def render_memory_evidence(evidence: Mapping[str, Any], *, source_reference: Callable[[str], str],
                           memory_reference: Callable[[str], str]) -> str:
    """Render copied selected rows; never parse source-like lines in user prose."""
    from memcore.projection.text import render_timeline

    blocks = []
    seen = set()
    for block in evidence["blocks"]:
        rows, shared = [], []
        for original in block["rows"]:
            sid = original["source_id"]
            if sid in seen:
                shared.append(source_reference(sid))
                continue
            seen.add(sid)
            row = dict(original)
            content = str(row["content"])
            if evidence["keyword"]:
                # Keyword source rows already have the package's source anchor
                # prepended. Only that first producer-owned marker is changed.
                marker = "[source_id=" + json.dumps(sid, ensure_ascii=False)
                if not content.startswith(marker):
                    raise ValueError("native_keyword_source_anchor_missing")
                row["content"] = "[source_id=" + json.dumps(source_reference(sid), ensure_ascii=False) + content[len(marker):]
            else:
                anchor = {"source_id": source_reference(sid)}
                for key in ("actor_id", "target_actor_id"):
                    if row.get(key):
                        anchor[key] = row[key]
                        row[key] = ""
                labels = "; ".join(key + "=" + json.dumps(value, ensure_ascii=False) for key, value in anchor.items())
                row["content"] = f"[{labels}]\n{content}"
            rows.append(row)
        body = render_timeline(rows, tz=evidence["timezone"]) if rows else str(block.get("empty_text") or "")
        if shared:
            body += "\n[shared source_ids: " + ", ".join(dict.fromkeys(shared)) + "; original text appears earlier in this page]"
        if evidence["batch"]:
            body = f"[memory_id={memory_reference(block['memory_id'])}]\n{body}"
        blocks.append(body)
    return "\n\n".join(blocks)
