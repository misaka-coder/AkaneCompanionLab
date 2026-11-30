"""Normalize wire calls while retaining invocation IDs and frozen selections."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping

from ...channels.protocol import ClientProtocolContext
from ..definitions.browser import OPEN_BROWSER_TOOL_SPEC
from .invocation import NATIVE_ANTHROPIC, NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD, TOOL_CAPABILITY_SELECTION_FIELD, TOOL_EXECUTION_RECEIPT_FIELD, TOOL_MODEL_ARGUMENTS_FIELD, TOOL_MODEL_NAME_FIELD, TOOL_SOURCE_FIELD, ToolInvocation, invocation_to_call, invocation_from_call


def parse_tool_call(value: Any, *, capability_selection: Any = None) -> ToolInvocation | None:
    """Read internal typed calls or provider-extracted native wire calls.

    The source/ID check is wire integrity, not authentication of arbitrary JSON.
    The extraction boundary mints an id when a provider omits ``tool_call.id``,
    so a carrier reaching here without one was not built by that boundary.
    Model body dictionaries are stripped of private carriers in model_runtime;
    only its actual provider tool branch may populate the engine's carriers.
    """
    if isinstance(value, ToolInvocation):
        return replace(value, capability_selection=capability_selection) if capability_selection is not None else value
    if not isinstance(value, dict):
        return None
    source = _normalize_invocation_source(value.get(TOOL_SOURCE_FIELD))
    invocation_id = str(value.get(TOOL_INVOCATION_ID_FIELD) or "").strip()
    if not source or not invocation_id:
        return None
    return invocation_from_call(value, source=source, invocation_id=invocation_id,
                                capability_selection=capability_selection)


def normalize_tool_call(
    engine: Any,
    value: Any,
    *,
    client_context: ClientProtocolContext | None = None,
    profile_user_id: str = "",
    session_id: str = "",
    domain_profile_id: str = "",
    capability_selection: Any = None,
) -> dict[str, Any] | None:
    """Project an admitted invocation to the internal handler mapping."""
    invocation = normalize_tool_invocation(
        engine,
        value,
        client_context=client_context,
        profile_user_id=profile_user_id,
        session_id=session_id,
        domain_profile_id=domain_profile_id,
        capability_selection=capability_selection,
    )
    if invocation is None:
        return None
    normalized = invocation_to_call(invocation, include_metadata=True)
    # Provider-safe aliases (for example a dotted plugin capability projected
    # to an underscore-only OpenAI function name) are wire context, not tool
    # arguments. Preserve the alias across handler normalization so the native
    # follow-up can reproduce the assistant tool_call exactly.
    model_name = str(value.get(TOOL_MODEL_NAME_FIELD) or "").strip() if isinstance(value, dict) else invocation.model_name
    if model_name:
        normalized[TOOL_MODEL_NAME_FIELD] = model_name
    model_arguments = value.get(TOOL_MODEL_ARGUMENTS_FIELD) if isinstance(value, dict) else invocation.model_arguments
    if isinstance(model_arguments, Mapping):
        normalized[TOOL_MODEL_ARGUMENTS_FIELD] = dict(model_arguments)
    return normalized


def normalize_tool_invocation(
    engine: Any,
    value: Any,
    *,
    client_context: ClientProtocolContext | None = None,
    profile_user_id: str = "",
    session_id: str = "",
    domain_profile_id: str = "",
    capability_selection: Any = None,
) -> ToolInvocation | None:
    invocation = parse_tool_call(value, capability_selection=capability_selection)
    if invocation is None:
        return None

    value = invocation_to_call(invocation, include_metadata=True)
    tool_type = str(value.get("type") or "").strip()
    if not tool_type:
        return None
    source = invocation.source
    invocation_id = invocation.id
    frozen_selection = invocation.capability_selection
    # Host scheduling is a wire sidecar, never a business argument. Preserve it
    # through handlers that intentionally return only their normalized fields.
    from ..scheduling.parameters import extract_scheduling
    selected = _resolved_handler_for_round(engine, tool_type, frozen_selection)
    if selected is None and frozen_selection is None:
        selected = engine._resolve_tool_handlers(client_context=client_context, profile_user_id=profile_user_id,
            session_id=session_id, domain_profile_id=domain_profile_id).get(tool_type)
    getter = getattr(selected, "tool_spec", None)
    try:
        spec = getter() if callable(getter) else None
    except Exception:
        spec = None
    from ..exposure.contracts import ContractBoundHandler
    if not isinstance(selected, ContractBoundHandler) or selected._execution_bound:
        value = extract_scheduling(value, spec=spec, tool_name=tool_type)
    scheduling = {key: value[key] for key in ("_tool_background", "_tool_scheduling_error") if key in value}

    if tool_type == OPEN_BROWSER_TOOL_SPEC.capability_id:
        handler = _resolved_handler_for_round(engine, tool_type, frozen_selection)
        if handler is None:
            return None
        try:
            normalized = handler.normalize_call(value)
        except Exception:
            normalized = None
        if normalized is None:
            return invocation_from_call(
                value,
                source=source,
                invocation_id=invocation_id,
                capability_selection=frozen_selection,
            )
        receipt = value.get(TOOL_EXECUTION_RECEIPT_FIELD)
        if isinstance(receipt, dict):
            normalized[TOOL_EXECUTION_RECEIPT_FIELD] = dict(receipt)
        normalized.update(scheduling)
        return invocation_from_call(
            normalized,
            source=source,
            invocation_id=invocation_id,
            capability_selection=frozen_selection,
        )

    # Keep input unchanged until the display wrapper resolves the current
    # implementation. An unavailable target still receives a paired error.
    handler = selected
    if handler is None:
        # Unknown or unavailable names are still genuine model decisions. Keep
        # the invocation so validation can return one ordinary tool result;
        # dropping it here would leave the model waiting for a result forever.
        return invocation_from_call(
            value,
            source=source,
            invocation_id=invocation_id,
            capability_selection=frozen_selection,
        )
    if tool_type == "computer_use":
        # This contract never rewrites arguments. Defer its one diagnostic
        # validation to admission, where exceptions remain observable and stale
        # contracts are checked first. A failed call still needs a paired result.
        return invocation_from_call(
            value,
            source=source,
            invocation_id=invocation_id,
            capability_selection=frozen_selection,
        )
    try:
        normalized = handler.normalize_call(value)
    except Exception:
        normalized = None
    if normalized is None:
        # This is still a genuine attempt to call a known tool. Preserve the
        # raw arguments so validation can produce an observable bad_args
        # terminal result instead of dropping the call during normalization.
        return invocation_from_call(
            value,
            source=source,
            invocation_id=invocation_id,
            capability_selection=frozen_selection,
        )
    receipt = value.get(TOOL_EXECUTION_RECEIPT_FIELD)
    if isinstance(receipt, dict):
        normalized[TOOL_EXECUTION_RECEIPT_FIELD] = dict(receipt)
    normalized.update(scheduling)
    for key in (TOOL_MODEL_NAME_FIELD, TOOL_MODEL_ARGUMENTS_FIELD):
        if key in value:
            normalized[key] = value[key]
    return invocation_from_call(
        normalized,
        source=source,
        invocation_id=invocation_id,
        capability_selection=frozen_selection,
    )


def _resolved_handler_for_round(engine: Any, tool_type: str, capability_selection: Any) -> Any:
    if capability_selection is not None:
        frozen_handlers = getattr(capability_selection, "resolved_handlers", None)
        if isinstance(frozen_handlers, Mapping):
            return frozen_handlers.get(tool_type)
    return (getattr(engine, "tool_handlers", {}) or {}).get(tool_type)


def _normalize_invocation_source(value: Any) -> str:
    source = str(value or "").strip()
    if source in {NATIVE_OPENAI, NATIVE_ANTHROPIC}:
        return source
    return ""
