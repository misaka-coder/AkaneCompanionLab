"""Host program calls over the existing selection, handler and execution broker.

No capability registry, delivery, retry or background work is owned here.
"""
from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

from companion_v01.channels.modes import ModeProfileRegistry
from companion_v01.execution.broker.contracts import ServerLocalBrokerResult
from companion_v01.execution.policies.limits import tool_input_arguments
from companion_v01.execution.policies.selection import policy_tool_spec


def execute_program_handler(*, broker, handler, call, context, input_arguments=None, execute=None):
    """Execute an already selected handler without changing its admission rules."""
    return broker.execute_server_local(
        tool_id=handler.tool_type,
        invocation_id=context.invocation_id,
        dispatch=lambda: (execute or handler.execute)(call=call, context=context),
        ledger_scope=f"{context.profile_user_id}\x1f{context.session_id}",
        request_data={"arguments": call},
        input_arguments=tool_input_arguments(handler, call) if input_arguments is None else input_arguments,
        policy_spec=policy_tool_spec(handler),
        policy_client_mode=context.client_mode,
    )


class ProgramCapabilityCaller:
    """A synchronous port for trusted host consumers, not an approval grant.

    The host injects its existing resolvers and unique broker. Explicit activity
    selection retains actor/character/intent and the execution allowlist; media
    preparation retains the ordinary tool-handler selection. Neither path can
    pick a different executor or fall back to an unconfigured one.
    """

    def __init__(self, *, resolve_handlers, resolve_selection, broker):
        self._resolve_handlers = resolve_handlers
        self._resolve_selection = resolve_selection
        self._broker = broker

    def _resolve(self, capability_id, context, intent_text):
        client = ModeProfileRegistry().resolve_from_payload({"client_mode": context.client_mode})
        if intent_text is None:
            handler = self._resolve_handlers(
                profile_user_id=context.profile_user_id, session_id=context.session_id,
                client_context=client,
            ).get(capability_id)
        else:
            selection = self._resolve_selection(
                client_context=client, profile_user_id=context.profile_user_id,
                session_id=context.session_id,
                authorization_profile_user_id=context.request_context.get("authorization_profile_user_id", ""),
                character_pack_id=context.character_pack_id, intent_text=intent_text,
            )
            handler = selection.resolved_handlers.get(capability_id)
            if selection.execution_allowlist is not None and capability_id not in selection.execution_allowlist:
                handler = None
            context = replace(context, capability_selection=selection)
        return handler, context

    def available(self, capability_id, *, context, intent_text=None):
        handler, _ = self._resolve(capability_id, context, intent_text)
        return handler is not None

    def call(self, capability_id, arguments, *, context, intent_text=None):
        if context.cancel_requested and context.cancel_requested():
            return ServerLocalBrokerResult(status="cancelled", reason="invocation_cancelled")
        handler, context = self._resolve(capability_id, context, intent_text)
        if handler is None:
            return ServerLocalBrokerResult(status="unavailable", reason="program_capability_unavailable")
        call = handler.normalize_call({"type": capability_id, "arguments": arguments})
        if call is None:
            return ServerLocalBrokerResult(status="rejected", reason="program_capability_request_invalid")
        if not context.invocation_id:
            context = replace(context, invocation_id="host-program-" + uuid4().hex)
        return execute_program_handler(broker=self._broker, handler=handler, call=call, context=context)
