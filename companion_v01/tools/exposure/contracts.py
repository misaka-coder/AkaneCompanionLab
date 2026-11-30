"""Published contracts, not execution grants.

Only public ToolSpecs and opaque revision digests can enter durable snapshots.
Handlers, credentials and runtime configuration stay in the existing host.
"""
from __future__ import annotations

from copy import copy, deepcopy
from dataclasses import asdict
import hashlib
import json
import logging
from typing import Any, Mapping

from capcore import CapabilityResult, CapabilityToolSpec

from ..contracts import ToolExecutionAdmission, ToolExecutionResult

logger = logging.getLogger(__name__)


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def scope_key(*, profile_user_id="", session_id="", character_pack_id="", client_mode="", domain_profile_id="", authorization_profile_user_id="") -> str:
    return digest([profile_user_id, session_id, character_pack_id, client_mode, domain_profile_id, authorization_profile_user_id])


def contract_snapshot(handler: Any, *, scope: str) -> dict[str, Any] | None:
    spec = handler.tool_spec()
    if not isinstance(spec, CapabilityToolSpec):
        return None
    public = asdict(spec)
    adapter = getattr(handler, "adapter", None)
    revision = getattr(handler, "contract_revision", "") or getattr(adapter, "contract_revision", "")
    if callable(revision):
        revision = revision()
    fingerprint = digest({"spec": public, "provider_revision": str(revision or "")})
    reference_digest = digest([scope, spec.capability_id, fingerprint])
    reference_encoder = getattr(handler, "contract_reference", None)
    return {
        "capability_id": spec.capability_id,
        # asdict already detached every field from the live handler's spec.
        "spec": public,
        "fingerprint": fingerprint,
        "native_policy_accepted": bool(getattr(handler, "policy_accepted_native_tool", False)),
        # This identifies the disclosed contract in this scope. It never grants
        # permissions; the live target is checked again at every execution.
        "contract_ref": reference_encoder(reference_digest) if callable(reference_encoder) else "contract_" + reference_digest,
    }


def contract_failure(capability_id: str, reason: str = "capability_not_available") -> ToolExecutionResult:
    recovery = {"hint": "Check the current tool and its arguments."}
    if reason == "capability_not_available":
        recovery = {
            "list": {"tool": "capability_list"},
            "hint": "This target is not available in the current scope. Check the current directory; do not infer a permission change from an unavailable executor.",
        }
    elif reason == "capability_resolution_failed":
        recovery = {
            "hint": "Resolving the current implementation of this target failed inside the host; nothing ran. This is not a permission or availability change, so do not retry the same call unchanged.",
            "list": {"tool": "capability_list"},
        }
    elif reason == "capability_target_invalid":
        recovery = {
            "hint": "Use capability_invoke with a target capability_id and an arguments object. Call discovery tools directly.",
            "list": {"tool": "capability_list"},
        }
    elif reason == "tool_not_declared":
        recovery = {"hint": "Use capability_invoke with this exact capability_id and its arguments. capability_load provides the current usage if needed."}
    elif reason == "executor_runtime_changed":
        recovery = {"hint": "The executor restarted before dispatch; nothing ran. Retry against the current executor."}
    payload = {
        "status": "rejected", "reason": reason, "capability_id": capability_id,
        "executed": False,
        "recovery": recovery,
    }
    return ToolExecutionResult(
        tool_type=capability_id,
        capability_result=CapabilityResult(is_error=True, status="rejected", reason=reason, content=payload),
        followup_context=canonical(payload),
        stream_events=[{"type": "capability_execution_result", **{k: payload[k] for k in ("status", "reason", "capability_id")}, "tool_type": capability_id, "executed": False}],
        state_updates={"capability_execution": payload},
    )


