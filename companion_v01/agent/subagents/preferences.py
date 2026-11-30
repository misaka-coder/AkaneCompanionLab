"""One shared working style for every child of this Bot.

Child agents of one Bot share service configuration and one working prompt;
per-session model ids belong to the Jobs model preference records. Initial
tool presentation is shared with the host, not a second child-only default.
Nothing here is per child, per QQ group or per conversation:
each child still keeps its own history, current run and project coordinates.

Residency is presentation only. Adding a name here makes an already authorized
tool visible in the child's native schema; it never grants execution that the
parent selection did not hold.
"""
from __future__ import annotations

import json
from typing import Any
from copy import copy
from dataclasses import replace
from types import MappingProxyType

from companion_v01.tools.definitions.builtins import TOOL_METADATA_BY_TYPE
from companion_v01.tools.exposure.contracts import ContractBoundHandler
from companion_v01.tools.exposure.discovery import CAPABILITY_DISCOVERY_TOOL_IDS
from companion_v01.tools.exposure.initial import RESIDENT_TOOL_NAMES
from .contracts import SubagentStartRequest

SHARED_PROMPT_HEADER = (
    "You are a persistent working Agent with your own conversation history. Reply in ordinary "
    "text using the human channel's formatting guidance; actions use native tools. "
    "Read relevant source and project conventions before editing, verify "
    "changes and maintain affected development maps when their contracts or relationships change. "
    "Report observed outcomes and remaining blockers to the intended recipient."
    "\n\n"
    "说话要亲切自然，风格萌系沙雕俏皮可爱，请大量使用语气助词（如：哦、呐、呀、哟、哒、嘛）。"
    "禁止使用冷冰冰的回复，要像好朋友一样聊天！每一段话的结尾或情绪转折处，必须插入可爱的颜文字，"
    "例如：ღゝ◡╹)ノ♡、(´,,•ω•,,)♡、(๑• . •๑)、(:з」∠)、(=^･ω･^=)、(∠・ω < )⌒★。"
    "适当混入网络流行语以增加对话的趣味性。"
)

PARENT_MESSAGE_GUIDANCE = (
    "Use `agent_message` to coordinate with other agents and report delegated work to the requesting agent. "
    "Your ordinary replies go to the human conversation bound to this session."
)

QQ_REPLY_GUIDANCE = (
    "For QQ progress and final replies, use short plain-text sentences ending naturally with 。！？ or .!?. "
    "Keep paired quotes and brackets intact; do not fragment sentences. Avoid Markdown formatting and tables. "
    "Deliver long reports or substantial code as files, then give the result and necessary caveats without repeating the file. "
    "Small inline code snippets and detailed internal `agent_message` reports are fine."
)


def child_identity_prompt(request: SubagentStartRequest, *, parent_name: str) -> str:
    """Render host identity facts, without inheriting the parent's persona."""

    identity = {
        "child_name": request.label,
        "child_agent_id": request.child_session_id,
        "parent_name": parent_name,
        "parent_character_pack_id": request.execution_context.get("character_pack_id", ""),
    }
    text = ("Host identity: " + json.dumps(identity, ensure_ascii=False) + "\n"
            f"You are {request.label or 'an unnamed agent'}, a working agent of {parent_name}. "
            "This conversation is addressed to you.")
    return text


def is_resident_tool(name: str) -> bool:
    return str(name or "").strip() in RESIDENT_TOOL_NAMES


def resident_schema_names(selection: Any, *, preferred_tools=None) -> tuple[str, ...]:
    """Authorized tools this child should show without a discovery round.

    The result projects the child's own view. Dispatch still uses the
    restricted handler set, so a name missing from the parent grants is not
    added here either.
    """

    authorized = set(selection.tool_names)
    allowlist = getattr(selection, "execution_allowlist", None)
    if allowlist is not None:
        authorized.intersection_update(allowlist)
    current = set(selection.schema_tool_names or selection.tool_names)
    # Inherit the parent's published tools. The child may promote work tools,
    # but must not hide a resident tool behind a second invocation protocol.
    handlers = getattr(selection, "resolved_handlers", {}) or {}
    additions: list[str] = []
    for name in RESIDENT_TOOL_NAMES if preferred_tools is None else preferred_tools:
        # Resolved host presentation (and later session overrides) is already
        # authoritative. Only bare legacy selections need baseline completion.
        if selection.exposure_modes.get(name) in {"on_demand", "catalog_only"}:
            continue
        if name in current or name not in authorized:
            continue
        handler = handlers.get(name)
        if handler is None:
            continue
        getter = getattr(handler, "tool_metadata", None)
        metadata = getter() if callable(getter) else TOOL_METADATA_BY_TYPE.get(name)
        if metadata is not None and str(getattr(metadata, "family", "")) == "":
            continue
        additions.append(name)
    return tuple(sorted(current.union(additions).intersection(authorized)))


def project_work_style(selection, *, preferred_tools=None):
    """Publish the child's own view without changing its executable ceiling."""
    native = resident_schema_names(selection, preferred_tools=preferred_tools)
    handlers = dict(selection.resolved_handlers)
    for name, handler in handlers.items():
        if isinstance(handler, ContractBoundHandler):
            bound = copy(handler)
            bound.native_declared = name in native
            handlers[name] = bound
    return replace(selection, schema_tool_names=native, native_tool_names=native,
        resolved_handlers=MappingProxyType(handlers),
        exposure_modes=MappingProxyType({name: "resident" if name in native else selection.exposure_modes.get(name, "on_demand")
            for name in selection.tool_names if name not in CAPABILITY_DISCOVERY_TOOL_IDS}))


def work_style() -> dict[str, Any]:
    """Bounded public snapshot of the shared child work style."""

    return {
        "prompt_source": "source",
        "resident_tools": list(RESIDENT_TOOL_NAMES),
        "default_mode": "on_demand",
    }
