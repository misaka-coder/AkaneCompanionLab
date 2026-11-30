"""Adapt admitted Jobs messages to the common turn input and memory records."""
from dataclasses import replace
import hashlib
import time
import uuid

from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.collaboration.routing import subagent_wake_route
from ..turns.input_memory import prepare_user_record


def message_event(body, message, scope):
    return {"event_type": "agent.message", "source": "host.agent_messages", "data": {
        "message_id": str(message.get("message_id") or ""),
        "agent_sender": str(message.get("sender_kind") or "host"),
        "agent_sender_id": str(message.get("sender_id") or ""),
        "agent_sender_name": str(message.get("sender_name") or ""),
        "agent_recipient": "subagent", "agent_recipient_id": scope.agent_id,
        "agent_recipient_name": scope.label, "body": body,
        "reply_to": str(message.get("reply_to") or ""),
        "timestamp": int(time.time()),
        "artifact_handles": [str(item["handle"]) for item in message.get("artifacts") or []],
    }}


def input_payload(body, message, config, *, source_key):
    record = dict(message.get("input_record") or {})
    metadata = dict(record.get("memory_metadata") or {})
    if "message_addressing" in metadata:
        metadata["message_addressing"] = dict(metadata["message_addressing"])
    memory_text = str(record.get("content") or body)
    if message.get("artifacts"):
        memory_text += "\n本消息材料：" + ", ".join(str(item["handle"]) for item in message["artifacts"])
    payload = {**metadata, **record, "message": body, "memory_message": memory_text, "memory_idempotency_key": source_key,
        "user_id": config.scope.agent_id, "real_user_id": config.scope.agent_id, "character_pack_id": "",
        "_agent_config": config, "_agent_session_scope": config.scope}
    payload.pop("_room_wake_route", None)
    if message.get("sender_kind") not in {"", "human"}:
        event = record.get("_agent_event") or message_event(body, message, config.scope)
        payload.update(turn_kind="plugin_event", plugin_external_event=event)
    return payload


def session_payload(request, config):
    if config.recovery_context:
        # The original task is already a namespace fact, not a new human input.
        payload = {"message": "", "memory_message": "", "transient_user_message": True,
            "user_id": config.scope.agent_id, "real_user_id": config.scope.agent_id,
            "character_pack_id": "", "_agent_config": config, "_agent_session_scope": config.scope}
    else:
        payload = input_payload(request.task, {"message_id": request.message_id, "sender_kind": request.sender_kind,
            "sender_id": request.sender_id, "reply_to": request.reply_to, "artifacts": request.artifacts,
            "input_record": request.input_record}, config, source_key=f"agent:{request.child_session_id}:{request.run_id or request.message_id or uuid.uuid4().hex}")
    metadata = dict(request.execution_context)
    # Only the primary host admission binds this run, including a recovered
    # attempt. Supplementary mailbox inputs and historical events do not.
    if route := subagent_wake_route(request):
        payload["_room_wake_route"] = route
    # Reply coordinates may belong to an older run; they are not its caller.
    # Keep QQ routing separate from the current host-frozen authority. Missing
    # authority stays empty, never filled by historical input/memory metadata.
    # Desktop coordinates must not synthesize the QQ admission marker, and
    # conflicting markers already in an input are not erased to gain access.
    if metadata.get("client_mode") == "qq_text":
        payload["qq_delivery_context"] = dict(request.reply_delivery.get("context") or {})
        payload.update({key: str(metadata.get(key) or "") for key in (
            "actor_stable_id", "actor_profile_user_id", "authorization_profile_user_id")})
    reference_key = "_memory_desktop_ref" if metadata.get("client_mode") == "desktop_pet" else "_memory_qq_ref"
    payload[reference_key] = request.conversation_ref
    if not payload.get("channel"):
        delivery = request.reply_delivery.get("context") or {}
        payload["channel"] = ("qq_group" if delivery.get("is_group") else "qq_private") if metadata.get("client_mode") == "qq_text" else "desktop"
    payload.update({key: metadata[key] for key in ("client_mode", "actor_stable_id", "actor_profile_user_id",
        "authorization_profile_user_id", "group_id", "user_qq", "_memory_qq_ref", "_memory_desktop_ref") if key in metadata})
    return payload


def _consumed_completion_notice(store, scope, message, channel):
    """A queued host notice may outlive the request that already read its result."""
    ids = (message.get("input_record") or {}).get("_host_completion_job_ids") or []
    if message.get("sender_kind") != "host" or message.get("sender_id") != "host.jobs" or len(ids) != 1:
        return False
    job = store.get(ids[0], owner=HostJobOwner(scope.parent_profile_user_id, scope.parent_session_id))
    if (job is None or not (job.model_consumed_by or job.cancel_requested) or job.channel != channel
            or job.character_pack_id != scope.parent_character_pack_id
            or message.get("message_id") != job.completion_event_id):
        return False
    from ...jobs.agent_sessions import restore_session
    destination = restore_session(job)
    return destination is not None and destination.agent_id == scope.agent_id


