"""Scope-bound capability directory and exact contract loading.

This module is a projection over the already-resolved handler map. It does not
register a second capability authority and never reads provider configuration,
paths, credentials, or MCP connection internals into the model-facing catalog.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from capcore import CapabilityResult, CapabilityToolSpec

from ...skills.contracts import SkillSnapshot
from ..definitions.discovery import CAPABILITY_LOAD_TOOL_SPEC, CAPABILITY_SEARCH_TOOL_SPEC, CAPABILITY_LIST_TOOL_SPEC, CAPABILITY_INVOKE_TOOL_SPEC, MANAGE_TOOL_EXPOSURE_TOOL_SPEC
from .contracts import contract_snapshot, scope_key
from ..contracts import BaseToolHandler, ToolExecutionContext, ToolExecutionResult
from ..protocol.names import canonical_tool_name
from .planner import DEFAULT_LOAD_MAX_BYTES, plan_capability_load


CAPABILITY_SEARCH_TOOL_ID = CAPABILITY_SEARCH_TOOL_SPEC.capability_id
CAPABILITY_LOAD_TOOL_ID = CAPABILITY_LOAD_TOOL_SPEC.capability_id
MANAGE_TOOL_EXPOSURE_TOOL_ID = MANAGE_TOOL_EXPOSURE_TOOL_SPEC.capability_id
CAPABILITY_DISCOVERY_TOOL_IDS = frozenset({CAPABILITY_SEARCH_TOOL_ID, CAPABILITY_LOAD_TOOL_ID, "capability_list", "capability_invoke", MANAGE_TOOL_EXPOSURE_TOOL_ID})
_DEFAULT_SEARCH_LIMIT = 12
_MAX_SEARCH_LIMIT = 32
_MAX_LOAD_IDS = 32
_CURSOR_TAG_BYTES = 16


class PromptSkillSample:
    """Scratch value shared by discovery and rendering in one prompt assembly only."""

    def __init__(self) -> None:
        self._sample: tuple[Any, SkillSnapshot] | None = None

    def clear(self) -> None:
        self._sample = None

    def capture(self, registry: Any, snapshot: Any) -> None:
        # Degraded/last-good reads must not replace the renderer's normal read and diagnostics.
        if isinstance(snapshot, SkillSnapshot) and not snapshot.diagnostics:
            self._sample = (registry, snapshot)

    def for_registry(self, registry: Any) -> SkillSnapshot | None:
        return self._sample[1] if self._sample is not None and self._sample[0] is registry else None


def visible_tool_result_messages(messages):
    """Text from actual provider-visible tool results, including Anthropic blocks.

    No user prose, screenshot pixels, or global 'ever loaded' state participates.
    """
    result = []
    def text(content):
        if isinstance(content, str): return content
        if isinstance(content, list): return "\n".join(str(block.get("text", "")) for block in content if isinstance(block, dict) and block.get("type") == "text")
        return ""
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict): continue
        if message.get("role") == "tool":
            result.append({"role":"tool", "content":text(message.get("content"))})
        elif message.get("role") == "user" and isinstance(message.get("content"), list):
            for block in message["content"]:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    result.append({"role":"tool", "content":text(block.get("content"))})
    return result


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _b64_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(str(value or "") + "=" * (-len(str(value or "")) % 4))


def _spec_payload(spec: CapabilityToolSpec) -> dict[str, Any]:
    return {
        "capability_id": str(spec.capability_id or ""),
        "display_name": str(spec.display_name or ""),
        "description": str(spec.description or ""),
        "input_schema": dict(spec.input_schema or {}),
        "output_schema": dict(spec.output_schema or {}),
        "risk": str(spec.risk or ""),
        "confirm": str(spec.confirm or ""),
        "effects": list(spec.effects or ()),
        "visible_in": list(spec.visible_in or ()),
        "spec_version": str(spec.spec_version or ""),
        "schema_version": int(spec.schema_version or 0),
        "schema_hash": str(spec.schema_hash or ""),
        "execution_class": str(spec.execution_class or ""),
        "idempotency": str(spec.idempotency or ""),
        "max_result_bytes": spec.max_result_bytes,
    }


@dataclass(frozen=True)
class _CatalogEntry:
    capability_id: str
    handler: Any
    spec: CapabilityToolSpec
    fingerprint: str
    snapshot: Mapping[str, Any]

    @property
    def short(self) -> dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "display_name": str(self.spec.display_name or self.capability_id),
            # The SDK has no short-description field. Use its purpose label;
            # search and load retain the full description, including qualifiers.
            "description": str(self.spec.display_name or self.capability_id),
        }

    def full(self) -> dict[str, Any]:
        payload = _spec_payload(self.spec)
        payload["capability_id"] = self.capability_id
        guide = getattr(self.handler, "usage_guide", None)
        if callable(guide):
            payload["usage_guide"] = guide()
        return payload


class CapabilityDiscoveryCatalog:
    """A deterministic catalog for one frozen scope and handler revision."""

    def __init__(
        self,
        handlers: Mapping[str, Any],
        *,
        profile_user_id: str,
        session_id: str,
        client_mode: str = "",
        domain_profile_id: str = "",
        cursor_secret: bytes | None = None,
        character_pack_id: str = "",
        authorization_profile_user_id: str = "",
        refresh=None,
        refresh_targets=None,
        resolve_handler=None,
        skill_registry: Any = None,
        discovery_tool_ids: frozenset[str] | None = None,
        discovery_handlers: Mapping[str, Any] | None = None,
        load_max_bytes: int | None = None,
        prompt_skill_sample: PromptSkillSample | None = None,
    ) -> None:
        if load_max_bytes is not None and (
            isinstance(load_max_bytes, bool) or not isinstance(load_max_bytes, int) or load_max_bytes <= 0
        ):
            raise ValueError("load_max_bytes_must_be_positive")
        self.profile_user_id = str(profile_user_id or "").strip()
        self.session_id = str(session_id or "").strip()
        self.client_mode = str(client_mode or "").strip()
        self.domain_profile_id = str(domain_profile_id or "").strip()
        self.character_pack_id = str(character_pack_id or "").strip()
        self.authorization_profile_user_id = str(authorization_profile_user_id or "").strip()
        self._cursor_secret = bytes(cursor_secret or b"akane-capability-discovery-v1")
        self._refresh = refresh
        self._refresh_targets = refresh_targets
        self._resolve_handler = resolve_handler
        self._skill_registry = skill_registry
        self._load_max_bytes = load_max_bytes
        self.discovery_tool_ids = (
            frozenset(canonical_tool_name(str(name or "").strip()) for name in discovery_tool_ids if str(name or "").strip())
            if discovery_tool_ids is not None
            else CAPABILITY_DISCOVERY_TOOL_IDS
        )
        self.scope = scope_key(profile_user_id=self.profile_user_id, session_id=self.session_id,
                               character_pack_id=character_pack_id, client_mode=self.client_mode,
                               domain_profile_id=self.domain_profile_id,
                               authorization_profile_user_id=authorization_profile_user_id)
        entries: list[_CatalogEntry] = []
        for raw_name, handler in sorted(dict(handlers or {}).items(), key=lambda item: str(item[0] or "")):
            capability_id = str(raw_name or "").strip()
            if not capability_id or capability_id in CAPABILITY_DISCOVERY_TOOL_IDS or handler is None:
                continue
            entry = self._build_entry(capability_id, handler)
            if entry is not None:
                entries.append(entry)
        self._entries = tuple(entries)
        self._by_id = {entry.capability_id: entry for entry in self._entries}
        self._discovery_by_id: dict[str, _CatalogEntry] = {}
        self._bind_discovery_handlers(discovery_handlers)
        self._scope_fingerprint = self.scope
        revision_parts: list[Any] = [(entry.capability_id, entry.fingerprint) for entry in self._entries]
        if prompt_skill_sample is not None:
            prompt_skill_sample.clear()
        if self._skill_registry is not None and callable(getattr(self._skill_registry, "snapshot", None)):
            try:
                snap = self._skill_registry.snapshot()
                skill_entries = getattr(snap, "entries", ()) or ()
                revision_parts.append(
                    (
                        "__skills__",
                        str(getattr(snap, "catalog_revision", "") or ""),
                        [(str(getattr(e, "name", "")), str(getattr(e, "revision", ""))) for e in skill_entries],
                    )
                )
                if prompt_skill_sample is not None:
                    prompt_skill_sample.capture(self._skill_registry, snap)
            except Exception:
                pass
        self.revision = hashlib.sha256(_canonical_json(revision_parts).encode("utf-8")).hexdigest()

    def _build_entry(self, capability_id: str, handler: Any) -> _CatalogEntry | None:
        tool_type = str(getattr(handler, "tool_type", "") or capability_id).strip()
        if tool_type != capability_id:
            return None
        getter = getattr(handler, "tool_spec", None)
        if not callable(getter):
            return None
        try:
            spec = getter()
        except Exception:
            return None
        if not isinstance(spec, CapabilityToolSpec) or str(spec.capability_id or "").strip() != capability_id:
            return None
        snapshot = contract_snapshot(handler, scope=self.scope)
        return _CatalogEntry(
            capability_id=capability_id,
            handler=handler,
            spec=spec,
            fingerprint=snapshot["fingerprint"],
            snapshot=snapshot,
        )

    def _bind_discovery_handlers(self, discovery_handlers: Mapping[str, Any] | None) -> None:
        bound: dict[str, _CatalogEntry] = {}
        for raw_name, handler in sorted(dict(discovery_handlers or {}).items(), key=lambda item: str(item[0] or "")):
            capability_id = canonical_tool_name(str(raw_name or "").strip())
            if not capability_id or capability_id not in self.discovery_tool_ids or handler is None:
                continue
            entry = self._build_entry(capability_id, handler)
            if entry is not None:
                bound[capability_id] = entry
        self._discovery_by_id = bound

    @property
    def capability_ids(self) -> tuple[str, ...]:
        return tuple(entry.capability_id for entry in self._entries)

    def current(self):
        return self._refresh() if self._refresh is not None else self

    def current_for(self, capability_ids):
        ids = tuple(canonical_tool_name(name) for name in capability_ids)
        return self._refresh_targets(ids) if self._refresh_targets is not None else self.current()

    def restricted(self, allowed):
        """Apply a host-owned execution ceiling to directory reads as well."""
        if allowed is None:
            return self
        allowed = frozenset(canonical_tool_name(name) for name in allowed)
        next_registry = self._skill_registry if "load_skill" in allowed else None
        next_discovery_handlers = {
            name: entry.handler
            for name, entry in self._discovery_by_id.items()
            if name in allowed
        }
        return CapabilityDiscoveryCatalog(
            {name: self.handler(name) for name in self.capability_ids if name in allowed},
            profile_user_id=self.profile_user_id, session_id=self.session_id,
            character_pack_id=self.character_pack_id, client_mode=self.client_mode,
            domain_profile_id=self.domain_profile_id,
            authorization_profile_user_id=self.authorization_profile_user_id,
            cursor_secret=self._cursor_secret,
            refresh=lambda: self.current().restricted(allowed),
            refresh_targets=lambda ids: self.current_for(ids).restricted(allowed),
            resolve_handler=lambda name: self.current_handler(name) if name in allowed else None,
            skill_registry=next_registry,
            discovery_tool_ids=frozenset(name for name in self.discovery_tool_ids if name in allowed),
            discovery_handlers=next_discovery_handlers,
            load_max_bytes=self._load_max_bytes)

    def snapshot(self, capability_id):
        entry = self._by_id.get(canonical_tool_name(capability_id))
        return dict(entry.snapshot) if entry is not None else None

    def current_snapshot(self, capability_id):
        return self.current_for((capability_id,)).snapshot(capability_id)

    def current_binding(self, capability_id):
        current = self.current_for((capability_id,))
        return current.snapshot(capability_id), current.handler(capability_id)

    def current_handler(self, capability_id):
        """Resolve authority without serializing or hashing a public catalog."""
        capability_id = canonical_tool_name(capability_id)
        return self._resolve_handler(capability_id) if self._resolve_handler is not None else self.current_for((capability_id,)).handler(capability_id)

    def handler(self, capability_id):
        entry = self._by_id.get(canonical_tool_name(capability_id))
        return entry.handler if entry is not None else None

    def entry(self, capability_id):
        return self._by_id.get(canonical_tool_name(capability_id))

    def discovery_entry(self, capability_id):
        return self._discovery_by_id.get(canonical_tool_name(capability_id))

    def short_entries(self):
        return [entry.short for entry in self._entries]

    def _discoverable_skills(
        self,
        *,
        execution_allowlist: Any = None,
        discovery_tool_ids: frozenset[str] | Iterable[str] | None = None,
    ) -> tuple[dict[str, Any], ...]:
        if self._skill_registry is None:
            return ()
        allowlist: frozenset[str] | None = None
        if execution_allowlist is not None:
            allowlist = frozenset(
                canonical_tool_name(str(name or "").strip())
                for name in execution_allowlist
                if str(name or "").strip()
            )
            if "load_skill" not in allowlist:
                return ()
        admitted_discovery = (
            frozenset(
                canonical_tool_name(str(name or "").strip())
                for name in discovery_tool_ids
                if str(name or "").strip()
            )
            if discovery_tool_ids is not None
            else self.discovery_tool_ids
        )
        available_tools = set(self.capability_ids) | set(admitted_discovery)
        if allowlist is not None:
            available_tools &= allowlist
        discoverable_fn = getattr(self._skill_registry, "list_discoverable_skills", None)
        if callable(discoverable_fn):
            try:
                return tuple(discoverable_fn(available_tool_names=available_tools))
            except Exception:
                return ()
        snap_fn = getattr(self._skill_registry, "snapshot", None)
        if not callable(snap_fn):
            return ()
        try:
            snap = snap_fn()
        except Exception:
            return ()
        items: list[dict[str, Any]] = []
        for entry in getattr(snap, "entries", ()) or ():
            req_tools = {
                canonical_tool_name(tool_text[5:].strip() if tool_text.startswith("tool:") else tool_text)
                for raw_tool in (getattr(entry, "required_tools", ()) or ())
                for tool_text in (str(raw_tool or "").strip(),)
                if tool_text
            }
            if not req_tools.issubset(available_tools):
                continue
            name = str(getattr(entry, "name", "") or "").strip()
            if not name:
                continue
            items.append(
                {
                    "capability_id": f"skill:{name}",
                    "name": name,
                    "display_name": name,
                    "description": str(getattr(entry, "description", "") or name),
                    "source": str(getattr(entry, "source", "") or ""),
                    "revision": str(getattr(entry, "revision", "") or ""),
                    "required_tools": list(getattr(entry, "required_tools", ()) or ()),
                    "mode": "on_demand",
                }
            )
        return tuple(items)

    def list(
        self,
        *,
        cursor: str = "",
        limit: Any = None,
        kind: str = "all",
        execution_allowlist: Any = None,
        discovery_tool_ids: frozenset[str] | Iterable[str] | None = None,
    ) -> dict[str, Any]:
        return self.search(
            query="",
            cursor=cursor,
            limit=limit,
            kind=kind,
            execution_allowlist=execution_allowlist,
            discovery_tool_ids=discovery_tool_ids,
        )

    def search(
        self,
        *,
        query: str = "",
        cursor: str = "",
        limit: Any = None,
        kind: str = "all",
        execution_allowlist: Any = None,
        discovery_tool_ids: frozenset[str] | Iterable[str] | None = None,
    ) -> dict[str, Any]:
        normalized_query = " ".join(str(query or "").split()).casefold()[:160]
        normalized_kind = str(kind or "all").strip().lower() or "all"
        if normalized_kind not in {"all", "tool", "skill"}:
            return self._rejected("capability_kind_invalid")
        page_limit = _normalize_limit(limit)
        offset = 0
        if str(cursor or "").strip():
            decoded = self._decode_cursor(str(cursor).strip())
            if decoded is None:
                return self._rejected("cursor_invalid")
            if (
                decoded.get("scope") != self._scope_fingerprint
                or decoded.get("query") != normalized_query
                or decoded.get("kind", "all") != normalized_kind
            ):
                return self._rejected("cursor_invalid")
            if decoded.get("revision") != self.revision:
                return self._rejected("cursor_stale")
            try:
                offset = int(decoded.get("offset", 0))
            except (TypeError, ValueError):
                return self._rejected("cursor_invalid")
            if offset < 0:
                return self._rejected("cursor_invalid")

        tool_items: list[tuple[dict[str, str], str]] = []
        if normalized_kind in {"all", "tool"}:
            allowlist_set = (
                frozenset(
                    canonical_tool_name(str(name or "").strip())
                    for name in execution_allowlist
                    if str(name or "").strip()
                )
                if execution_allowlist is not None
                else None
            )
            for entry in self._entries:
                if allowlist_set is not None and entry.capability_id not in allowlist_set:
                    continue
                haystack = " ".join(
                    (
                        entry.capability_id,
                        str(entry.spec.display_name or ""),
                        str(entry.spec.description or ""),
                    )
                ).casefold()
                tool_items.append(({**entry.short, "kind": "tool"}, haystack))

        skill_items: list[tuple[dict[str, str], str]] = []
        if normalized_kind in {"all", "skill"}:
            for skill in self._discoverable_skills(
                execution_allowlist=execution_allowlist,
                discovery_tool_ids=discovery_tool_ids,
            ):
                cap_id = str(skill.get("capability_id") or "").strip()
                if not cap_id:
                    continue
                display_name = str(skill.get("display_name") or skill.get("name") or cap_id)
                description = str(skill.get("description") or display_name)
                short_skill = {
                    "capability_id": cap_id,
                    "display_name": display_name,
                    "description": description,
                    "kind": "skill",
                }
                haystack = " ".join((cap_id, str(skill.get("name") or ""), display_name, description)).casefold()
                skill_items.append((short_skill, haystack))

        scoped_items = tool_items + skill_items
        matches = [
            item
            for item, haystack in scoped_items
            if not normalized_query or normalized_query in haystack
        ]
        page = matches[offset : offset + page_limit]
        next_offset = offset + len(page)
        next_cursor = ""
        if next_offset < len(matches):
            next_cursor = self._encode_cursor(
                {
                    "scope": self._scope_fingerprint,
                    "revision": self.revision,
                    "query": normalized_query,
                    "kind": normalized_kind,
                    "offset": next_offset,
                }
            )
        return {
            "status": "ok",
            "items": page,
            "next_cursor": next_cursor,
            "catalog_size": len(scoped_items),
            "match_count": len(matches),
            "reason": "" if matches else ("catalog_empty" if not scoped_items else "no_matches"),
            "recovery_hint": "" if matches else (
                "当前作用域没有可见能力；目录为空不说明其他会话的能力状态。" if not scoped_items else
                "这只是文本子串查询没有匹配，不代表能力不可用。可缩短关键词、用 capability_list 浏览，或直接加载已知精确 ID。"
            ),
        }

    def load(
        self,
        capability_ids: Any,
        *,
        skill_registry: Any = None,
        execution_allowlist: Any = None,
        native_tool_ids: frozenset[str] | None = None,
        discovery_tool_ids: frozenset[str] | None = None,
        load_max_bytes: int | None = None,
    ) -> dict[str, Any]:
        effective_max_bytes = self._load_max_bytes if load_max_bytes is None else load_max_bytes
        return plan_capability_load(
            capability_ids,
            catalog=self,
            skill_registry=skill_registry if skill_registry is not None else self._skill_registry,
            execution_allowlist=execution_allowlist,
            native_tool_ids=native_tool_ids,
            discovery_tool_ids=discovery_tool_ids,
            load_max_bytes=effective_max_bytes,
        )

    def load_budget(self) -> tuple[int | None, str]:
        """The same aggregate byte ceiling used by a single model-initiated load."""
        from .planner import resolve_capability_load_max_bytes

        return resolve_capability_load_max_bytes(self._load_max_bytes)

    def _matches(self, entry: _CatalogEntry, query: str) -> bool:
        if not query:
            return True
        haystack = " ".join(
            (
                entry.capability_id,
                str(entry.spec.display_name or ""),
                str(entry.spec.description or ""),
            )
        ).casefold()
        return query in haystack

    def _encode_cursor(self, payload: Mapping[str, Any]) -> str:
        body = _b64_encode(_canonical_json(dict(payload)).encode("utf-8"))
        signature = hmac.new(
            self._cursor_secret,
            body.encode("ascii"),
            hashlib.sha256,
        ).digest()[:_CURSOR_TAG_BYTES]
        return f"{body}.{_b64_encode(signature)}"

    def _decode_cursor(self, token: str) -> dict[str, Any] | None:
        try:
            body, signature = str(token).split(".", 1)
            expected = hmac.new(
                self._cursor_secret,
                body.encode("ascii"),
                hashlib.sha256,
            ).digest()[:_CURSOR_TAG_BYTES]
            if not hmac.compare_digest(expected, _b64_decode(signature)):
                return None
            value = json.loads(_b64_decode(body).decode("utf-8"))
            return dict(value) if isinstance(value, dict) else None
        except (ValueError, TypeError, json.JSONDecodeError, UnicodeError):
            return None

    @staticmethod
    def _rejected(
        reason: str,
        *,
        include_load_fields: bool = False,
        missing: list[str] | None = None,
    ) -> dict[str, Any]:
        payload = {
            "status": "rejected",
            "items": [],
            "next_cursor": "",
            "reason": str(reason or "capability_discovery_rejected"),
            "recovery_hint": (
                "分页游标已失效或不属于当前查询；保留所需查询并省略 cursor，从当前目录第一页重新读取。"
                if reason in {"cursor_invalid", "cursor_stale"} else
                "按工具 schema 修正参数后重试；每批最多加载 32 个精确 ID。"
            ),
        }
        if include_load_fields:
            payload.pop("items")
            payload.pop("next_cursor")
            payload.update({"documents": [], "accepted_ids": []})
            if missing:
                payload["missing_capability_ids"] = list(missing)
        return payload


def build_capability_discovery_handlers(
    handlers: Mapping[str, Any],
    *,
    profile_user_id: str,
    session_id: str,
    client_mode: str = "",
    domain_profile_id: str = "",
    cursor_secret: bytes | None = None,
    character_pack_id: str = "",
    authorization_profile_user_id: str = "",
    refresh=None,
    refresh_targets=None,
    resolve_handler=None,
    search_enabled: bool = True,
    skill_registry: Any = None,
    load_max_bytes: int | None = None,
    prompt_skill_sample: PromptSkillSample | None = None,
) -> tuple[dict[str, Any], CapabilityDiscoveryCatalog]:
    discovery_tool_ids = frozenset(
        {
            *(({CAPABILITY_SEARCH_TOOL_ID} if search_enabled else ())),
            CAPABILITY_LOAD_TOOL_ID,
            "capability_list",
            "capability_invoke",
            MANAGE_TOOL_EXPOSURE_TOOL_ID,
        }
    )
    catalog = CapabilityDiscoveryCatalog(
        handlers,
        profile_user_id=profile_user_id,
        session_id=session_id,
        client_mode=client_mode,
        domain_profile_id=domain_profile_id,
        cursor_secret=cursor_secret,
        character_pack_id=character_pack_id,
        authorization_profile_user_id=authorization_profile_user_id,
        refresh=refresh,
        refresh_targets=refresh_targets,
        resolve_handler=resolve_handler,
        skill_registry=skill_registry,
        discovery_tool_ids=discovery_tool_ids,
        load_max_bytes=load_max_bytes,
        prompt_skill_sample=prompt_skill_sample,
    )
    discovery_handlers = {
        **({CAPABILITY_SEARCH_TOOL_ID: CapabilityDiscoveryToolHandler(catalog, operation="search")} if search_enabled else {}),
        CAPABILITY_LOAD_TOOL_ID: CapabilityDiscoveryToolHandler(catalog, operation="load"),
        "capability_list": CapabilityDiscoveryToolHandler(catalog, operation="list"),
        "capability_invoke": CapabilityInvokeToolHandler(),
        MANAGE_TOOL_EXPOSURE_TOOL_ID: ManageToolExposureHandler(catalog),
    }
    catalog._bind_discovery_handlers(discovery_handlers)
    return discovery_handlers, catalog


class CapabilityDiscoveryToolHandler(BaseToolHandler):
    policy_accepted_native_tool = True

    def __init__(self, catalog: CapabilityDiscoveryCatalog, *, operation: str) -> None:
        self._catalog = catalog
        self._operation = str(operation or "").strip().lower()
        self.tool_type = {"search": CAPABILITY_SEARCH_TOOL_ID, "load": CAPABILITY_LOAD_TOOL_ID, "list": "capability_list"}[self._operation]

    def tool_spec(self):
        return {"search": CAPABILITY_SEARCH_TOOL_SPEC, "load": CAPABILITY_LOAD_TOOL_SPEC, "list": CAPABILITY_LIST_TOOL_SPEC}[self._operation]

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "").strip() != self.tool_type:
            return None
        if self._operation in {"search", "list"}:
            raw_limit = value.get("limit", _DEFAULT_SEARCH_LIMIT)
            if isinstance(raw_limit, bool):
                return None
            try:
                limit = max(1, min(_MAX_SEARCH_LIMIT, int(raw_limit)))
            except (TypeError, ValueError):
                return None
            raw_kind = value.get("kind")
            if raw_kind is None:
                kind = "all"
            elif isinstance(raw_kind, str) and raw_kind.strip().lower() in {"all", "tool", "skill"}:
                kind = raw_kind.strip().lower()
            else:
                return None
            return {
                "type": self.tool_type,
                "query": " ".join(str(value.get("query") or "").split())[:160],
                "cursor": str(value.get("cursor") or "").strip()[:2048],
                "limit": limit,
                "kind": kind,
            }
        raw_ids = value.get("capability_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            return None
        if any(not isinstance(item, str) for item in raw_ids):
            return None
        ids = [str(item or "").strip() for item in raw_ids]
        if len(ids) > _MAX_LOAD_IDS or any(not item for item in ids):
            return None
        return {"type": self.tool_type, "capability_ids": ids}

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        catalog = self._catalog.current()
        documents: list[dict[str, Any]] = []
        selection = getattr(context, "capability_selection", None)
        execution_allowlist = getattr(selection, "execution_allowlist", None) if selection is not None else None
        selection_tools = getattr(selection, "tool_names", None) if selection is not None else None
        discovery_tools = (
            frozenset(
                canonical_tool_name(name)
                for name in selection_tools
                if canonical_tool_name(name) in CAPABILITY_DISCOVERY_TOOL_IDS
            )
            if selection_tools is not None
            else None
        )
        if self._operation in {"search", "list"}:
            payload = catalog.search(
                query=call.get("query") if self._operation == "search" else "",
                cursor=call.get("cursor"),
                limit=call.get("limit"),
                kind=call.get("kind", "all"),
                execution_allowlist=execution_allowlist,
                discovery_tool_ids=discovery_tools,
            )
        else:
            schema_tools = getattr(selection, "schema_tool_names", None) if selection is not None else None
            native_tools = (
                frozenset(canonical_tool_name(name) for name in schema_tools if str(name or "").strip())
                if schema_tools is not None
                else frozenset()
            )
            payload = catalog.load(
                call.get("capability_ids"),
                execution_allowlist=execution_allowlist,
                native_tool_ids=native_tools,
                discovery_tool_ids=discovery_tools,
            )
            documents = payload.pop("documents", [])
            payload.pop("accepted_members", None)
            payload.pop("bundle_bytes", None)
            if documents:
                payload["invocation"] = (
                    "Use capability_invoke with exact tool IDs and load_skill(resource=...) for skill sub-resources; "
                    "loading does not change execution permissions or presentation modes."
                )
        ok = payload.get("status") == "ok"
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if not ok:
            reason = str(payload.get("reason") or "capability_discovery_rejected")
            return ToolExecutionResult(
                tool_type=self.tool_type,
                stream_events=[
                    {
                        "type": "capability_discovery",
                        "operation": self._operation,
                        "status": "failed",
                        "reason": reason,
                    }
                ],
                followup_context=serialized,
            )
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=[
                {
                    "type": "capability_discovery",
                    "operation": self._operation,
                    "status": "succeeded",
                    "count": len(payload.get("items") or payload.get("accepted_ids") or []),
                }
            ],
            followup_context=f"【能力发现结果】\n{serialized}",
            tool_instruction_documents=documents if self._operation == "load" else [],
            tool_instruction_client_mode=context.client_mode,
        )


def _selection_timing(name, desired, published):
    """Say when a stored preference reaches the model's current projection.

    Both directions wait for rebuilding. An unknown published mode is
    reported as unchanged rather than guessed, so a sparse projection never
    invents a timing.
    """
    from .preferences import MODES

    entry = {"capability_id": name, "override_mode": desired, "published_mode": published}
    if desired is None or published not in MODES or desired == published:
        return {**entry, "effective": "unchanged"}
    return {**entry, "effective": "next_rebuild",
            "note": "目标配置已保存；下次压缩或工具集合变化重建时生效，当前发布不变。展示不影响正常调用权限。"}


class ManageToolExposureHandler(BaseToolHandler):
    """Presentation-only management; its scope comes exclusively from the host."""

    policy_accepted_native_tool = True
    tool_type = MANAGE_TOOL_EXPOSURE_TOOL_ID

    def __init__(self, catalog, *, base_dir=None, storage_profile_user_id="", memory_coordinates=None,
                 published_modes=None, publication=None):
        self._catalog = catalog
        self._base_dir = base_dir
        self._storage_profile_user_id = storage_profile_user_id
        self._memory_coordinates = dict(memory_coordinates) if memory_coordinates is not None else None
        self._published_modes = dict(published_modes or {})
        self._publication = dict(publication or {"boundary": "host_projection"})

    def tool_spec(self):
        return MANAGE_TOOL_EXPOSURE_TOOL_SPEC

    def normalize_call(self, value):
        from .preferences import MODES
        if not isinstance(value, dict) or value.get("type") != self.tool_type:
            return None
        if set(value) - {"type", "action", "capability_ids", "mode"}:
            return None
        action = value.get("action")
        if not isinstance(action, str) or action not in {"get", "set", "reset"}:
            return None
        ids = value.get("capability_ids")
        if ids is not None and (not isinstance(ids, list) or not 1 <= len(ids) <= _MAX_LOAD_IDS or any(
            not isinstance(name, str) or not name.strip() or len(name) > 128 for name in ids
        )):
            return None
        if action == "set" and (not ids or not isinstance(value.get("mode"), str) or value["mode"] not in MODES):
            return None
        if action != "set" and "mode" in value:
            return None
        return {"type": self.tool_type, "action": action,
                **({"capability_ids": list(dict.fromkeys(ids))} if ids is not None else {}),
                **({"mode": value["mode"]} if action == "set" else {})}

    def execute(self, *, call, context):
        from .session_preferences import read_session_preferences, update_session_preferences
        from .skill_preferences import (
            initial_skill_exposure_mode,
            is_skill_exposure_id,
            normalize_capability_preference_id,
            read_skill_session_preferences,
            update_skill_session_preferences,
        )
        from .initial import initial_exposure_mode
        from .preferences import MODES, VISIBILITY_RANK
        documents = []
        args = {"base_dir": self._base_dir, "profile_user_id": self._storage_profile_user_id,
                "memory_coordinates": self._memory_coordinates}
        try:
            if self._base_dir is None or not self._storage_profile_user_id or self._memory_coordinates is None:
                raise ValueError("tool_exposure_session_unbound")
            overrides = read_session_preferences(**args)
            action = call["action"]
            raw_ids = call.get("capability_ids")
            ids = (
                list(dict.fromkeys(normalize_capability_preference_id(name) for name in raw_ids))
                if raw_ids is not None
                else None
            )
            selection = getattr(context, "capability_selection", None)
            allowlist = getattr(selection, "execution_allowlist", None) if selection is not None else None
            allowlist_set = (
                frozenset(
                    canonical_tool_name(str(name or "").strip())
                    for name in allowlist
                    if str(name or "").strip()
                )
                if allowlist is not None
                else None
            )
            selection_tools = getattr(selection, "tool_names", None) if selection is not None else None
            discovery_tools = (
                frozenset(
                    canonical_tool_name(name)
                    for name in selection_tools
                    if canonical_tool_name(name) in CAPABILITY_DISCOVERY_TOOL_IDS
                )
                if selection_tools is not None
                else None
            )
            current = self._catalog.current()
            available_tools = {
                name for name in current.capability_ids
                if allowlist_set is None or name in allowlist_set
            }
            available_skills = {
                str(item["capability_id"]): item
                for item in current._discoverable_skills(
                    execution_allowlist=allowlist,
                    discovery_tool_ids=discovery_tools,
                )
                if isinstance(item, Mapping) and str(item.get("capability_id") or "").strip()
            }
            available = available_tools | set(available_skills)
            # Retired targets remain readable/resettable so stale overrides do
            # not become unremovable. New choices require current authority.
            missing = [name for name in ids or () if name not in available and
                       (action == "set" or name not in overrides)]
            if ids and self.tool_type in ids:
                payload = {"ok": False, "status": "rejected", "reason": "tool_exposure_management_fixed"}
            elif missing:
                payload = {"ok": False, "status": "rejected", "reason": "capability_not_available",
                           "missing_capability_ids": missing,
                           "recovery_hint": "Use capability_list for current ids; existing retired overrides can still be read or reset."}
            else:
                relevant = list(ids) if ids is not None else sorted(overrides)
                skill_only_ids = ids is not None and all(is_skill_exposure_id(name) for name in ids)
                if action == "get":
                    if skill_only_ids:
                        skill_overrides = read_skill_session_preferences(**args)
                        selected_overrides = {name: skill_overrides.get(name) for name in relevant}
                    else:
                        selected_overrides = {name: overrides.get(name) for name in relevant}
                    payload = {"ok": True, "status": "ok", "changed": False,
                               "overrides": selected_overrides}
                elif skill_only_ids:
                    payload = update_skill_session_preferences(
                        **args, action=action, skill_ids=ids, mode=call.get("mode"),
                    )
                else:
                    payload = update_session_preferences(
                        **args, action=action, capability_ids=ids, mode=call.get("mode"),
                    )
                if payload.get("ok"):
                    selected = payload.pop("overrides")
                    selection_skill_modes = (
                        dict(getattr(selection, "skill_exposure_modes", None) or {})
                        if selection is not None
                        else {}
                    )

                    def _published_mode(name: str) -> str | None:
                        explicit = self._published_modes.get(name)
                        if explicit in MODES:
                            return explicit
                        if is_skill_exposure_id(name) and name in available_skills:
                            if selection_skill_modes.get(name) in MODES:
                                return selection_skill_modes[name]
                            return initial_skill_exposure_mode(name)
                        return explicit

                    payload["selections"] = [
                        _selection_timing(name, selected.get(name), _published_mode(name))
                        for name in relevant
                    ]
                    payload["publication"] = dict(self._publication)
                    if action != "get":
                        def _default_mode(name: str) -> str:
                            return (
                                initial_skill_exposure_mode(name)
                                if is_skill_exposure_id(name)
                                else initial_exposure_mode(name)
                            )

                        upgrades = [name for name in relevant if name in available and
                            VISIBILITY_RANK.get(selected.get(name) or _default_mode(name), -1) >
                            VISIBILITY_RANK.get(_published_mode(name), -1)]
                        if upgrades:
                            schema_tools = getattr(selection, "schema_tool_names", None) if selection is not None else None
                            native_tools = (
                                frozenset(canonical_tool_name(name) for name in schema_tools if str(name or "").strip())
                                if schema_tools is not None
                                else frozenset()
                            )
                            loaded = current.load(
                                upgrades,
                                execution_allowlist=allowlist,
                                native_tool_ids=native_tools,
                                discovery_tool_ids=discovery_tools,
                            )
                            if loaded.get("status") == "ok":
                                documents = loaded.get("documents", [])
                                payload["accepted_ids"] = list(loaded.get("accepted_ids") or [])
                                payload["load_status"] = "ok"
                            else:
                                documents = []
                                payload["accepted_ids"] = []
                                payload["load_status"] = str(loaded.get("status") or "rejected")
                                payload["load_reason"] = str(loaded.get("reason") or "capability_load_rejected")
                                if loaded.get("missing_capability_ids"):
                                    payload["missing_capability_ids"] = list(loaded["missing_capability_ids"])
                                recovery_hint = str(loaded.get("recovery_hint") or "").strip()
                                if recovery_hint:
                                    payload["load_recovery_hint"] = recovery_hint
        except ValueError as exc:
            payload = {"ok": False, "status": "rejected", "reason": str(exc)}
        except OSError:
            payload = {"ok": False, "status": "failed", "reason": "tool_exposure_session_read_failed"}
        ok = bool(payload.get("ok"))
        return ToolExecutionResult(tool_type=self.tool_type,
            tool_instruction_documents=documents, tool_instruction_client_mode=context.client_mode,
            followup_context=json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            stream_events=[{"type": "tool_exposure_management", "status": payload["status"],
                            "changed": payload.get("changed", False), "reason": payload.get("reason", "")}],
            capability_result=CapabilityResult(is_error=not ok, status=payload["status"],
                                               reason=payload.get("reason", ""), content=payload))


class CapabilityInvokeToolHandler(BaseToolHandler):
    """Schema only; the host rewrites calls to real targets before execution."""

    policy_accepted_native_tool = True
    tool_type = "capability_invoke"

    def tool_spec(self):
        return CAPABILITY_INVOKE_TOOL_SPEC

    def normalize_call(self, value):
        return dict(value) if isinstance(value, dict) and value.get("type") == self.tool_type else None

    def execute(self, *, call, context):
        from .contracts import contract_failure
        return contract_failure(str(call.get("capability_id") or self.tool_type), "capability_target_invalid")


def _normalize_limit(value: Any) -> int:
    if value is None or value == "":
        return _DEFAULT_SEARCH_LIMIT
    if isinstance(value, bool):
        return _DEFAULT_SEARCH_LIMIT
    try:
        return max(1, min(_MAX_SEARCH_LIMIT, int(value)))
    except (TypeError, ValueError):
        return _DEFAULT_SEARCH_LIMIT


__all__ = [
    "CAPABILITY_DISCOVERY_TOOL_IDS",
    "CAPABILITY_LOAD_TOOL_ID",
    "CAPABILITY_SEARCH_TOOL_ID",
    "MANAGE_TOOL_EXPOSURE_TOOL_ID",
    "ManageToolExposureHandler",
    "CapabilityDiscoveryCatalog",
    "CapabilityDiscoveryToolHandler",
    "build_capability_discovery_handlers",
]
