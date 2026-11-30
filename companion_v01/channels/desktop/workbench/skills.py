"""Read the live Skill metadata for the selected desktop conversation."""
from __future__ import annotations

import logging
from types import SimpleNamespace

from companion_v01.agent.contracts import AgentSessionConfig, AgentSessionScope
from companion_v01.channels.protocol import ClientCapability
from companion_v01.conversation.targets import is_service_domain
from companion_v01.prompts.context.tool_context import ToolContext
from companion_v01.prompts.contracts import ContextRequest
from companion_v01.prompts.domains import DomainProfileRegistry
from companion_v01.prompts.profiles import PromptModule
from companion_v01.tools.protocol.names import canonical_tool_name


logger = logging.getLogger(__name__)


def _catalog(status, skills=()):
    return {"ok": True, "status": status, "skills": list(skills)}


def _current_selection(workbench, scope, agent_id, client):
    engine = workbench.engine
    prompt_profile = engine._get_prompt_profile_registry().resolve(client)
    if not prompt_profile.includes(PromptModule.TOOLS):
        return None
    projection_state = None
    if agent_id:
        agent_scope = AgentSessionScope(agent_id=agent_id, label="", parent_profile_user_id=scope.profile,
            parent_session_id=scope.session, parent_character_pack_id=scope.character)
        projection_state = {"_agent_config": AgentSessionConfig(scope=agent_scope, model_client=None,
            execution_target=None, system_prompt="")}
        coordinates = agent_scope.memory_coordinates
    else:
        profile, session = workbench.material_identity(scope)
        coordinates = {"profile_user_id": profile, "session_id": session, "character_pack_id": scope.character}
    request = ContextRequest(**coordinates, user_message="", recent_raw=[], confirmed_snippets=[], now_ts=0,
        authorization_profile_user_id=scope.profile, request_projection_state=projection_state)
    environment = SimpleNamespace(client_context=client, tool_capability_available=True,
        domain_profile=DomainProfileRegistry().get(""))
    return ToolContext.resolve_current_selection(engine, request, environment)


def read_skill_catalog(workbench, scope, agent_id):
    """Inspect current authority, not the projection of an in-flight prompt.

    This doesn't load bundles, activate tools or publish exposure. Selection is
    built in memory from the same client and tool coordinates as a new turn.
    These are candidates: only the turn-time load planner can confirm the
    complete dependency closure, current revisions and bundle size.
    """
    engine = workbench.engine
    if is_service_domain(scope.character):
        raise ValueError("workbench_scope_required")
    workbench.sessions.require(scope, agent_id)
    if not agent_id:
        existing = engine.store.get_session(scope.profile, scope.session)
        if existing and existing.get("character_pack_id") not in (None, "", scope.character):
            raise ValueError("session_character_mismatch")
    try:
        client = engine._resolve_client_protocol_context({"client_mode": "desktop_pet"})
        if not client.has_capability(ClientCapability.TOOL_ACTIONS):
            return _catalog("ready")
        selection = _current_selection(workbench, scope, agent_id, client)
        if selection is None:
            return _catalog("ready")
        catalog = selection.capability_catalog
        if catalog is None:
            return _catalog("unavailable")
        ready = {canonical_tool_name(name) for name in selection.tool_names if name in selection.resolved_handlers}
        ceiling = selection.execution_allowlist
        if ceiling is not None:
            ceiling = {canonical_tool_name(name) for name in ceiling}
            ready &= ceiling
        # With an explicit ceiling, load_skill is the Skill-read grant even
        # when the unified loader is the only exposed entry point.
        unified_load = "capability_load" in ready and (ceiling is None or "load_skill" in ceiling)
        if "load_skill" not in ready and not unified_load:
            return _catalog("ready")

        registry = engine._get_skill_registry()
        if registry is None:
            return _catalog("unavailable")
        available = ready.intersection(set(catalog.capability_ids) | set(catalog.discovery_tool_ids))
        snapshot = registry.snapshot()
        skills = [
            {"name": entry.name, "description": entry.description, "source": entry.source, "revision": entry.revision}
            for entry in sorted(snapshot.entries, key=lambda entry: entry.name)
            if {canonical_tool_name(name.removeprefix("tool:")) for name in entry.required_tools} <= available
        ]
        return _catalog("degraded" if snapshot.diagnostics else "ready", skills)
    except Exception as exc:
        # Optional providers/Skill packages can fail without breaking the workbench.
        # Never emit the provider's message, which can include private paths.
        logger.warning("Workbench Skill catalog unavailable: %s", type(exc).__name__)
        return _catalog("unavailable")