def collect_session_inputs(engine, turn, state):
    """Drain admitted inputs once, at the same boundaries as normal steering."""
    scope = turn.agent_session
    runtime = getattr(engine, "host_subagent_jobs", None)
    if scope is None or not scope.run_id or runtime is None:
        return False
    owner = HostJobOwner(scope.parent_profile_user_id, scope.parent_session_id)
    config = turn.prompt.request_projection_state["_agent_config"]
    pending = runtime.store.pending_subagent_inputs(scope.run_id, owner=owner)
    added = False
    for item in pending:
        if _consumed_completion_notice(runtime.store, scope, item.get("message") or {},
                                       turn.request.client_context.effective_mode.value):
            runtime.store.acknowledge_subagent_inputs(item["job_id"], owner=owner, source_ids=[item["source_id"]])
            continue
        source_id = "agent-input:" + hashlib.sha256((scope.agent_id + "\0" + item["job_id"] + "\0" + item["source_id"]).encode()).hexdigest()
        payload = input_payload(item["task"], item.get("message") or {}, config, source_key=source_id)
        payload.update({key: turn.request.payload[key] for key in (
            "client_mode", "actor_stable_id", "actor_profile_user_id", "authorization_profile_user_id")
            if key in turn.request.payload and key not in payload})
        if payload.get("initiative_rule_id"):
            if not engine.initiative_wake_is_current(payload=payload, **scope.memory_coordinates).get("ok"):
                runtime.store.acknowledge_subagent_inputs(item["job_id"], owner=owner, source_ids=[item["source_id"]])
                continue
            payload["turn_kind"] = "qq_initiative"
        event = payload.get("plugin_external_event")
        request = replace(turn.request, payload=payload, user_message=item["task"], now_ts=int(payload.get("timestamp") or time.time()),
                          plugin_external_event=event)
        identity = replace(turn.identity, actor_stable_id=str(payload.get("actor_stable_id") or ""),
            actor_display_name=str(payload.get("actor_display_name") or ""))
        # A hidden host wake is transient; an actually admitted supplementary
        # owner message is not. It gets its own immutable source exactly once.
        input_persistence = replace(turn.persistence, transient_user_turn=False, current_input_transient=False)
        record = prepare_user_record(engine, identity, request, input_persistence,
            memory_user_message=engine._render_external_event_memory_content(event) if event else payload["memory_message"],
            user_memory_source_id=source_id, message_addressing=payload.get("message_addressing") or {},
            forward_references=payload.get("forward_references") or [], precommitted_source_id="", precommitted_voice_turn_id="")
        if event:
            recorded = engine.memcore_manager.append_standalone_event(
                {"event_type": event["event_type"], "source": event["source"], "fields": event["data"]},
                source_id=source_id, turn_id=turn.memory.turn_id, **scope.memory_coordinates)
        else:
            recorded = engine.memcore_manager.append_turn_user_input(record, turn_id=turn.memory.turn_id,
                actor_stable_id=str(payload.get("actor_stable_id") or ""),
                actor_display_name=str(payload.get("actor_display_name") or ""), **scope.memory_coordinates)
        if not recorded.get("ok"):
            raise RuntimeError("agent_input_trace_failed")
        runtime.store.acknowledge_subagent_inputs(item["job_id"], owner=owner, source_ids=[item["source_id"]])
        state.recent_raw_for_turn.append(record)
        added = True
        completion_ids = payload.get("_host_completion_job_ids")
        if completion_ids:
            from ..completions.collection import seed_idle_completion_results
            completion_turn = replace(turn, request=replace(turn.request, payload=payload))
            seed_idle_completion_results(engine, completion_turn, state)
    return added


def seal_session_inputs(engine, turn, *, defer_pending=False):
    scope = turn.agent_session
    runtime = getattr(engine, "host_subagent_jobs", None)
    if scope is not None and scope.run_id and runtime is not None and defer_pending:
        owner = HostJobOwner(scope.parent_profile_user_id, scope.parent_session_id)
        for item in runtime.store.pending_subagent_inputs(scope.run_id, owner=owner):
            if _consumed_completion_notice(runtime.store, scope, item.get("message") or {},
                                           turn.request.client_context.effective_mode.value):
                runtime.store.acknowledge_subagent_inputs(scope.run_id, owner=owner,
                    source_ids=[item["source_id"]])
    return bool(scope is None or not scope.run_id or runtime is None or runtime.store.seal_subagent_inputs(
        scope.run_id, owner=HostJobOwner(scope.parent_profile_user_id, scope.parent_session_id),
        defer_pending=defer_pending,
        execution_epoch=turn.prompt.request_projection_state["_agent_config"].execution_epoch))
