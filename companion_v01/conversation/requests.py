"""Shared turn request receipts over the existing channel/session queue."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import hashlib
import json
import threading
import uuid

from akane_plugin.turns import TurnReceipt

from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from .intents import HostTurnIntent, HostTurnResult, HostTurnError, normalize_turn_intent


_current_request = ContextVar("plugin_model_turn_request", default=None)
_TERMINAL = frozenset({"completed", "failed", "cancelled", "rejected"})


@dataclass
class _TurnRequest:
    intent: HostTurnIntent
    resolved: dict
    generation_id: str
    live: object
    epoch: int
    origin_request_id: str = ""
    observations: dict = field(default_factory=dict)
    stale: str = "latest"
    coalesce_key: str | None = None
    status: str = "admitting"
    reason: str = ""
    model_status: str = "not_started"
    delivery_status: str = "not_sent"
    cancel_requested: bool = False
    actual_versions: dict = field(default_factory=dict)
    item_id: str = ""
    turn_token: str = ""
    admission_task: asyncio.Task | None = None
    origin_delivery_ids: set[str] = field(default_factory=set)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.get_running_loop)
    grant_key: str = ""
    inbound_turn_id: str = ""

    def snapshot(self):
        return TurnReceipt(self.intent.request_id, self.status, self.status in _TERMINAL,
                           self.reason, self.model_status, self.delivery_status,
                           self.cancel_requested, dict(self.actual_versions))

    @property
    def context_key(self):
        return (self.resolved["profile"], self.resolved["session"], self.resolved["character"])


@dataclass
class _InboundTurn:
    """An existing channel admission to which a plugin can attach its intent.

    The channel remains the sole owner of execution and settlement. This object
    cannot start a model or send a reply; it only links plugin receipts to that
    already accepted input, avoiding a second queued reply for the same input.
    """

    context: tuple[str, str, str]
    epoch: int
    request_ids: list[str] = field(default_factory=list)
    accepting: bool = True
    required: bool = False
    lease: int = 0
    execution_token: str = ""
    steer_source_id: str = ""
    steer_status: str = ""
    steer_accepted: bool = False


class HostTurnRequests:
    """Link channel admissions, host requests and their real completion receipts."""

    @property
    def accepting_requests(self):
        return self._queue is not None and not self._closing

    def __init__(self, resolver):
        if not callable(resolver):
            raise TypeError("invalid_conversation_reference_resolver")
        self._resolver = resolver
        self._handlers = {}
        self._queue = None
        self._coordinator = None
        self.observations = None
        self._records = OrderedDict()
        self._inbounds = {}
        self._lock = threading.RLock()
        self._closing = False
        self._tasks = set()

    def bind_runtime(self, queue, coordinator):
        if not isinstance(queue, DurableSessionWorkQueue):
            raise TypeError("durable_session_queue_required")
        self._queue, self._coordinator = queue, coordinator
        coordinator.bind_input_release_listener(self.release_turn_inputs)

    async def release_turn_inputs(self, *, turn_token, steers):
        """Hand unconsumed human inputs back to their original durable queue."""
        source_ids = {item.source_id for item in steers}
        with self._lock:
            for inbound in self._inbounds.values():
                if inbound.execution_token == turn_token and inbound.steer_source_id in source_ids:
                    inbound.execution_token = inbound.steer_source_id = inbound.steer_status = ""
                    inbound.steer_accepted = False
        for item in steers:
            if item.receipt_item_id and item.receipt_claim_token:
                result = await self._queue.requeue_claim(item.receipt_item_id,
                    claim_token=item.receipt_claim_token, error="next_model_turn")
                if not result.get("ok"):
                    raise HostTurnError("pending_input_requeue_failed")

    def register_channel(self, channel, handler):
        if not isinstance(channel, str) or not channel.strip() or not callable(handler):
            raise ValueError("invalid_agent_event_channel_handler")
        self._handlers[channel.strip().lower()] = handler

    def open_inbound(self, context, *, required=False):
        """Host-only admission handle; never accepted from plugin JSON."""
        key = uuid.uuid4().hex
        with self._lock:
            self._inbounds[key] = _InboundTurn((context.profile_user_id, context.session_id,
                                              getattr(context, "character_pack_id", "")), self.context_epoch(context), required=required)
        return key

    @contextmanager
    def inbound(self, context, *, inbound_turn_id="", required=False):
        with self._lock:
            existing = self._inbounds.get(inbound_turn_id)
            if existing is not None and existing.context != (context.profile_user_id, context.session_id,
                                                            getattr(context, "character_pack_id", "")):
                raise HostTurnError("agent_turn_context_mismatch")
            if inbound_turn_id and existing is None and required:
                raise HostTurnError("agent_turn_scope_expired")
            key = inbound_turn_id if existing is not None else self.open_inbound(context, required=required)
            lease = self.defer_inbound(key)
        try:
            yield key
        finally:
            self.abandon_inbound(key, lease, reason="inbound_turn_incomplete")

    def defer_inbound(self, key):
        """Transfer cleanup ownership before an existing queue/task can run."""
        with self._lock:
            inbound = self._inbounds.get(key)
            if inbound is None:
                return 0
            inbound.lease += 1
            return inbound.lease

    def abandon_inbound(self, key, lease, *, reason):
        with self._lock:
            inbound = self._inbounds.get(key)
            if inbound and inbound.lease == lease:
                self.finish_inbound(key, model_status="failed", reason=reason)

    def inbound_required(self, key):
        with self._lock:
            inbound = self._inbounds.get(key)
            return bool(inbound and inbound.required)

    def inbound_requested(self, key):
        self.reconcile()
        with self._lock:
            inbound = self._inbounds.get(key)
            return bool(inbound and any(self._records[item].status not in _TERMINAL for item in inbound.request_ids))

    def seal_inbound(self, inbound_turn_id):
        with self._lock:
            inbound = self._inbounds.get(inbound_turn_id)
            if inbound:
                inbound.accepting = False

    def begin_inbound(self, inbound_turn_id, token):
        self.seal_inbound(inbound_turn_id)
        with self._lock:
            inbound = self._inbounds.get(inbound_turn_id)
            if inbound is None:
                return
            inbound.execution_token = token
            for key in inbound.request_ids:
                item = self._records[key]
                if item.status in _TERMINAL:
                    continue
                try:
                    self.begin(key, token)
                except HostTurnError:
                    # A withdrawn plugin does not cancel an independently
                    # addressed user input which shares this normal turn.
                    continue

    def finish_inbound(self, inbound_turn_id, *, model_status, delivery_status="not_sent", reason=""):
        with self._lock:
            original = self._inbounds.get(inbound_turn_id)
            if original is None:
                return
            related = [key for key, value in self._inbounds.items() if key == inbound_turn_id or
                       (original.execution_token and not original.steer_source_id and
                        value.execution_token == original.execution_token)]
            for key in related:
                inbound = self._inbounds.pop(key)
                member_reason = reason
                if inbound.steer_source_id and inbound.steer_status != "applied":
                    member_reason = "agent_turn_steer_not_applied"
                for key in inbound.request_ids:
                    item = self._records[key]
                    if item.status not in _TERMINAL:
                        item_reason = member_reason or ("agent_turn_inbound_not_started"
                            if model_status == "completed" and not item.turn_token else "")
                        self.finish(key, model_status=model_status if item.turn_token else "not_started",
                                    delivery_status=delivery_status if item.turn_token else "not_sent", reason=item_reason)

    @contextmanager
    def processing_inbound(self, inbound_turn_id, token):
        if self.inbound_required(inbound_turn_id) and not self.inbound_requested(inbound_turn_id):
            raise HostTurnError("agent_turn_scope_expired")
        self.begin_inbound(inbound_turn_id, token)
        with self._lock:
            inbound = self._inbounds.get(inbound_turn_id)
        if inbound is None:
            yield
            return
        current = _current_request.set((self, inbound_turn_id, "inbound"))
        try:
            yield
        finally:
            _current_request.reset(current)

    @contextmanager
    def steering(self, inbound_turn_id, token, source_id):
        """Register the source before offer_steer can expose it to the Engine."""
        accepted = False
        with self._lock:
            inbound = self._inbounds.get(inbound_turn_id)
            owner_known = bool(inbound and token and (
                any(value.execution_token == token and not value.steer_source_id and value.context == inbound.context
                    for value in self._inbounds.values()) or
                any(item.turn_token == token and item.context_key == inbound.context and not item.inbound_turn_id
                    for item in self._records.values())))
            if owner_known:
                inbound.execution_token, inbound.steer_source_id, inbound.steer_status = token, source_id, "pending"
        if not owner_known:
            yield None if token and self.inbound_requested(inbound_turn_id) else lambda: None
            return

        def accept():
            nonlocal accepted
            with self._lock:
                accepted = True
                inbound.steer_accepted = True
                self.defer_inbound(inbound_turn_id)
                if inbound.steer_status == "applied":
                    self.begin_inbound(inbound_turn_id, token)
        try:
            yield accept
        finally:
            if not accepted:
                with self._lock:
                    inbound.execution_token = inbound.steer_source_id = inbound.steer_status = ""

    def steering_results(self, *, applied_source_ids, failed_source_ids):
        """Observe actual Engine acceptance; recording counts cannot stand in for IDs."""
        current = _current_request.get()
        if not current or current[0] is not self:
            return
        with self._lock:
            root = self._inbounds.get(current[1]) if len(current) == 3 else None
            item = self._records.get(current[1]) if len(current) == 2 else None
            token = root.execution_token if root else item.turn_token if item else ""
            for key, inbound in tuple(self._inbounds.items()):
                if not token or inbound.execution_token != token or not inbound.steer_source_id:
                    continue
                if inbound.steer_source_id in failed_source_ids:
                    inbound.steer_status = "failed"
                    self.finish_inbound(key, model_status="not_started", reason="agent_turn_steer_not_applied")
                elif inbound.steer_source_id in applied_source_ids:
                    inbound.steer_status = "applied"
                    if inbound.steer_accepted:
                        self.begin_inbound(key, token)

    def resolve_reference(self, reference):
        """Resolve identity through the bound authority and registered channel."""
        try:
            value = self._resolver(reference)
        except Exception:
            value = None
        if not isinstance(value, Mapping) or not value.get("channel"):
            raise HostTurnError("event_context_unresolved")
        if value["channel"] not in self._handlers:
            raise HostTurnError("agent_event_channel_unavailable")
        if not all(value.get(key) for key in ("profile", "session", "character")):
            raise HostTurnError("event_context_unresolved")
        return dict(value)

    def context_epoch(self, context):
        return self._coordinator.stop_epoch(context.profile_user_id, context.session_id) if self._coordinator else 0

    def capture_scope(self, context):
        epoch = self.context_epoch(context)
        token = self._coordinator.active_token(context.profile_user_id, context.session_id) if self._coordinator else ""
        with self._lock:
            parent = next((key for key, item in self._records.items()
                           if token and item.turn_token == token and not item.inbound_turn_id), "")
        return epoch, parent

    def _live(self, item):
        if self._closing or not item.live():
            return False
        if self._coordinator and self._coordinator.stop_epoch(*item.context_key[:2]) != item.epoch:
            return False
        if item.origin_request_id:
            parent = self._records.get(item.origin_request_id)
            if parent is None or parent.cancel_requested or parent.status in {"cancelled", "rejected", "failed"}:
                return False
        return True


    async def _dispatch(self, intent, resolved):
        handler = self._handlers.get(resolved["channel"])
        if handler is None:
            return HostTurnResult(False, "host_unavailable", "agent_event_channel_unavailable")
        try:
            result = await handler(intent, resolved)
        except asyncio.CancelledError:
            raise
        except Exception:
            return HostTurnResult(False, "failed", "agent_event_channel_failed")
        return result if isinstance(result, HostTurnResult) else HostTurnResult(False, "failed", "invalid_agent_event_result")

    async def submit(self, request):
        """Trusted host entry for host-owned turns (for example Job completions)."""
        try:
            intent = normalize_turn_intent(request)
            return await self._dispatch(intent, self.resolve_reference(intent.conversation_ref))
        except HostTurnError as exc:
            return HostTurnResult(False, "rejected", exc.reason)

    async def admit(self, intent, resolved, *, generation_id, live, epoch, origin_request_id="",
                     observations=None, stale="latest", coalesce_key=None, origin_delivery_id="", grant_key="", inbound_turn_id=""):
        """Register a validated intent and link it to the existing channel queue."""
        item = _TurnRequest(intent, resolved, generation_id, live, epoch, origin_request_id,
                            dict(observations or {}), stale, coalesce_key)
        item.grant_key = grant_key
        with self._lock:
            if inbound_turn_id:
                inbound = self._inbounds.get(inbound_turn_id)
                if inbound is None or not inbound.accepting or inbound.context != item.context_key:
                    return TurnReceipt("", "rejected", True, "agent_turn_inbound_expired")
                item.inbound_turn_id = inbound_turn_id
                item.epoch = inbound.epoch
            if not self._live(item):
                return TurnReceipt("", "rejected", True, "agent_turn_scope_expired")
            if item.intent is intent and coalesce_key is not None:
                for previous in self._records.values():
                    if (previous.status == "queued" and self._live(previous) and
                            previous.grant_key == grant_key and previous.origin_request_id == origin_request_id and
                            (previous.intent.source, previous.generation_id, previous.context_key, previous.coalesce_key) ==
                            (intent.source, generation_id, item.context_key, coalesce_key)):
                        previous.intent = replace(intent, request_id=previous.intent.request_id)
                        previous.observations, previous.stale = dict(observations or {}), stale
                        if origin_delivery_id:
                            previous.origin_delivery_ids.add(origin_delivery_id)
                        return replace(previous.snapshot(), status="merged")
            if origin_delivery_id:
                item.origin_delivery_ids.add(origin_delivery_id)
            if item.intent is intent:
                intent = replace(intent, request_id=uuid.uuid4().hex)
                item.intent = intent
                self._records[intent.request_id] = item
                item.admission_task = asyncio.create_task(self._dispatch_admission(item), name="plugin-turn-admission")
                self._tasks.add(item.admission_task)
                item.admission_task.add_done_callback(lambda task, request_id=intent.request_id: self._admission_done(task, request_id))
        try:
            await asyncio.shield(item.admission_task)
        except asyncio.CancelledError:
            self._cancel(item, "agent_turn_admission_cancelled")
            raise
        with self._lock:
            self._prune()
            return item.snapshot()

    def _admission_done(self, task, request_id):
        self._tasks.discard(task)
        if task.cancelled():
            with self._lock:
                item = self._records.get(request_id)
                if item:
                    self._cancel(item, "agent_turn_admission_cancelled")
        elif (exc := task.exception()) is not None:
            self.fail(request_id, exc)

    @staticmethod
    def _fingerprint(intent):
        data = [intent.source, intent.event_type, intent.data, intent.message, intent.model_context]
        return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    async def _dispatch_admission(self, item):
        with self._lock:
            if not self._live(item):
                self._cancel(item, "agent_turn_scope_expired")
            if item.status in _TERMINAL:
                return
            if item.inbound_turn_id:
                inbound = self._inbounds.get(item.inbound_turn_id)
                if inbound is None or not inbound.accepting:
                    item.status, item.reason = "rejected", "agent_turn_inbound_expired"
                    self._signal(item)
                    return
                inbound.request_ids.append(item.intent.request_id)
                item.status, item.delivery_status = "merged", "not_sent"
                return
        result = await self._dispatch(item.intent, item.resolved)
        with self._lock:
            item.item_id = result.item_id
            if item.status in _TERMINAL:
                return
            if not result.ok:
                item.status, item.reason = "rejected", result.reason or "agent_turn_queue_failed"
            elif result.status == "completed":
                item.status, item.model_status, item.delivery_status = "completed", "completed", result.delivery_status
            elif item.status == "admitting":
                item.status, item.delivery_status = "queued", result.delivery_status or "queued"
            if not self._live(item):
                self._cancel(item, "agent_turn_scope_expired")
            self._signal(item)

    @staticmethod
    def _signal(item):
        if item.status in _TERMINAL:
            item.loop.call_soon_threadsafe(item.done.set)

    async def wait_request(self, request_id, *, delivery):
        self.reconcile()
        with self._lock:
            item = self._records.get(request_id) if isinstance(request_id, str) else None
            if (item is None or delivery.delivery_id not in item.origin_delivery_ids or
                    item.intent.source != delivery.registration.plugin_id or
                    item.generation_id != delivery.registration.generation_id):
                return TurnReceipt("", "rejected", True, "agent_turn_link_invalid")
        await item.done.wait()
        with self._lock:
            return item.snapshot()

    def release_delivery(self, delivery_id, *, cancel=False):
        with self._lock:
            for item in self._records.values():
                if delivery_id in item.origin_delivery_ids:
                    if cancel:
                        self._cancel(item, "event_parent_cancelled")
                    item.origin_delivery_ids.discard(delivery_id)

    def cancel_delivery(self, delivery_id):
        with self._lock:
            for item in self._records.values():
                if delivery_id in item.origin_delivery_ids:
                    self._cancel(item, "event_parent_cancelled")

    def _cancel(self, item, reason):
        with self._lock:
            if item.status in _TERMINAL:
                return
            item.cancel_requested = True
            item.reason = reason
            item.status = "cancelling" if item.model_status == "running" and not item.inbound_turn_id else "cancelled"
            if item.inbound_turn_id and item.model_status == "running":
                # The human input still owns execution. Withdrawal detaches
                # this receipt; it cannot truthfully claim that model stopped.
                item.model_status = "detached"
            if item.turn_token and self._coordinator and not item.inbound_turn_id:
                self._coordinator.request_stop_token(item.turn_token)
            self._signal(item)

    def reconcile(self):
        with self._lock:
            for item in tuple(self._records.values()):
                if item.status not in _TERMINAL and not self._live(item):
                    self._cancel(item, "agent_turn_scope_expired")

    def receipt(self, request_id, *, invocation, cancel=False):
        self.reconcile()
        with self._lock:
            item = self._records.get(request_id) if isinstance(request_id, str) else None
            if item is None:
                return TurnReceipt("", "rejected", True, "agent_turn_not_found")
            context = invocation.context
            if (item.intent.source != invocation.plugin_id or item.generation_id != invocation.generation_id or item.context_key !=
                    (context.profile_user_id, context.session_id, getattr(context, "character_pack_id", ""))):
                return TurnReceipt("", "rejected", True, "agent_turn_access_denied")
            if cancel:
                self._cancel(item, "agent_turn_cancel_requested")
            return item.snapshot()

    def require_pending(self, request_id):
        if not request_id:
            return
        self.reconcile()
        with self._lock:
            item = self._records.get(request_id)
            if item is None:
                raise HostTurnError("agent_turn_scope_expired")
            if item.status in _TERMINAL or item.cancel_requested:
                raise HostTurnError(item.reason or "agent_turn_already_settled")

    def begin(self, request_id, token):
        self.require_pending(request_id)
        with self._lock:
            item = self._records[request_id]
            self._decision_context(item)
            item.status, item.model_status, item.turn_token = "running", "running", token
            return item.intent

    @contextmanager
    def processing(self, request_id):
        token = _current_request.set((self, request_id))
        try:
            yield
        finally:
            _current_request.reset(token)

    def _decision_context(self, item):
        if not self._live(item) or item.cancel_requested:
            self._cancel(item, "agent_turn_scope_expired")
            raise HostTurnError(item.reason)
        if self.observations is None:
            return ""
        text, all_versions = self.observations.decision_snapshots(profile_user_id=item.resolved["profile"],
            session_id=item.resolved["session"], character_pack_id=item.resolved["character"])
        versions = all_versions.get(item.intent.source, {})
        missing = any(key not in versions for key in item.observations)
        stale = any(versions.get(key) != version for key, version in item.observations.items())
        if missing or (stale and item.stale == "reject"):
            item.status, item.reason = "rejected", "observation_unavailable" if missing else "observation_version_stale"
            item.model_status = "not_started"
            self._signal(item)
            raise HostTurnError(item.reason)
        item.actual_versions = {key: versions[key] for key in item.observations}
        self._update_inbound_versions(item.turn_token, all_versions)
        return text

    def _update_inbound_versions(self, token, versions):
        for inbound in self._inbounds.values():
            if not token or inbound.execution_token != token:
                continue
            for key in inbound.request_ids:
                item = self._records[key]
                if item.status == "running":
                    available = versions.get(item.intent.source, {})
                    item.actual_versions = {name: available[name] for name in item.observations if name in available}

    def prompt_context(self, **context):
        current = _current_request.get()
        if current and current[0] is self:
            with self._lock:
                if len(current) == 3 and current[2] == "inbound":
                    inbound = self._inbounds.get(current[1])
                    if inbound is None:
                        raise HostTurnError("agent_turn_scope_expired")
                    has_participants = any(value.execution_token == inbound.execution_token and
                        any(self._records[key].status not in _TERMINAL for key in value.request_ids)
                        for value in self._inbounds.values())
                    if has_participants and inbound.context != (context["profile_user_id"],
                            context["session_id"], context.get("character_pack_id", "")):
                        raise HostTurnError("agent_turn_context_mismatch")
                    self.reconcile()
                    if self.observations is None:
                        return ""
                    text, versions = self.observations.decision_snapshots(**context)
                    self._update_inbound_versions(inbound.execution_token, versions)
                    return text
                item = self._records.get(current[1])
                if item is None:
                    raise HostTurnError("agent_turn_scope_expired")
                if item.context_key != (context["profile_user_id"], context["session_id"], context.get("character_pack_id", "")):
                    raise HostTurnError("agent_turn_context_mismatch")
                return self._decision_context(item)
        return self.observations.prompt_context(**context) if self.observations else ""

    def finish(self, request_id, *, model_status, delivery_status="not_sent", reason=""):
        with self._lock:
            item = self._records.get(request_id)
            if item is None:
                return
            if not item.inbound_turn_id and item.turn_token:
                for key, inbound in tuple(self._inbounds.items()):
                    if inbound.execution_token == item.turn_token:
                        self.finish_inbound(key, model_status=model_status, delivery_status=delivery_status, reason=reason)
            item.model_status, item.delivery_status = model_status, delivery_status
            if item.status in {"rejected", "cancelled"}:
                return
            if model_status == "stopped":
                item.status = "cancelled"
                item.reason = reason or item.reason or "user_stopped"
            elif reason:
                item.status, item.reason = "failed", reason
            else:
                item.status, item.reason = "completed", ""
            self._signal(item)

    def fail(self, request_id, exc):
        with self._lock:
            item = self._records.get(request_id)
            if item is None or item.status in _TERMINAL:
                return
            if item.cancel_requested:
                item.status = "cancelled"
                item.model_status = "stopped" if item.model_status == "running" else item.model_status
            else:
                item.status, item.reason = "failed", getattr(exc, "reason", "agent_turn_failed")
                if item.model_status == "running":
                    item.model_status = "failed"
            self._signal(item)

    def request_shutdown(self):
        self._closing = True
        self.reconcile()

    async def aclose(self):
        self.request_shutdown()
        if self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    def _prune(self):
        pinned = {item.origin_request_id for item in self._records.values() if item.status not in _TERMINAL}
        pinned.update(key for inbound in self._inbounds.values() for key in inbound.request_ids)
        for key in tuple(self._records):
            if len(self._records) <= 1000:
                break
            if self._records[key].status in _TERMINAL and key not in pinned and not self._records[key].origin_delivery_ids:
                self._records.pop(key)
