"""Prepare model input through explicit context stages."""

from __future__ import annotations

import logging
from typing import Any

from ..local_timings import LocalTimings, timing_scope
from ..skills.requested import WORKBENCH_REQUESTED_SKILLS

logger = logging.getLogger("akane.local_timing")

from .context.budget import fit_context_budget
from .context.composition import build_generation_context, finalize_context
from .context.diagnostics import ContextDiagnosticsMixin
from .context.environment import ContextEnvironmentMixin, resolve_environment
from .context.visual import VisualContextMixin
from .context.materials import ContextMaterialsMixin
from .context.memory_projection import prepare_projection
from .context.persona import PersonaContextMixin
from .context.snapshot import prepare_request_materials
from .context.tool_context import ToolContext
from .contracts import ContextRequest
from .history.dialogue import DialogueHistoryMixin


def prepare_context(engine: Any, *, request: ContextRequest) -> dict[str, Any]:
    stages = LocalTimings()
    environment = resolve_environment(engine, request)
    stages.mark("environment_ms")
    if (request.request_projection_state or {}).get(WORKBENCH_REQUESTED_SKILLS):
        from .context.skill_preload import publish_requested_skills
        publish_requested_skills(engine, request, environment)
    from ..channels.desktop.workbench.memory_requests import WORKBENCH_REQUESTED_MEMORIES
    if (request.request_projection_state or {}).get(WORKBENCH_REQUESTED_MEMORIES):
        from .context.memory_bookmarks import publish_requested_memories
        publish_requested_memories(engine, request, environment)
    from .context.output_protocol import publish_output_protocol_snapshot
    if request.agent_config is None:
        publish_output_protocol_snapshot(engine, request, environment)
    from .context.goals import publish_goal_snapshot
    publish_goal_snapshot(engine, request, environment)
    projection = prepare_projection(engine, request)
    stages.mark("projection_read_ms")
    if isinstance(projection, dict):
        return projection
    exposure = ToolContext(engine, request, environment, projection)
    failure = exposure.prepare()
    stages.mark("tool_exposure_ms")
    if failure is not None:
        return failure
    materials = prepare_request_materials(engine, request, environment, projection, exposure)
    stages.mark("request_materials_ms")
    projection.prepare_turns(request)
    generation_context = build_generation_context(engine, request, environment, projection, materials, exposure)
    stages.mark("history_assembly_ms")
    generation_context = fit_context_budget(
        engine,
        request,
        environment,
        projection,
        materials,
        exposure,
        generation_context,
    )
    stages.mark("context_budget_ms")
    if "memcore_projection_failure" in generation_context:
        return generation_context
    result = finalize_context(engine, request, environment, projection, exposure, generation_context)
    stages.mark("finalize_ms")
    logger.info("request_context_prepared scope=%s stages=%s",
        timing_scope(request.profile_user_id, request.session_id, request.character_pack_id), stages.snapshot())
    return result




class ModelContextMixin(
    VisualContextMixin,
    ContextEnvironmentMixin,
    PersonaContextMixin,
    ContextMaterialsMixin,
    ContextDiagnosticsMixin,
    DialogueHistoryMixin,
):
    """Host context access uses the same engine services and per-turn state."""

    _prepare_generation_context = prepare_context
