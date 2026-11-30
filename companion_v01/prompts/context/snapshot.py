"""Request-local frozen prompt material snapshot."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from ..contracts import ContextEnvironment, ContextMaterials, ContextRequest
from .materials import prepare_materials
from .memory_projection import MemoryProjectionView


@dataclass(frozen=True)
class PromptMaterialSnapshot:
    key: str
    materials: ContextMaterials
    execution_context: str


def prepare_request_materials(
    engine: Any, request: ContextRequest, environment: ContextEnvironment,
    projection: MemoryProjectionView, exposure: Any, *, fallback: ContextMaterials | None = None,
) -> ContextMaterials:
    """Sample model-facing state once per task; keep authority and tool history live."""
    state = request.request_projection_state
    if not isinstance(state, dict):
        return fallback if fallback is not None else prepare_materials(engine, request, environment, projection)
    # This private, in-memory value belongs to PreparedTurn, never to the engine
    # or a durable projection. Only explicit context/contract boundaries refresh
    # it; time, care/playback state and cwd changes during ordinary tools do not.
    key = hashlib.sha256(json.dumps({
        "identity": (request.profile_user_id, request.session_id, request.character_pack_id,
                     request.current_user_source_id, request.user_message, request.now_ts,
                     request.current_input_transient, request.current_actor_relation,
                     request.authorization_profile_user_id, request.actor_stable_id, request.actor_profile_user_id),
        "client": environment.client_context.to_public_dict(),
        "domain": environment.domain_profile.id,
        "mode": (getattr(environment.prompt_profile, "id", ""), environment.care_enabled,
                 environment.debug_enabled, environment.prompt_profile.system_prompt_override,
                 environment.prompt_profile.mode_prompt_override(debug_enabled=environment.debug_enabled)),
        "generation": projection.provider_projection.get("compaction_generation"),
        "projection": (projection.projection_authoritative, bool(projection.projection_recovery_failure),
                       projection.provider_projection.get("provider_profile")),
        "model": request.chat_model_override,
        "control": (
            request.allow_tool_call,
            request.extra_user_context,
            request.stable_extra_context,
            request.stable_system_context,
        ),
        "contracts": (exposure.native_tools, exposure.published_plugin_blocks,
                      getattr(exposure, "execution_stable_context", ""), exposure.tool_prompt_context),
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    snapshot = state.get("_response_prompt_snapshot")
    if isinstance(snapshot, PromptMaterialSnapshot) and snapshot.key == key:
        exposure.execution_context = snapshot.execution_context
        return deepcopy(snapshot.materials)
    materials = prepare_materials(engine, request, environment, projection)
    state["_response_prompt_snapshot"] = PromptMaterialSnapshot(
        key=key, materials=deepcopy(materials), execution_context=exposure.execution_context,
    )
    return materials
