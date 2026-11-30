"""Model-only memory navigation references over the existing HostJobStore.

Targets retain original policy credentials. Resolving a name is not permission:
all restored calls still enter MemoryReadPolicy.prepare and normal evidence accounting.
Only documented navigation fields and native presentation headers are projected.
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

from .references import memory_reference_scope

_REFERENCE = re.compile(r"(memory|source|match|page)[1-9][0-9]*\Z")
_ID_FIELDS = {"memory_id": "memory", "within_memory_id": "memory", "source_id": "source", "anchor_source_id": "source"}
_ID_LISTS = {"memory_ids": "memory", "returned_memory_ids": "memory", "source_ids": "source", "returned_source_ids": "source"}
_CARD_NODE_TYPES = frozenset({"episodic", "semantic"})


def _rewrite_card_memory_id_line(text: str, raw_id: str, short_ref: str) -> str:
    if not text or not raw_id or not short_ref or raw_id == short_ref:
        return text
    raw_line = f"memory_id: {json.dumps(raw_id, ensure_ascii=False)}"
    ref_line = f"memory_id: {json.dumps(short_ref, ensure_ascii=False)}"
    lines = text.splitlines()
    changed = False
    for index, line in enumerate(lines):
        if line == raw_line:
            lines[index] = ref_line
            changed = True
    return "\n".join(lines) if changed else text


class MemoryModelReferences:
    def __init__(self, store: Any, context: Any = None, *, coordinates: Mapping[str, str] | None = None,
                 read_policy: Any = None) -> None:
        self.store = store
        coords = dict(coordinates if coordinates is not None else context.memory_coordinates)
        if coordinates is None and read_policy is not None and getattr(context, "agent_session", None) is None:
            private = read_policy._private_scope(context)
            if private is not None and private.shared:
                coords["profile_user_id"], coords["session_id"] = private.memory_identity
        self.scope = memory_reference_scope(**coords)
        self.current_conversation = ("master" if (coords["profile_user_id"], coords["session_id"]) == ("master", "master")
            else "group:" + coords["session_id"].removeprefix("qq_group_shared_")
            if coords["session_id"].startswith("qq_group_shared_") and coords["profile_user_id"] == coords["session_id"] else "current")

    def _conversation(self, value: str) -> str:
        return "current" if value == self.current_conversation else value

    def reference(self, value: str, *, kind: str, conversation: str = "current", tool: str = "") -> str:
        if not value or self.store is None:
            return value
        target = json.dumps([1, "memory_navigation", self._conversation(conversation), tool, value], ensure_ascii=False, separators=(",", ":"))
        return self.store.tool_reference(scope=self.scope, kind=kind, target=target)

    def memory_id(self, value: str, *, conversation: str = "current") -> str:
        return self.reference(value, kind="memory", conversation=conversation)

    def source_id(self, value: str, *, conversation: str = "current") -> str:
        return self.reference(value, kind="source", conversation=conversation)

    def structured_sources(self, result: Mapping[str, Any], *, conversation: str = "") -> list[dict[str, Any]]:
        """Project captured native evidence rows into short-referenced structured sources."""
        evidence = result.get("_host_evidence")
        if not isinstance(evidence, Mapping):
            return []
        origin = str(result.get("conversation") or conversation or "current")
        keyword = bool(evidence.get("keyword"))
        entries: list[dict[str, Any]] = []
        seen_source_ids: set[str] = set()
        for block in evidence.get("blocks") or []:
            if not isinstance(block, Mapping):
                continue
            raw_memory_id = str(block.get("memory_id") or "").strip()
            memory_ref = self.memory_id(raw_memory_id, conversation=origin) if raw_memory_id else ""
            for row in block.get("rows") or []:
                if not isinstance(row, Mapping):
                    continue
                raw_source_id = str(row.get("source_id") or "").strip()
                if not raw_source_id or raw_source_id in seen_source_ids:
                    continue
                seen_source_ids.add(raw_source_id)
                source_ref = self.source_id(raw_source_id, conversation=origin)
                item: dict[str, Any] = {"source_id": source_ref}
                if memory_ref:
                    item["memory_id"] = memory_ref
                for key in ("role", "actor_id", "actor_display_name", "entry_type", "kind"):
                    val = str(row.get(key) or "").strip()
                    if val:
                        item[key] = val
                if isinstance(row.get("timestamp"), int) and not isinstance(row.get("timestamp"), bool):
                    item["timestamp"] = row["timestamp"]
                raw_content = row.get("content")
                if isinstance(raw_content, str):
                    clean_content = raw_content
                    if keyword:
                        marker = "[source_id=" + json.dumps(raw_source_id, ensure_ascii=False)
                        if clean_content.startswith(marker):
                            end = clean_content.find("]\n", len(marker))
                            if end != -1:
                                clean_content = clean_content[end + 2 :]
                            else:
                                clean_content = clean_content.replace(raw_source_id, source_ref)
                    item["content"] = clean_content
                entries.append(item)
        return entries

    def _resolve(self, value: Any, *, kind: str, tool: str) -> tuple[Any, str]:
        if not isinstance(value, str) or not _REFERENCE.fullmatch(value):
            return value, ""
        match = _REFERENCE.fullmatch(value)
        if match.group(1) != kind:
            raise ValueError("memory_reference_kind_mismatch")
        saved = self.store.resolve_tool_reference(scope=self.scope, kind=kind, reference=value) if self.store is not None else None
        if saved is None:
            raise ValueError("memory_reference_unknown")
        payload = json.loads(saved)
        if not isinstance(payload, list) or len(payload) != 5 or payload[:2] != [1, "memory_navigation"]:
            raise ValueError("memory_reference_mismatch")
        _, _, conversation, saved_tool, original = payload
        if kind in {"page", "match"} and saved_tool != tool:
            raise ValueError("memory_reference_tool_mismatch")
        return original, conversation

    def resolve_call(self, call: Mapping[str, Any], *, tool: str) -> dict[str, Any]:
        output = dict(call)
        origins = set()
        for key, kind in {**_ID_FIELDS, "match_ref": "match", "cursor": "page"}.items():
            if key not in output:
                continue
            output[key], conversation = self._resolve(output[key], kind=kind, tool=tool)
            if conversation:
                origins.add(conversation)
        if isinstance(output.get("memory_ids"), list):
            values = []
            for item in output["memory_ids"]:
                original, conversation = self._resolve(item, kind="memory", tool=tool)
                values.append(original)
                if conversation:
                    origins.add(conversation)
            output["memory_ids"] = values
        if len(origins) > 1:
            raise ValueError("memory_ids_span_multiple_conversations")
        if origins:
            conversation = next(iter(origins))
            if output.get("conversation") is not None and self._conversation(output["conversation"]) != conversation:
                raise ValueError("memory_conversation_conflict")
            # Signed page/match credentials already encode the origin. In
            # particular, match_ref must remain the only selector for policy.
            if not output.get("cursor") and not output.get("match_ref"):
                output.setdefault("conversation", conversation)
        return output

    def present(self, result: Mapping[str, Any], *, tool: str, conversation: str = "") -> dict[str, Any]:
        origin = str(result.get("conversation") or conversation or "current")
        raw = dict(result)
        evidence = raw.pop("_host_evidence", None)
        output = self._page(raw, tool=tool, conversation=origin) if self.store is not None else raw
        if evidence is not None:
            from companion_v01.memcore_integration.retrieval.evidence import render_memory_evidence
            output["text"] = render_memory_evidence(evidence,
                source_reference=lambda value: self.source_id(value, conversation=origin),
                memory_reference=lambda value: self.memory_id(value, conversation=origin))
        return output

    def _page(self, page: Mapping[str, Any], *, tool: str, conversation: str) -> dict[str, Any]:
        """Walk only native navigation containers, never arbitrary evidence JSON."""
        output = dict(page)
        conversation = str(page.get("conversation") or conversation)
        for key, kind in _ID_FIELDS.items():
            if isinstance(page.get(key), str):
                output[key] = self.reference(page[key], kind=kind, conversation=conversation)
        for key, kind in _ID_LISTS.items():
            if isinstance(page.get(key), list):
                output[key] = [self.reference(item, kind=kind, conversation=conversation) if isinstance(item, str) else item for item in page[key]]
        for key in ("next_cursor", "cursor", "match_ref"):
            if isinstance(page.get(key), str) and page[key]:
                output[key] = self.reference(page[key], kind="match" if key == "match_ref" else "page", conversation=conversation,
                                             tool="open_memory" if key == "match_ref" else tool)
        for key in ("cards", "items", "navigation", "suggested_next_actions", "source_nodes", "sources", "matches"):
            if isinstance(page.get(key), list):
                output[key] = [self._page(item, tool=tool, conversation=conversation) if isinstance(item, Mapping) else item for item in page[key]]
        for key in ("coverage", "match_preview"):
            if isinstance(page.get(key), Mapping):
                output[key] = self._page(page[key], tool=tool, conversation=conversation)
        for key in ("arguments", "next_call", "continuation"):
            if isinstance(page.get(key), Mapping):
                output[key] = self._page(page[key], tool=str(page.get("tool") or tool), conversation=conversation)
        # A content view's result is user evidence, not navigation. Sources and
        # card views have a documented native result schema.
        if isinstance(page.get("result"), Mapping):
            if page.get("view") != "content":
                output["result"] = self._page(page["result"], tool=tool, conversation=conversation)
            elif page.get("node_type") in _CARD_NODE_TYPES:
                content_result = dict(page["result"])
                card = content_result.get("card")
                if isinstance(card, Mapping) and isinstance(card.get("memory_id"), str) and card["memory_id"]:
                    card_copy = dict(card)
                    card_copy["memory_id"] = self.reference(card["memory_id"], kind="memory", conversation=conversation)
                    content_result["card"] = card_copy
                output["result"] = content_result
            elif isinstance(page.get("memory_ids"), list) and isinstance(page["result"].get("items"), list):
                batch_result = dict(page["result"])
                batch_result["items"] = [
                    self._page(item, tool=tool, conversation=conversation) if isinstance(item, Mapping) else item
                    for item in page["result"]["items"]
                ]
                output["result"] = batch_result
        if isinstance(output.get("text"), str) and output["text"]:
            text = output["text"]
            if (
                page.get("view") == "content"
                and page.get("node_type") in _CARD_NODE_TYPES
                and isinstance(page.get("memory_id"), str)
                and page["memory_id"]
            ):
                text = _rewrite_card_memory_id_line(text, page["memory_id"], str(output.get("memory_id") or ""))
            elif (
                isinstance(page.get("memory_ids"), list)
                and isinstance(page.get("result"), Mapping)
                and isinstance(page["result"].get("items"), list)
            ):
                for raw_item in page["result"]["items"]:
                    if not isinstance(raw_item, Mapping):
                        continue
                    raw_id = raw_item.get("memory_id")
                    if not isinstance(raw_id, str) or not raw_id:
                        continue
                    item_conv = str(raw_item.get("conversation") or conversation)
                    short_ref = self.reference(raw_id, kind="memory", conversation=item_conv)
                    if short_ref and short_ref != raw_id:
                        text = text.replace(f"[memory_id={raw_id} status=", f"[memory_id={short_ref} status=")
                        if raw_item.get("node_type") in _CARD_NODE_TYPES:
                            text = _rewrite_card_memory_id_line(text, raw_id, short_ref)
            output["text"] = text
        # Logical-unit IDs and request/result hashes are accounting identities,
        # not callable selectors; retain them in the original receipt only.
        for key in ("returned_logical_unit_ids", "receipt", "source_descriptor", "raw_result_hash", "request_hash", "result_hash"):
            output.pop(key, None)
        return output
