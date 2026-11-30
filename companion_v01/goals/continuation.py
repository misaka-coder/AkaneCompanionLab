"""Process-local goal grants and one-shot admissions to the original turn queues.

Persisted active goals are NOT execution grants. No model loop or timer lives here.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import threading
import uuid
from dataclasses import dataclass, field

from .service import TERMINAL_STATUSES, _scope
from ..conversation.queues.contracts import RetryableSessionWorkError
from ..tools.protocol.references import object_reference

logger = logging.getLogger("akane.goals")
CONTINUATION_KIND = "goal_continuation"
CONTINUATION_SOURCE = "host.goals"
CONTINUATION_MESSAGE = "继续当前尚未结束的工作目标；依据最新目标、实际工具和任务回执决定下一步。需要等待或停止时明确暂停/阻塞目标，不把本事件当作人类新请求。"


def envelope_from_payload(payload):
    if "_goal_continuation" in payload:
        return payload["_goal_continuation"]
    event = payload.get("plugin_external_event") or {}
    if event.get("source") == CONTINUATION_SOURCE and event.get("event_type") == "goal.continue":
        return (event.get("data") or {}).get("continuation")
    return payload.get("_goal_continuation")


def scope_key(coords):
    scope = _scope(**coords)
    return tuple(scope[name] for name in ("profile_user_id", "session_id", "character_pack_id"))


@dataclass
class _Grant:
    coordinates: dict
    goal_id: str
    actor: str
    mode: str
    reference: str
    authority: dict
    agent_scope: object = None
    generation: str = field(default_factory=lambda: uuid.uuid4().hex)
    pending: bool = False
    nonce: str = ""
    reason: str = "armed"
    turn_token: str = ""
    run_id: str = ""


class GoalContinuationService:
    """Shared lifecycle rule; channel and working-Agent adapters own execution."""

    def __init__(self, *, goal_service, coordinator=None):
        self.goal_service = goal_service
        self.coordinator = None
        self.queue = None
        self.turn_requests = None
        self.engine = None
        self._boot = uuid.uuid4().hex
        self._lock = threading.RLock()
        self._grants = {}
        self._outcomes = {}
        self._reasons = {}
        if coordinator is not None:
            self.bind_runtime(coordinator=coordinator)

    def bind_runtime(self, *, coordinator, queue=None, turn_requests=None, engine=None):
        self.coordinator = coordinator
        if queue is not None:
            self.queue = queue
            queue.bind_idle_listener(self.on_queue_idle)
            queue.bind_error_listener(self._queue_error)
        if turn_requests is not None:
            self.turn_requests = turn_requests
        if engine is not None:
            self.engine = engine
        coordinator.bind_activation_listener(self._on_stop)
        coordinator.bind_after_turn_listener(self._after_hold)

    def execution_state(self, **coordinates):
        key = scope_key(coordinates)
        with self._lock:
            grant = self._grants.get(key)
            return {"available": self.coordinator is not None and (self.queue is not None or self.engine is not None),
                    "armed": grant is not None, "status": "queued" if grant and grant.nonce else
                    "armed" if grant else "disarmed", "reason": grant.reason if grant else self._reasons.get(key, "not_armed")}

    def arm(self, *, context, goal):
        coordinates = context.memory_coordinates
        key = scope_key(coordinates)
        with self._lock:
            starting_grant = self._grants.get(key)
        mode = str(getattr(context.client_mode, "value", context.client_mode) or "")
        request = context.request_context
        actor = str(request.get("actor_stable_id") or "")
        # No synthesized master/desktop identity: authorization is bound at ingress.
        scope = context.agent_session
        reference = scope.conversation_ref if scope is not None else str(
            request.get("_memory_desktop_ref") or request.get("_memory_qq_ref") or "")
        if (goal.get("status") != "active" or not actor or not reference
                or mode not in {"desktop_pet", "qq_text"} or self.coordinator is None
                or (scope is None and (self.queue is None or self.turn_requests is None))
                or (scope is not None and self.engine is None)):
            return {**self.execution_state(**coordinates), "reason": "continuation_port_unavailable"}
        control = (scope.agent_id, scope.agent_id) if scope is not None else (key[0], key[1])
        active_token = self.coordinator.active_token(*control)
        if context.result_consumer == "model":
            issued_token = str(request.get("_turn_control_id") or "")
            if (not active_token or issued_token != active_token
                    or not self.coordinator.activation_allowed(issued_token, actor_id=actor)):
                return {**self.execution_state(**coordinates), "reason": "activation_revoked"}
        authority = {name: copy.deepcopy(request[name]) for name in (
            "actor_stable_id", "actor_profile_user_id", "authorization_profile_user_id", "group_id", "user_qq") if name in request}
        grant = _Grant(dict(coordinates), goal["goal_id"], actor, mode, reference, authority, scope)
        grant.turn_token = active_token if context.result_consumer == "model" else (
            starting_grant.turn_token if starting_grant is not None
            and starting_grant.goal_id == goal["goal_id"] and starting_grant.turn_token == active_token else "")
        grant.run_id = scope.run_id if scope is not None else ""
        current = self.goal_service.get(goal["goal_id"], **coordinates)
        if not current or current["status"] != "active" or current["revision"] != goal["revision"]:
            return {**self.execution_state(**coordinates), "reason": "goal_changed"}
        with self._lock:
            if self._grants.get(key) is not starting_grant:
                return {**self.execution_state(**coordinates), "reason": "activation_changed"}
            # A successful update during the same authorized run keeps its issued
            # envelope valid; stop/rearm always makes a fresh generation.
            prior = self._grants.get(key)
            if prior and prior.actor == actor and prior.goal_id == goal["goal_id"]:
                grant.generation, grant.nonce, grant.pending = prior.generation, prior.nonce, prior.pending
            self._grants[key] = grant
            self._reasons.pop(key, None)
        if context.result_consumer == "model" and not self.coordinator.activation_allowed(grant.turn_token, actor_id=actor):
            self._retire(grant, "activation_revoked")
        return self.execution_state(**coordinates)

    def capture_recovery_authority(self, *, agent_id: str) -> dict:
        """Capture a safe comparison reference, never an execution grant.

        Empty means no unfinished goal. A goal without a live matching grant has
        empty generation/actor, and cannot be recovered by manually continuing.
        """
        coordinates = _scope(profile_user_id=agent_id, session_id=agent_id)
        with self._lock:
            current = self.goal_service.get_current(**coordinates)
            if current is None or current["status"] in TERMINAL_STATUSES:
                return {}
            grant = self._grants.get(scope_key(coordinates))
            matching = grant is not None and grant.goal_id == current["goal_id"]
            return {"goal_id": current["goal_id"], "revision": current["revision"],
                    "generation": grant.generation if matching else "",
                    "actor": grant.actor if matching else "", "coordinates": coordinates}

    def validate_recovery_authority(self, *, agent_id: str, reference: dict) -> bool:
        """Recheck SQL state and the *original* process-local grant; do not arm.

        A no-goal reference is not_required only without an unfinished goal.
        Every nonempty reference must match the exact live active revision.
        """
        if not isinstance(reference, dict):
            return False
        try:
            coordinates = _scope(profile_user_id=agent_id, session_id=agent_id)
        except ValueError:
            return False
        with self._lock:
            current = self.goal_service.get_current(**coordinates)
            if not reference:
                return current is None or current["status"] in TERMINAL_STATUSES
            if (set(reference) != {"goal_id", "revision", "generation", "actor", "coordinates"}
                    or reference["coordinates"] != coordinates
                    or type(reference["revision"]) is not int or reference["revision"] < 1
                    or current is None or current["status"] != "active"
                    or current["goal_id"] != reference["goal_id"]
                    or current["revision"] != reference["revision"]):
                return False
            grant = self._grants.get(scope_key(coordinates))
            return bool(grant is not None and grant.agent_scope is not None
                        and grant.agent_scope.agent_id == agent_id
                        and grant.goal_id == reference["goal_id"]
                        and grant.generation == reference["generation"]
                        and grant.actor == reference["actor"])

    def _retire(self, grant, reason):
        key = scope_key(grant.coordinates)
        with self._lock:
            if self._grants.get(key) is grant:
                self._grants.pop(key, None)
                self._reasons[key] = reason

    def disarm(self, *, reason="user_stop", **coordinates):
        key = scope_key(coordinates)
        with self._lock:
            self._grants.pop(key, None)
            self._reasons[key] = reason
        return {"ok": True, **self.execution_state(**coordinates)}

    async def request_progress(self, **coordinates):
        with self._lock:
            grant = self._grants.get(scope_key(coordinates))
            if grant is not None:
                grant.pending = True
        if grant is None:
            return
        if grant.agent_scope is not None:
            self.after_agent_job(agent_id=grant.agent_scope.agent_id, succeeded=True)
        else:
            await self.on_queue_idle("\0".join(scope_key(coordinates)[:2]))

    def goal_turn_token(self, goal_id, **coordinates):
        with self._lock:
            grant = self._grants.get(scope_key(coordinates))
        if grant and grant.goal_id == goal_id and grant.turn_token == self.coordinator.active_token(
                coordinates["profile_user_id"], coordinates["session_id"]):
            return grant.turn_token
        return ""

    def _on_stop(self, *, profile_user_id, session_id, turn_token=""):
        actor = self.coordinator.stop_actor(profile_user_id, session_id)
        with self._lock:
            keys = [key for key, grant in self._grants.items()
                    if key[:2] == (profile_user_id, session_id) and (not actor or actor == grant.actor)]
        for key in keys:
            self.disarm(reason="user_stop", **dict(zip(("profile_user_id", "session_id", "character_pack_id"), key)))

    def on_queue_error(self, session_key):
        with self._lock:
            grants = [grant for key, grant in self._grants.items() if "\0".join(key[:2]) == session_key]
        for grant in grants:
            self.disarm(reason="turn_or_delivery_failed", **grant.coordinates)

    def _queue_error(self, key, items, error):
        # The queue also reports deferred work after requeueing its original claim.
        # Keep the same grant/nonce; only a terminal failure revokes execution.
        if isinstance(error, RetryableSessionWorkError):
            return
        self.on_queue_error(key)

    def validate_envelope(self, envelope):
        if not isinstance(envelope, dict) or envelope.get("boot") != self._boot:
            return None
        try:
            key = scope_key(envelope["coordinates"])
        except (ValueError, KeyError, TypeError):
            return None
        with self._lock:
            grant = self._grants.get(key)
            if (grant is None or envelope.get("generation") != grant.generation
                    or envelope.get("nonce") != grant.nonce or not grant.nonce
                    or envelope.get("goal_id") != grant.goal_id):
                return None
            return grant

    def restore_authority(self, payload, envelope):
        """Only an in-memory issued grant can replace a synthetic event actor."""
        grant = self.validate_envelope(envelope)
        if grant is None:
            return False
        payload.update(grant.authority)
        payload.update(actor_stable_id=grant.actor, turn_kind=CONTINUATION_KIND)
        payload["_goal_continuation"] = copy.deepcopy(envelope)
        payload["plugin_external_event"] = {"source": CONTINUATION_SOURCE, "event_type": "goal.continue",
            "data": {"goal_id": object_reference(getattr(self.engine, "job_store", None), kind="goal",
                identifier=grant.goal_id, coordinates=grant.coordinates)}}
        return True

    def before_model(self, payload):
        """Revalidate after the original turn lock, before prepare/memory/model."""
        envelope = envelope_from_payload(payload)
        if envelope is None:
            token = payload.get("_turn_control_id")
            with self._lock:
                grants = list(self._grants.values())
            for grant in grants:
                control = (grant.coordinates["profile_user_id"], grant.coordinates["session_id"])
                if token and self.coordinator.active_token(*control) == token:
                    if payload.get("actor_stable_id") == grant.actor:
                        grant.turn_token = token
                        scope = payload.get("_agent_session_scope")
                        grant.run_id = scope.run_id if scope is not None else ""
                        grant.nonce = ""
                    else:
                        self.disarm(reason="actor_changed", **grant.coordinates)
            return True
        grant = self.validate_envelope(envelope)
        if grant is None:
            return False
        token = payload.get("_turn_control_id")
        control = ((grant.agent_scope.agent_id,) * 2 if grant.agent_scope else
                   (grant.coordinates["profile_user_id"], grant.coordinates["session_id"]))
        if (not token or self.coordinator.active_token(*control) != token
                or payload.get("actor_stable_id") != grant.actor):
            return False
        # A human admitted behind the automatic envelope wins before its first
        # model call. Consume this event, then reconsider at the next real idle.
        human_waiting = grant.agent_scope is None and self.queue and self.queue.pending_count("\0".join(control)) > 1
        with self._lock:
            if self._grants.get(scope_key(grant.coordinates)) is not grant:
                return False
            grant.nonce = ""
            grant.pending = bool(human_waiting)
        if human_waiting:
            return False
        grant.turn_token = token
        scope = payload.get("_agent_session_scope")
        grant.run_id = scope.run_id if scope is not None else ""
        current = self.goal_service.get(grant.goal_id, **grant.coordinates)
        if not current or current["status"] != "active":
            self._retire(grant, "goal_not_active")
            return False
        return True

    def note_outcome(self, payload, output):
        """Record actual run outcome, never schedule while the turn lock is held."""
        token = payload.get("_turn_control_id")
        if not token:
            return
        succeeded = isinstance(output, dict) and bool(output) and output.get("status") != "stopped" and not any(
            output.get(name) for name in ("_transient_final_failure", "_service_failure"))
        if succeeded and (failure := output.get("_memcore_failure")):
            # This receipt describes a MemCore diagnostic, not channel delivery.
            # Only waive it for a real preserved reply, not an empty final.
            speech = output.get("speech")
            succeeded = (isinstance(failure, dict) and failure.get("delivery_status") == "model_reply_preserved"
                         and isinstance(speech, str) and bool(speech.strip()))
        receipt = output.get("_recovery_stage_receipt") if isinstance(output, dict) else None
        waiting = (isinstance(receipt, dict) and receipt.get("ok") is True
                   and type(receipt.get("stage_revision")) is int and receipt["stage_revision"] > 0
                   and output.get("status") != "stopped")
        with self._lock:
            self._outcomes[token] = "waiting" if waiting else "succeeded" if succeeded else "failed"

    async def _after_hold(self, *, profile_user_id, session_id, turn_token, stopped=False, **unused):
        control = (profile_user_id, session_id)
        with self._lock:
            outcome = self._outcomes.pop(turn_token, "failed")
            grants = [grant for key, grant in self._grants.items()
                      if key[:2] == control and grant.turn_token == turn_token]
        for grant in grants:
            if stopped or outcome == "failed":
                self._retire(grant, "turn_stopped" if stopped else "turn_failed")
            elif outcome == "waiting":
                # The durable original Job owns resumption. Preserve, but never
                # reissue, this grant or manufacture a successful goal turn.
                with self._lock:
                    if self._grants.get(scope_key(grant.coordinates)) is grant:
                        grant.pending, grant.nonce = False, ""
            else:
                grant.pending = True
        # Child Jobs must settle their lease and advance human heads first.
        await self.on_queue_idle("\0".join(control))

    async def on_queue_idle(self, session_key):
        try:
            await self._queue_idle(session_key)
        except Exception:
            logger.exception("goal idle admission unavailable")
            self.on_queue_error(session_key)

    async def _queue_idle(self, session_key):
        if self.queue is None or self.queue.has_work(session_key):
            return
        with self._lock:
            grants = [grant for key, grant in self._grants.items()
                      if "\0".join(key[:2]) == session_key and grant.agent_scope is None]
        for grant in grants:
            envelope = self._issue(grant)
            if envelope is None:
                continue
            from ..conversation.intents import HostJobTurnIntent
            intent = HostJobTurnIntent(message=CONTINUATION_MESSAGE,
                data={"continuation": envelope}, source=CONTINUATION_SOURCE, event_type="goal.continue",
                conversation_ref=grant.reference, trace_id=envelope["nonce"],
                idempotency_key="goal:" + envelope["nonce"], turn_kind=CONTINUATION_KIND,
                memory_mode="timeline", requires_queue=True)
            try:
                receipt = await self.turn_requests.submit(intent)
                if not receipt.ok:
                    self._retire(grant, receipt.reason or "continuation_admission_failed")
            except Exception:
                logger.exception("goal continuation admission failed")
                self._retire(grant, "continuation_admission_failed")

    def _issue(self, grant):
        key = scope_key(grant.coordinates)
        control = key[:2]
        if self.coordinator.is_busy(*control):
            return None
        with self._lock:
            if self._grants.get(key) is not grant or not grant.pending or grant.nonce:
                return None
            current = self.goal_service.get(grant.goal_id, **grant.coordinates)
            if not current or current["status"] != "active":
                self.disarm(reason="goal_not_active", **grant.coordinates)
                return None
            grant.nonce = uuid.uuid4().hex
            grant.pending = False
            return {"boot": self._boot, "generation": grant.generation, "nonce": grant.nonce,
                    "goal_id": grant.goal_id, "coordinates": dict(grant.coordinates)}

    def after_agent_job(self, *, agent_id, succeeded, run_id=""):
        try:
            self._after_agent_job(agent_id=agent_id, succeeded=succeeded, run_id=run_id)
        except Exception:
            logger.exception("working goal admission unavailable")
            self.disarm(profile_user_id=agent_id, session_id=agent_id, character_pack_id="",
                        reason="continuation_admission_failed")

    def _after_agent_job(self, *, agent_id, succeeded, run_id=""):
        """Called only after Job settlement and next-head scheduling."""
        key = (agent_id, agent_id, "")
        with self._lock:
            grant = self._grants.get(key)
        if grant is None:
            return
        if run_id and grant.run_id and grant.run_id != run_id:
            return
        if not succeeded:
            self.disarm(reason="agent_run_failed", **grant.coordinates)
            return
        jobs = self.engine.host_subagent_jobs
        from ..jobs.contracts import HostJobOwner
        scope = grant.agent_scope
        owner = HostJobOwner(scope.parent_profile_user_id, scope.parent_session_id)
        # Share submit's lock: no human can sneak between the idle check and
        # admission, and an automatic input never gets appended to a human run.
        with jobs._lock:
            record = jobs.store.subagent_record(agent_id, owner=owner,
                character_pack_id=scope.parent_character_pack_id, channel=grant.mode)
            if record is None or record["deleted"] or record["deleting"]:
                self.disarm(reason="agent_unavailable", **grant.coordinates)
                return
            if jobs.store.subagent_run_head(record["job"].job_id) is not None:
                return
            envelope = self._issue(grant)
            if envelope is None:
                return
            from ..conversation.agent_messages import AgentMessageRequest, AgentMessageScope
            request = AgentMessageRequest(message_id="goal:" + envelope["nonce"], sender="host",
                sender_id=CONTINUATION_SOURCE, recipient="subagent", recipient_agent_id=agent_id,
                body=CONTINUATION_MESSAGE, scope=AgentMessageScope(
                    profile_user_id=owner.profile_user_id, session_id=owner.session_id,
                    character_pack_id=scope.parent_character_pack_id, channel=grant.mode,
                    actor_stable_id=grant.actor, conversation_ref=grant.reference,
                    actor_profile_user_id=grant.authority.get("actor_profile_user_id", ""),
                    authorization_profile_user_id=grant.authority.get("authorization_profile_user_id", "")),
                input_record={"_goal_continuation": envelope})
            try:
                receipt = self.engine.agent_messages.send(request)
                if not receipt.get("ok"):
                    self.disarm(reason=receipt.get("reason") or "continuation_admission_failed", **grant.coordinates)
            except Exception:
                logger.exception("working goal continuation admission failed")
                self.disarm(reason="continuation_admission_failed", **grant.coordinates)