class ContractBoundHandler:
    """Frozen presentation, resolved once to a current implementation per call.

    Fingerprints describe the published view; they never grant or gate execution.
    A bound copy uses the live spec for validation and policy, and pins its worker.

    A resolver that raises is a host fault: it must not be flattened into "the
    target is unavailable", so the four callers below label that case with its
    own reason while a missing target keeps its existing meaning.
    """

    # Reported when the live implementation cannot be resolved at all, as
    # opposed to a target that is simply not available in this scope.
    RESOLUTION_FAILURE_REASON = "capability_resolution_failed"

    def __init__(self, handler, snapshot: Mapping[str, Any], *, current_handler, native_declared=True, execution_bound=False):
        self._handler = handler
        self.snapshot = deepcopy(dict(snapshot))
        self._current_handler = current_handler
        self.native_declared = native_declared
        self._execution_bound = execution_bound
        self.tool_type = str(snapshot["capability_id"])
        self._spec = CapabilityToolSpec(**deepcopy(snapshot["spec"]))
        self.policy_accepted_native_tool = bool(snapshot.get("native_policy_accepted", False))

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_handler"), name)

    def tool_spec(self):
        return self._handler.tool_spec() if self._execution_bound else self._spec

    def tool_metadata(self):
        from ..traits import project_tool_metadata
        metadata = self._handler.tool_metadata()
        return project_tool_metadata(self.tool_spec(), classification=asdict(metadata))

    def bind_for_execution(self):
        """Resolve the current implementation for one call.

        Returns ``None`` only when this call must not run through this binding
        (an undeclared tool). A resolver fault is not a missing target and is
        left to the caller to report.
        """
        if not self.native_declared:
            return None
        if self._execution_bound:
            return self
        handler = self._current_handler(self.tool_type)
        if handler is None:
            return None
        bound = copy(self)
        bound._handler = handler
        bound._execution_bound = True
        bound.policy_accepted_native_tool = bool(getattr(handler, "policy_accepted_native_tool", False))
        return bound

    def bind_for_scheduling(self, call):
        """Classify and execute the same current binding, not a disclosed spec.

        The host-owned selection is the existing per-call carrier consumed by
        preparation. Without it an unbound view cannot promise which handler
        the later execute callback will use, so scheduling stays conservative.
        """
        if self._execution_bound:
            return self
        from dataclasses import replace
        from types import MappingProxyType
        from .models import CapabilitySelection
        from ..protocol.invocation import TOOL_CAPABILITY_SELECTION_FIELD

        selection = call.get(TOOL_CAPABILITY_SELECTION_FIELD)
        if not isinstance(selection, CapabilitySelection):
            return None
        selected_name = str(call.get("type") or "")
        if selection.resolved_handlers.get(selected_name) is not self:
            return None
        bound = self.bind_for_execution()
        if bound is not None:
            call[TOOL_CAPABILITY_SELECTION_FIELD] = replace(selection, resolved_handlers=MappingProxyType(
                {**selection.resolved_handlers, selected_name: bound}))
        return bound

    def availability_error(self):
        grant = getattr(self._handler, "invocation_grant_active", None)
        if callable(grant) and not grant():
            return "capability_not_available"
        try:
            return "" if self._current_handler(self.tool_type) is not None else "capability_not_available"
        except Exception:
            return self.RESOLUTION_FAILURE_REASON

    def normalize_call(self, value):
        # Preserve the raw input until admission resolves the live schema.
        if not self._execution_bound:
            return dict(value) if isinstance(value, dict) else None
        return self._handler.normalize_call(value)

    def capability_status(self, **kwargs):
        if self._handler is None:
            return {"enabled": False, "status": "unavailable", "reason": "capability_not_available"}
        status = getattr(self._handler, "capability_status", None)
        return status(**kwargs) if callable(status) else {"enabled": True, "status": "ready"}

    def admit_execution(self, *, call, context):
        bound, reason = self._bound_for_call()
        if reason:
            return ToolExecutionAdmission.stop(contract_failure(self.tool_type, reason))
        return bound._handler.admit_execution(call=call, context=context)

    def execute(self, *, call, context):
        bound, reason = self._bound_for_call()
        return contract_failure(self.tool_type, reason) if reason else bound._handler.execute(call=call, context=context)

    def execute_admitted(self, *, call, context):
        bound, reason = self._bound_for_call()
        return contract_failure(self.tool_type, reason) if reason else bound._handler.execute_admitted(call=call, context=context)

    def retain_invocation(self):
        # Preparation/routing already pinned this implementation. Retention is
        # lifetime management, not another admission: execute[_admitted] still
        # checks current authority after any policy wait or provider change.
        bound = self if self._execution_bound else self._bound_for_call()[0]
        if bound is None:
            return self
        retained = copy(bound)
        retain = getattr(bound._handler, "retain_invocation", None)
        retained._handler = retain() if callable(retain) else bound._handler
        return retained

    def _bound_for_call(self):
        """Bind this call, or name why it could not be bound.

        Keeps the failure taxonomy in one place: undeclared tools, targets that
        are genuinely unavailable, and a host resolver that raised.
        Every caller receives the same (binding, reason) pair.
        """
        if not self.native_declared:
            return None, "tool_not_declared"
        try:
            bound = self.bind_for_execution()
        except Exception as exc:
            logger.warning(
                "capability resolution failed: tool=%s error=%s",
                self.tool_type,
                type(exc).__name__,
            )
            return None, self.RESOLUTION_FAILURE_REASON
        if bound is None:
            return None, "capability_not_available"
        reason = bound.availability_error()
        return bound, reason

    def release_invocation(self):
        release = getattr(self._handler, "release_invocation", None)
        if callable(release):
            release()
