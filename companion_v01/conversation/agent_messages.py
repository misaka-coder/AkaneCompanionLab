"""Explicit Agent messages over the existing Jobs mailbox and host turn queue.

Sending accepts an input; it does not join the recipient or capture its final.
Ordinary finals belong to their own human channel. Only another explicit
message can be a reply. The durable Jobs checkpoint retains message receipts.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as AdmissionTimeout
from contextvars import Context
import hashlib
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

from companion_v01.conversation.intents import HostJobTurnIntent, HostTurnResult

logger = logging.getLogger("akane.agent_messages")
SENDER_KINDS = frozenset({"human", "parent_model", "subagent", "host"})
RECIPIENT_KINDS = frozenset({"parent_model", "subagent"})
DISPOSITIONS = frozenset({"dialogue", "memory_only"})


@dataclass(frozen=True, slots=True)
class AgentMessageScope:
    """Real caller grants and parent binding, issued by the host."""
    profile_user_id: str
    session_id: str
    character_pack_id: str = ""
    actor_stable_id: str = ""
    actor_profile_user_id: str = ""
    channel: str = ""
    parent_target: Any = field(default=None, compare=False, repr=False)
    capability_selection: Any = field(default=None, compare=False, repr=False)
    authorization_profile_user_id: str = ""
    run_id: str = ""
    conversation_ref: str = ""


@dataclass(frozen=True, slots=True)
class AgentMessageRequest:
    message_id: str
    sender: str
    sender_id: str
    recipient: str
    body: str
    scope: AgentMessageScope
    recipient_agent_id: str = ""
    disposition: str = "dialogue"
    reply_to: str = ""
    artifacts: tuple[dict[str, str], ...] = ()
    reply_delivery: Mapping[str, Any] = field(default_factory=dict)
    turn_id: str = ""
    input_record: Mapping[str, Any] = field(default_factory=dict)


def new_message_id():
    return "msg_" + uuid.uuid4().hex


def message_id_for(agent_id, run_id, body, reply_to=""):
    material = "\0".join(str(item or "") for item in (agent_id, run_id, reply_to, body))
    return "msg_" + hashlib.sha256(material.encode()).hexdigest()[:32]


def normalize_request(request):
    if not isinstance(request, AgentMessageRequest):
        return None, "agent_message_request_invalid"
    if not isinstance(request.body, str) or not request.body.strip() or len(request.body) > 24000 or "\0" in request.body:
        return None, "agent_message_body_invalid"
    reply_to = str(request.reply_to or "").strip()
    if len(reply_to) > 200 or "\0" in reply_to:
        return None, "agent_message_reply_reference_invalid"
    if request.sender not in SENDER_KINDS or (
        request.recipient not in RECIPIENT_KINDS and not (request.recipient == "" and reply_to)
    ):
        return None, "agent_message_party_invalid"
    if request.disposition not in DISPOSITIONS:
        return None, "agent_message_disposition_invalid"
    if not isinstance(request.scope, AgentMessageScope) or not request.scope.profile_user_id or not request.scope.session_id:
        return None, "agent_message_scope_required"
    if request.recipient == "subagent" and not request.recipient_agent_id and not reply_to:
        return None, "agent_message_recipient_required"
    if request.recipient == "parent_model" and request.recipient_agent_id:
        return None, "agent_message_recipient_invalid"
    if len(request.artifacts) > 16 or any(not isinstance(item, Mapping) or not item.get("handle")
            or len(str(item["handle"])) > 500 or "\0" in str(item["handle"]) for item in request.artifacts):
        return None, "agent_message_artifacts_invalid"
    message_id = str(request.message_id or new_message_id())
    if len(message_id) > 200 or "\0" in message_id:
        return None, "agent_message_id_invalid"
    return replace(request, message_id=message_id, body=request.body.strip(), reply_to=reply_to), ""


class AgentReplySenders:
    """Channel delivery ports shared by working-session text and file actions."""
    def __init__(self):
        self._senders = {}
        self._lock = threading.RLock()

    def register(self, channel, sender):
        channel = str(channel or "").strip().lower()
        if not channel or not callable(sender):
            raise ValueError("agent_reply_sender_invalid")
        with self._lock:
            self._senders[channel] = sender

    def unregister(self, channel):
        with self._lock:
            self._senders.pop(str(channel or "").strip().lower(), None)

    def get(self, channel):
        with self._lock:
            return self._senders.get(str(channel or "").strip().lower())


class AgentMessageService:
    def __init__(self, *, engine, subagent_jobs, turn_requests=None, inbox_store=None,
                 conversation_ref_issuer=None, p2p_index=None):
        self.engine = engine
        self.subagent_jobs = subagent_jobs
        self._turn_requests = turn_requests
        self._inbox_store = inbox_store
        self._reference_issuer = conversation_ref_issuer
        self._p2p_index = p2p_index
        self._loop = None
        self._lock = threading.RLock()

    def bind_loop(self, loop):
        with self._lock:
            self._loop = loop

    def bind_turn_requests(self, turn_requests):
        with self._lock:
            self._turn_requests = turn_requests

    def bind_inbox_store(self, inbox_store):
        self._inbox_store = inbox_store

    def bind_p2p_index(self, p2p_index):
        self._p2p_index = p2p_index

    def _bound_record(self, agent_id, scope):
        record = self.subagent_jobs.store.subagent_record(agent_id, owner=_owner(scope),
            character_pack_id=scope.character_pack_id, channel=scope.channel)
        return record if record and not record["deleted"] and not record["deleting"] else None

    def context_scope(self, context):
        data = context.request_context
        return AgentMessageScope(profile_user_id=context.profile_user_id, session_id=context.session_id,
            character_pack_id=context.character_pack_id, channel=context.client_mode,
            actor_stable_id=str(data.get("actor_stable_id") or ""),
            actor_profile_user_id=str(data.get("actor_profile_user_id") or ""),
            authorization_profile_user_id=str(data.get("authorization_profile_user_id") or ""),
            parent_target=data.get("_model_execution_target"), capability_selection=context.capability_selection,
            run_id=context.agent_session.run_id if context.agent_session else "",
            conversation_ref=context.agent_session.conversation_ref if context.agent_session else (
                self._reference_issuer(context) if self._reference_issuer else ""))

    def submit_initiative_wake(self, intent, *, wake_context):
        """Admit a host wake through the original message/Jobs idle fence."""
        parent = wake_context["parent_coordinates"]
        if not wake_context.get("actor_stable_id"):
            return HostTurnResult(False, "rejected", "initiative_actor_required")
        result = self.send(AgentMessageRequest(
            message_id="initiative:" + intent.initiative_fire["decision_id"], sender="host",
            sender_id="host.initiative", recipient="subagent", recipient_agent_id=wake_context["agent_id"],
            body=intent.message,
            scope=AgentMessageScope(**parent, channel="desktop_pet", conversation_ref=intent.conversation_ref,
                actor_stable_id=wake_context["actor_stable_id"],
                actor_profile_user_id=wake_context.get("actor_profile_user_id", ""),
                authorization_profile_user_id=wake_context.get("authorization_profile_user_id", "")),
            input_record={"initiative_rule_id": intent.initiative_rule_id,
                "initiative_fire": intent.initiative_fire}), only_if_idle=True)
        return HostTurnResult(bool(result.get("ok")), str(result.get("status") or "accepted"),
            str(result.get("reason") or ""), "queued" if result.get("ok") else "not_sent",
            "initiative-job:" + str(result["job_id"]) if result.get("job_id") else "")

    def initiative_wake_is_waiting(self, item_id, *, wake_context):
        """Interpret the persisted (including legacy) wake receipt in its owner scope."""
        try:
            if not item_id.startswith("initiative-job:") or not item_id.removeprefix("initiative-job:"):
                return True
            parent = wake_context["parent_coordinates"]
            from companion_v01.jobs.contracts import HostJobOwner
            return self.subagent_jobs.input_is_waiting(item_id.removeprefix("initiative-job:"),
                owner=HostJobOwner(parent["profile_user_id"], parent["session_id"]))
        except Exception:
            logger.warning("initiative Agent receipt unavailable", exc_info=False)
            return True

    def send(self, request, *, only_if_idle=False, separate_turn=False):
        request, error = normalize_request(request)
        if request is None:
            return {"ok": False, "status": "rejected", "reason": error}
        if request.sender == "subagent" and self._bound_record(request.sender_id, request.scope) is None:
            return {"ok": False, "reason": "agent_message_binding_unavailable"}
        if request.reply_to:
            addressed, error = self._address_reply(request)
            if addressed is None:
                return {"ok": False, "reason": error, "message_id": request.message_id}
            request = addressed
        if request.recipient == "subagent":
            resolved = self.subagent_jobs.resolve_target(request.recipient_agent_id, owner=_owner(request.scope),
                character_pack_id=request.scope.character_pack_id, channel=request.scope.channel)
            if not resolved.get("ok"):
                return {**resolved, "message_id": request.message_id}
            request = replace(request, recipient_agent_id=resolved["agent_id"])
        if request.artifacts:
            resources = []
            for item in request.artifacts:
                resource = self.engine._get_generated_file_service().resolve_input_resource(
                    profile_user_id=request.scope.profile_user_id, session_id=request.scope.session_id,
                    target=item["handle"], timestamp=None)
                if resource is None:
                    return {"ok": False, "reason": "agent_message_artifact_unavailable", "message_id": request.message_id}
                resources.append({"handle": resource["handle"], "source": resource["source_type"], "name": resource["name"]})
            request = replace(request, artifacts=tuple(resources))
        event = self.event(request)
        if request.disposition == "memory_only":
            result = self._share_memory(request, event)
            self._index_accepted(request, event, result)
            return result
        if request.recipient == "subagent":
            return self._send_to_subagent(request, event, only_if_idle=only_if_idle, separate_turn=separate_turn)
        return self._send_to_parent(request, event)

    def _index_accepted(self, request, event, result, **evidence):
        index = self._p2p_index
        if (index is None or not result.get("ok") or request.scope.channel != "desktop_pet"
                or request.sender not in RECIPIENT_KINDS or request.recipient not in RECIPIENT_KINDS):
            return
        try:
            index.record_accepted(request, event, result, **evidence)
        except Exception as exc:
            # Admission and history already committed (Jobs/MemCore). This is a
            # read-side projection failure, not a reason to retry delivery.
            logger.warning("Agent P2P index update failed: %s", type(exc).__name__)

    def _address_reply(self, request):
        """Address a reply from its admitted incoming message, never from a name guess."""
        scope, store = request.scope, self.subagent_jobs.store
        if request.sender == "subagent":
            found = store.subagent_message_record(request.reply_to, owner=_owner(scope), agent_id=request.sender_id)
            if found is None:
                return None, "agent_message_reply_not_received"
            incoming = found["message"]["message"]
            kind, sender_id = incoming.get("sender_kind", ""), incoming.get("sender_id", "")
            fields = incoming.get("input_record", {}).get("_agent_event", {}).get("data", {})
        elif request.sender == "parent_model":
            found = store.subagent_question_record(request.reply_to, owner=_owner(scope))
            if found is None or found["question"]["status"] == "rejected":
                return None, "agent_message_reply_not_received"
            fields = found["question"]["request"]
            kind, sender_id = fields["agent_sender"], fields["agent_sender_id"]
        else:
            return None, "agent_message_reply_not_received"
        job = found["job"]
        if job.character_pack_id != scope.character_pack_id or job.channel != scope.channel:
            return None, "agent_message_reply_not_received"
        if kind not in RECIPIENT_KINDS:
            return None, "agent_message_reply_sender_not_agent"
        if request.recipient and request.recipient != kind:
            return None, "agent_message_reply_recipient_mismatch"
        agent_id = sender_id if kind == "subagent" else ""
        if kind == "subagent":
            bound = self._bound_record(agent_id, scope)
            if bound is None:
                return None, "agent_message_binding_unavailable"
            # The incoming message disambiguates names, including a name that
            # changed later. An explicit different stable ID is still a conflict.
            names = {agent_id, bound["job"].payload.get("label", ""), fields.get("agent_sender_name", "")}
            if request.recipient_agent_id and request.recipient_agent_id not in names:
                return None, "agent_message_reply_recipient_mismatch"
        elif request.recipient_agent_id:
            return None, "agent_message_reply_recipient_mismatch"
        return replace(request, recipient=kind, recipient_agent_id=agent_id), ""

    def event(self, request):
        def name(kind, agent_id):
            if kind == "subagent":
                record = self._bound_record(agent_id, request.scope)
                return str(record["job"].payload.get("label") or "工作 Agent") if record else "工作 Agent"
            if kind == "parent_model":
                client = self.engine._resolve_client_protocol_context({"client_mode": request.scope.channel})
                return self.engine._resolve_turn_speaker_identity(client, request.scope.character_pack_id)["assistant_name"]
            return request.scope.actor_stable_id or kind
        return {"event_type": "agent.message", "source": "host.agent_messages", "data": {
            "message_id": request.message_id, "agent_sender": request.sender, "agent_sender_id": request.sender_id,
            "agent_sender_name": name(request.sender, request.sender_id), "agent_recipient": request.recipient,
            "agent_recipient_id": request.recipient_agent_id or request.scope.character_pack_id,
            "agent_recipient_name": name(request.recipient, request.recipient_agent_id), "body": request.body,
            "reply_to": request.reply_to, "artifact_handles": [item["handle"] for item in request.artifacts],
            "actor": request.scope.actor_stable_id}}

    def _send_to_subagent(self, request, event, *, only_if_idle=False, separate_turn=False):
        from companion_v01.agent.subagents.model_route import resolve_subagent_route
        from companion_v01.agent.subagents.policy import is_subagent_operator
        scope = request.scope
        bound = self._bound_record(request.recipient_agent_id, scope)["job"]
        activities = getattr(self.engine, "role_activities", None)
        if activities is not None and activities.store.role_activity_for_agent(request.recipient_agent_id, owner=_owner(scope)):
            return {"ok": False, "reason": "activity_background_retired_use_conversation", "message_id": request.message_id}
        try:
            preference = self.subagent_jobs.store.get_agent_model_preference(owner=_owner(scope),
                character_pack_id=scope.character_pack_id, channel=scope.channel,
                agent_id=request.recipient_agent_id)
            route = resolve_subagent_route(self.engine, parent_target=scope.parent_target,
                model_override=preference["model_override"])
            if not self.engine.llm.chat_supports_native_tools(execution_target=route.target):
                return {"ok": False, "reason": "subagent_native_tools_unavailable", "message_id": request.message_id}
        except ValueError as exc:
            return {"ok": False, "reason": str(exc), "message_id": request.message_id}
        selection = scope.capability_selection
        if selection is None:
            selection = self.engine._resolve_capability_selection(
                client_context=self.engine._resolve_client_protocol_context({"client_mode": scope.channel}),
                profile_user_id=scope.profile_user_id, session_id=scope.session_id, intent_text=request.body,
                authorization_profile_user_id=scope.authorization_profile_user_id or scope.actor_profile_user_id,
                character_pack_id=scope.character_pack_id)
        allowed = set(selection.tool_names)
        if selection.execution_allowlist is not None:
            allowed.intersection_update(selection.execution_allowlist)
        metadata = {**route.metadata(), "client_mode": scope.channel, "character_pack_id": scope.character_pack_id,
            "model_role": route.target.role, "actor_stable_id": scope.actor_stable_id,
            "actor_profile_user_id": scope.actor_profile_user_id,
            "authorization_profile_user_id": scope.authorization_profile_user_id or scope.actor_profile_user_id}
        delivery = dict(request.reply_delivery) or self.bound_delivery(bound)
        head = self.subagent_jobs.store.subagent_run_head(bound.job_id) or bound
        directory = self.subagent_jobs.bound_working_directory(head)
        binding = self.subagent_jobs.store.rebind_subagent_project_state(request.recipient_agent_id, owner=_owner(scope))
        next_directory = binding.get("working_directory", directory)
        projects = self.engine._get_project_workspace_service()
        if projects is not None:
            project_scope = projects.scope_for(profile_user_id=scope.profile_user_id, session_id=scope.session_id,
                client_mode=scope.channel, actor_stable_id=scope.actor_stable_id,
                actor_profile_user_id=scope.actor_profile_user_id, working_agent=True).for_agent(request.recipient_agent_id)
            selected = projects.current(scope=project_scope)
            if selected is not None:
                next_directory = selected["working_directory"]
        if head.status not in {"queued", "running", "paused"}:
            directory = next_directory
        conversation_ref = scope.conversation_ref or bound.delivery_target
        result = self.subagent_jobs.submit(owner=_owner(scope), task=request.body,
            label=bound.payload.get("label", ""), working_directory=directory, next_working_directory=next_directory,
            allowed_tools=tuple(sorted(allowed)), model=route.target.model, reasoning_effort=route.reasoning_effort,
            execution_context=metadata, conversation_ref=conversation_ref,
            character_pack_id=scope.character_pack_id, channel=scope.channel, turn_id=request.turn_id,
            agent_id=request.recipient_agent_id, message_id=request.message_id, sender_kind=request.sender,
            sender_id=request.sender_id, reply_to=request.reply_to, reply_delivery=delivery, origin="dialogue",
            artifacts=request.artifacts, input_record={**dict(request.input_record), "_agent_event": event},
            allow_other_actor=is_subagent_operator(self.engine, channel=scope.channel, actor_id=scope.actor_stable_id),
            idempotency_key="agent-message:" + request.message_id, only_if_idle=only_if_idle, separate_turn=separate_turn)
        self._index_accepted(request, event, result, conversation_ref=conversation_ref,
            source_job_id=result.get("job_id", ""))
        return {**result, "message_id": request.message_id, "agent_id": request.recipient_agent_id}

    def bound_delivery(self, job):
        saved = job.payload.get("reply_delivery")
        if saved:
            return dict(saved)
        router = self._turn_requests
        if router is None:
            return {}
        resolved = router.resolve_reference(job.delivery_target)
        if resolved["channel"] != "qq":
            return {"channel": resolved["channel"], "context": dict(resolved)}
        group = resolved["kind"] == "group"
        target = int(resolved["recipient"].split(":", 1)[1])
        return {"channel": "qq", "context": {"is_group": group, "target_id": target,
            "group_id": target if group else 0, "user_id": 0 if group else target,
            "session_id": job.owner.session_id, "profile_user_id": job.owner.profile_user_id,
            "character_pack_id": job.character_pack_id}}

    def _send_to_parent(self, request, event):
        bound = self._bound_record(request.sender_id, request.scope) if request.sender == "subagent" else None
        if bound is None:
            return {"ok": False, "reason": "agent_message_binding_unavailable"}
        admitted = self.subagent_jobs.store.register_subagent_question(request.sender_id, owner=_owner(request.scope),
            run_id=request.scope.run_id, message=event["data"])
        if not admitted.get("ok"):
            return admitted
        conversation_ref = request.scope.conversation_ref or bound["job"].delivery_target
        intent = HostJobTurnIntent(message=request.body, data=event["data"], source=event["source"],
            event_type=event["event_type"], conversation_ref=conversation_ref,
            trace_id=request.message_id, idempotency_key="agent-message:" + request.message_id,
            memory_mode="timeline")
        result = self.submit_host_turn(intent)
        if result is None or not result.ok:
            # A failed queue admission must not remain eligible for live-turn
            # collection. An already recorded input won that race honestly.
            if self.parent_message_recorded(request.message_id, owner=_owner(request.scope)):
                receipt = {"ok": True, "status": "accepted", "message_id": request.message_id, "in_history": True}
                self._index_accepted(request, event, receipt, conversation_ref=conversation_ref,
                    source_job_id=admitted.get("job_id", ""), duplicate=admitted.get("duplicate", False))
                return receipt
            self.subagent_jobs.store.settle_subagent_question(request.message_id, owner=_owner(request.scope),
                agent_id=request.sender_id, status="rejected",
                reason=result.reason if result else "agent_message_parent_loop_unavailable")
            return {"ok": False, "status": "failed", "reason": result.reason if result else "agent_message_parent_loop_unavailable",
                    "message_id": request.message_id}
        receipt = {"ok": True, "status": "accepted", "message_id": request.message_id, "item_id": result.item_id,
                   "queue_status": result.status}
        self._index_accepted(request, event, receipt, conversation_ref=conversation_ref,
            source_job_id=admitted.get("job_id", ""), duplicate=admitted.get("duplicate", False))
        return receipt

    def pending_parent_messages(self, scope):
        return self.subagent_jobs.store.pending_subagent_questions(owner=_owner(scope),
            character_pack_id=scope.character_pack_id, channel=scope.channel)

    def parent_message_recorded(self, message_id, *, owner):
        found = self.subagent_jobs.store.subagent_question_record(message_id, owner=owner)
        return bool(found and found["question"].get("status") == "recorded")

    def record_parent_message(self, message_id, *, owner):
        found = self.subagent_jobs.store.subagent_question_record(message_id, owner=owner)
        if found:
            return self.subagent_jobs.store.settle_subagent_question(message_id, owner=owner,
                agent_id=found["job"].payload["child_session_id"], status="recorded")
        return {"ok": False, "reason": "agent_message_not_found"}

    def _share_memory(self, request, event):
        target = {"profile_user_id": request.scope.profile_user_id, "session_id": request.scope.session_id,
                  "character_pack_id": request.scope.character_pack_id}
        if request.recipient == "subagent":
            target = {"profile_user_id": request.recipient_agent_id, "session_id": request.recipient_agent_id, "character_pack_id": ""}
        result = self.engine.record_plugin_timeline_event({"source_id": "agent-message:" + request.message_id,
            "event": {"event_type": "agent.message.shared", "source": event["source"], "fields": event["data"]},
            "timestamp": int(time.time()), "user_id": target["session_id"], "real_user_id": target["profile_user_id"],
            "character_pack_id": target["character_pack_id"]})
        return {"ok": bool(result.get("ok")), "status": "recorded" if result.get("ok") else "failed",
                "reason": str(result.get("reason") or ""), "message_id": request.message_id, "read": False}

    def read(self, *, message_id, scope, agent_id=""):
        owner = _owner(scope)
        outgoing = self.subagent_jobs.store.subagent_question_record(message_id, owner=owner)
        incoming = self.subagent_jobs.store.subagent_message_record(message_id, owner=owner)
        found = outgoing or incoming
        if not found or self._bound_record(found["job"].payload["child_session_id"], scope) is None:
            return {"ok": False, "reason": "agent_message_not_found", "message_id": message_id}
        receipt = {"ok": True, "accepted": not outgoing or outgoing["question"]["status"] != "rejected",
                   "direction": "to_parent" if outgoing else "to_subagent",
                   "agent_id": found["job"].payload["child_session_id"],
                   "message_id": message_id, "job_id": found["job"].job_id,
                   "status": found["job"].status, "reply": {"status": "not_received", "text": ""}}
        receipt["in_history"] = outgoing["question"].get("status") == "recorded" if outgoing else bool(incoming["message"].get("consumed"))
        replies = self.subagent_jobs.store.agent_message_replies(message_id, owner=owner,
            character_pack_id=scope.character_pack_id, channel=scope.channel)
        if replies:
            receipt["reply"] = {"status": "received", "messages": replies, "text": replies[-1].get("body", "")}
        return receipt

    def submit_host_turn(self, intent):
        """Admit a host-owned input on the bound channel loop, without joining its turn."""
        with self._lock:
            router, loop = self._turn_requests, self._loop
        if router is None or loop is None or loop.is_closed():
            return None
        try:
            future = Context().run(asyncio.run_coroutine_threadsafe, router.submit(intent), loop)
            return future.result(timeout=60)
        except AdmissionTimeout:
            # The independently scheduled queue admission is still alive. Its
            # durable input also remains available at the parent's safe boundary.
            return HostTurnResult(True, "admitting", "agent_message_queue_admission_pending")
        except Exception as exc:
            logger.warning("Agent message admission failed: %s", type(exc).__name__)
            return HostTurnResult(False, "failed", "agent_message_parent_" + type(exc).__name__)


def _owner(scope):
    from companion_v01.jobs.contracts import HostJobOwner
    return HostJobOwner(scope.profile_user_id, scope.session_id)
