"""Current-session workspace metadata, rebuilt after compaction without replaying data."""
from __future__ import annotations

from ...tools.contracts import ToolExecutionContext
from ...tools.orchestration.notices import build_workspace_notice
from ...tools.orchestration.workspace import (
    OrchestrationWorkspaceScope, OrchestrationWorkspaceStore, WorkspaceScopeError,
)


def prepare_workspace_notice(engine, request, exposure, *, allow_tool_call: bool):
    if not allow_tool_call:
        return None
    selection = exposure.capability_selection
    if selection is None:
        return None
    if selection.execution_allowlist is not None and "capability_exec" not in selection.execution_allowlist:
        return None
    catalog = selection.capability_catalog
    if catalog is None or catalog.entry("capability_exec") is None:
        return None
    store = getattr(engine, "orchestration_workspaces", None)
    if not isinstance(store, OrchestrationWorkspaceStore):
        return None
    coordinates = request.tool_coordinates
    config = request.agent_config
    context = ToolExecutionContext(
        now_ts=request.now_ts,
        visual_payload={},
        profile_user_id=coordinates["profile_user_id"],
        session_id=coordinates["session_id"],
        character_pack_id=coordinates["character_pack_id"],
        agent_session=config.scope if config is not None else None,
        request_context={"actor_stable_id": request.actor_stable_id},
    )
    instance = getattr(engine, "instance_context", None)
    try:
        scope = OrchestrationWorkspaceScope.from_tool_context(
            context, bot_id=str(instance.instance_id) if instance is not None else "",
        )
    except WorkspaceScopeError:
        return None  # Missing trusted coordinates never fall back to another bucket.
    return build_workspace_notice(store, scope)
