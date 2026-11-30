"""Single-host route admission; never sends health checks or owns a task queue.

Effective connection and credential configuration are compared only in private
memory, not hashed, logged, persisted or used as diagnostic labels. A client is
merely a carrier of a registration, never the coordination key.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import random
import math
import re
import threading
import time
import uuid
import weakref

from .failures import ModelFailure
from .retry import is_transient_failure


class RouteScope:
    def __init__(self):
        self.active = True
        self.registrations = weakref.WeakSet()


@dataclass(eq=False, repr=False)
class _Service:
    identity: tuple = field(repr=False)
    scopes: weakref.WeakSet = field(default_factory=weakref.WeakSet, repr=False)
    reference: str = field(default_factory=lambda: uuid.uuid4().hex)


@dataclass(eq=False, repr=False)
class RouteRegistration:
    coordinator: object
    service: _Service
    scope: RouteScope
    client: object = field(repr=False)
    fallback: tuple = field(repr=False)

    def current(self):
        return self.scope.active and _transport_identity(self.client, *self.fallback) == self.service.identity


@dataclass
class _Route:
    reference: str = field(default_factory=lambda: uuid.uuid4().hex)
    generation: int = 0
    failures: int = 0
    level: int = 0
    due: float = 0.0
    probe: object = None
    recovering_until: float = 0.0


@dataclass(frozen=True)
class CooldownFailure(ModelFailure):
    route_ref: str = ""
    route_generation: int = 0
    next_attempt_at: float = 0.0


class RouteAdmissionDeferred(RuntimeError):
    def __init__(self, failure: CooldownFailure):
        super().__init__("service_cooldown")
        self._akane_model_failure = failure


class RouteGenerationChanged(RuntimeError):
    def __init__(self):
        super().__init__("route_generation_changed")
        self._akane_model_failure = ModelFailure("route_generation_changed")


class RoutePermit:
    def __init__(self, coordinator, registration, state):
        self.coordinator, self.registration, self.state = coordinator, registration, state
        self.generation = state.generation
        self.finished = False

    def settle(self, failure=None, *, success=False):
        self.coordinator.settle(self, failure, success=success)


class RouteCooldownCoordinator:
    def __init__(self, *, clock=time.monotonic, wall_clock=time.time, jitter=random.random):
        self.clock, self.wall_clock, self.jitter = clock, wall_clock, jitter
        self._lock = threading.RLock()
        self._services: list[_Service] = []
        self._routes: dict[tuple[str, str], _Route] = {}

    def register(self, client, *, scope, base_url, protocol, credential):
        # base_url is an actual configured transport endpoint, not a display
        # service/role name. Only harmless trailing separators are normalized.
        identity = _transport_identity(client, base_url, protocol, credential)
        with self._lock:
            service = next((item for item in self._services if item.identity == identity
                            and any(owner.active for owner in item.scopes)), None)
            if service is None:
                service = _Service(identity)
                self._services.append(service)
            service.scopes.add(scope)
            registration = RouteRegistration(self, service, scope, client, (base_url, protocol, credential))
            scope.registrations.add(registration)
            client._akane_route_registration = registration
            return registration

    def replace_scope(self, previous, current, registrations, *, preserve_owner=False):
        """Keep frozen requests only for corresponding routes that did not change."""
        with self._lock:
            retained = {}
            unchanged_owner = preserve_owner
            for old, new in registrations:
                if old is None:
                    unchanged_owner = unchanged_owner and new is None
                    continue
                if old.scope is not previous:
                    unchanged_owner = False
                    continue
                unchanged = new is not None and old.service is new.service and old.current()
                unchanged_owner = unchanged_owner and unchanged
                # A chat/vision/summary alias shares one registration. Retain
                # it only when every role that used it keeps the same route.
                retained[old] = retained.get(old, True) and unchanged
            if unchanged_owner:
                # Frozen independent children register on this same owner,
                # beyond the four standard bundles. A capability-only save
                # must preserve those registrations across later saves too.
                for registration in previous.registrations:
                    if registration.current():
                        retained[registration] = True
            for registration, unchanged in retained.items():
                if unchanged:
                    registration.scope = current
                    registration.service.scopes.add(current)
                    current.registrations.add(registration)
                    previous.registrations.discard(registration)
            self.retire(previous)

    def retire(self, scope):
        with self._lock:
            scope.active = False
            for state in self._routes.values():
                if state.probe is not None and state.probe.registration.scope is scope:
                    state.probe = None
                    state.due = max(state.due, self.clock() + .2)
            # Frozen clients can still reference an old registration. Its late
            # result is ignored, and cannot reset a new configuration generation.
            live = {service.reference for service in self._services
                    if any(owner.active for owner in service.scopes)}
            self._services[:] = [item for item in self._services if item.reference in live]
            self._routes = {key: state for key, state in self._routes.items() if key[0] in live}

    def _state(self, registration, model):
        if not registration.current():
            raise RouteGenerationChanged()
        if registration.service.identity[1] == "gemini" and str(model).startswith("models/"):
            model = str(model)[len("models/"):]
        return self._routes.setdefault((registration.service.reference, str(model)), _Route())

    def _deferred(self, state, remaining):
        now = self.wall_clock()
        return CooldownFailure("service_cooldown", received_at=now,
            route_ref=state.reference, route_generation=state.generation,
            next_attempt_at=now + max(.05, remaining))

    def pending(self, registration, model):
        """Read-only queue preflight: does not reserve a probe or count a send."""
        with self._lock:
            state = self._state(registration, model)
            now = self.clock()
            if state.due > now or state.probe is not None:
                return self._deferred(state, max(.2, state.due - now))
            return None

    def acquire(self, registration, model):
        with self._lock:
            state = self._state(registration, model)
            now = self.clock()
            if state.due > now or state.probe is not None:
                raise RouteAdmissionDeferred(self._deferred(state, max(.2, state.due - now)))
            permit = RoutePermit(self, registration, state)
            if state.level:
                # Exactly one REAL pending request probes an open route. No
                # timer callback is allowed to create a model request.
                state.probe = permit
            elif state.recovering_until > now:
                state.due = now + .25 + .5 * self.jitter()
            return permit

    def validate_unsent(self, permit):
        """Last local admission check; never applied to an already sent stream."""
        with self._lock:
            if not permit.registration.current():
                raise RouteGenerationChanged()
            if permit.generation != permit.state.generation:
                raise RouteAdmissionDeferred(self._deferred(permit.state,
                    max(.2, permit.state.due - self.clock())))

    def settle(self, permit, failure=None, *, success=False):
        with self._lock:
            if permit.finished:
                return
            permit.finished = True
            state = permit.state
            probe = state.probe is permit
            if probe:
                state.probe = None
            if not permit.registration.current() or permit.generation != state.generation:
                return
            now = self.clock()
            if success:
                state.failures = 0
                if probe:
                    state.level = 0
                    state.recovering_until = now + 5.0
                    state.due = now + .25 + .5 * self.jitter()
                return
            if is_transient_failure(failure):
                state.failures += 1
                if probe or state.failures >= 3:
                    state.level = min(5, state.level + 1)
                    state.generation += 1
                    delay = min(300.0, 30.0 * 2 ** (state.level - 1))
                    # Valid provider advice is never clipped to the local cap.
                    if failure.retry_after_s is not None:
                        delay = max(delay, max(0., (failure.received_at or self.wall_clock())
                                               + failure.retry_after_s - self.wall_clock()))
                    state.due = now + delay
                    state.probe = None
            elif probe:
                # Revocation, budget and validation are not service failures.
                # Return the reservation, without clearing the service episode.
                state.due = max(state.due, now + .2)


def _transport_identity(client, base_url, protocol, credential):
    # Compare the actual normalized adapter endpoint/credential, not a display
    # service label or the raw pre-normalization configuration URL. Mutation of
    # a frozen client never silently reauthorizes its old registration.
    endpoint = str(getattr(client, "base_url", base_url)).strip().rstrip("/")
    resolved = str(getattr(client, "_akane_protocol", getattr(client, "protocol", protocol))).strip().lower()
    if resolved == "anthropic":
        from services.llm_client import _anthropic_messages_endpoint
        endpoint = _anthropic_messages_endpoint(endpoint)
    elif resolved == "gemini":
        from services.gemini_native_client import _gemini_models_endpoint, GEMINI_API_VERSION
        endpoint = _gemini_models_endpoint(endpoint, api_version=getattr(client, "api_version", GEMINI_API_VERSION))
    return endpoint, resolved, str(getattr(client, "api_key", credential))


_HOST_COORDINATOR = RouteCooldownCoordinator()


def host_route_coordinator():
    return _HOST_COORDINATOR


def retire_runtime(runtime):
    """Injected LLMs without route registrations own no coordinator state."""
    scope = getattr(runtime, "_route_scope", None)
    if isinstance(scope, RouteScope):
        runtime.route_coordinator.retire(scope)


def registration_for(bundle):
    return getattr(getattr(bundle, "client", None), "_akane_route_registration", None)


def pending_route_failure(bundle):
    registration = registration_for(bundle)
    return registration.coordinator.pending(registration, bundle.model) if isinstance(registration, RouteRegistration) else None


def budget_cooldown_failure(budget):
    route = getattr(budget, "route_admission", None)
    if route:
        registration, model = route
        try:
            return registration.coordinator.pending(registration, model)
        except RouteGenerationChanged:
            return None
    return None


def valid_cooldown_snapshot(value):
    """Versioned host-only DTO, not an alternate spelling of a 503 failure."""
    fields = set(ModelFailure.__dataclass_fields__) | {"route_ref", "route_generation", "next_attempt_at"}
    if not isinstance(value, dict) or set(value) != fields or value.get("kind") != "service_cooldown":
        return False
    if not isinstance(value.get("route_ref"), str) or not re.fullmatch(r"[a-f0-9]{32}", value["route_ref"]):
        return False
    if type(value.get("route_generation")) is not int or value["route_generation"] < 1:
        return False
    for name in ("received_at", "next_attempt_at"):
        item = value.get(name)
        if type(item) not in (int, float) or not math.isfinite(item) or item < 0:
            return False
    if value["next_attempt_at"] < value["received_at"]:
        return False
    # No HTTP status, error code, Retry-After, compatibility or timeout evidence
    # can be asserted by a local gate. Timing fields are unknown before start.
    return all(value[name] is None for name in ModelFailure.__dataclass_fields__
               if name not in {"kind", "received_at"})
