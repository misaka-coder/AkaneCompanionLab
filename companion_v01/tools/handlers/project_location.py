"""Invocation-time project defaults; coordinates are not filesystem grants."""
from __future__ import annotations

from ...project_workspaces.contracts import ProjectWorkspaceError


def project_scope(service, context):
    request = context.request_context if isinstance(context.request_context, dict) else {}
    scope = service.scope_for(
        profile_user_id=context.profile_user_id, session_id=context.session_id,
        client_mode=context.client_mode,
        actor_stable_id=str(request.get("actor_stable_id") or ""),
        actor_profile_user_id=str(request.get("actor_profile_user_id") or ""),
        working_agent=bool(context.agent_session),
    )
    return scope.for_agent(context.agent_session.agent_id) if context.agent_session else scope


def default_project_location(service, context, *, allow_missing_actor=True):
    """Return the current selection, or this execution's original root.

    Explicit task bindings remain fixed. A turn's working_directory is a prompt
    snapshot, not authority over a subsequent select/close. An Agent's original
    binding is its own execution root, independent of the parent's selection.
    """
    if context.execution_scope is not None:
        return {"workspace_id": "", "working_directory": context.execution_scope.working_directory}
    if service is not None:
        try:
            scope = project_scope(service, context)
            selected = service.current(scope=scope)
        except ProjectWorkspaceError as exc:
            # Host-triggered group continuations need not have a member identity.
            if not allow_missing_actor or exc.reason not in {"group_actor_required", "group_actor_profile_required"}:
                raise
            selected = None
        if selected is not None:
            return selected
    directory = context.agent_session.working_directory if context.agent_session else ""
    if not directory and service is None:
        directory = context.working_directory or ""
    return {"workspace_id": "", "working_directory": directory}
