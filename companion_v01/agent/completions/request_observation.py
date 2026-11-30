"""Connect actual model requests with background completion consumption."""
from __future__ import annotations


def build_completion_request_observer(engine, *, binding_observer, model_client,
                                      generation_context, profile_user_id, session_id,
                                      character_pack_id, request_projection_state=None):
    """Compose Jobs evidence around an explicitly supplied binding observer.

    The assembly owner chooses the actual model once for both observers. This
    builder neither walks engine MRO nor rebuilds MemCore's binding callback.
    """
    runtime = getattr(engine, "host_tool_jobs", None)
    registry = getattr(runtime, "completion_work", None)
    state = request_projection_state or {}
    config = state.get("_agent_config")
    if registry is None or not bool(getattr(model_client, "supports_request_observer", False)):
        return binding_observer
    from companion_v01.jobs.contracts import HostJobOwner
    from companion_v01.agent.completions.request_receipts import request_completion_jobs
    context = generation_context
    turn_id = str(state.get("turn_id") or (context.get("memcore_projection_read") or {}).get("current_turn_id") or "")
    coordinates = config.scope.parent_coordinates if config else {
        "profile_user_id": profile_user_id, "session_id": session_id, "character_pack_id": character_pack_id}
    work = registry.request_work(owner=HostJobOwner(coordinates["profile_user_id"], coordinates["session_id"]),
        character_pack_id=coordinates["character_pack_id"], turn_id=turn_id)
    if work is None:
        return binding_observer
    from companion_v01.tools.contracts import ToolExecutionContext
    reference_context = ToolExecutionContext(profile_user_id=coordinates["profile_user_id"],
        session_id=coordinates["session_id"], character_pack_id=coordinates["character_pack_id"], now_ts=0, visual_payload={},
        client_mode=work.key[2], agent_session=config.scope if config else None,
        request_context={"actor_stable_id": state.get("actor_stable_id", "")})

    def observe(request):
        request["_pending_task_ids"] = list(work.pending_ids)
        # Clear even on rejection/exception. Only this attempt's exact input can
        # become a candidate, after all required binding observations succeed.
        work.observe_request([])
        receipt = binding_observer(request) if binding_observer is not None else {"ok": True, "status": "observed"}
        if isinstance(receipt, dict) and receipt.get("ok"):
            work.observe_request(request_completion_jobs(engine, work, context, request, reference_context=reference_context))
        return receipt
    observe.capture_compaction_context = bool(getattr(binding_observer, "capture_compaction_context", False))
    return observe
