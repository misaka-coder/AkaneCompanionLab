"""Safe episode policy and private route references for original Agent Jobs.

This module owns no worker, queue, model loop or persistent state. Jobs keeps
its checkpoint and lease authority; generation supplies the request facts.
"""
from __future__ import annotations

import threading
import uuid
from typing import Any
from ...model_runtime.failures import ModelFailure
from ...model_runtime.retry import is_transient_failure

EPISODE_SECONDS = 1800.0
PERSISTENT_DELAYS = (60.0, 120.0, 240.0, 300.0)
COUNTERS = ("actual_requests", "transport_failures", "timeout_failures",
            "timeout_followup_requests", "format_repairs", "compatibility_adjustments")


def recovery_checkpoint(job: Any) -> dict[str, Any]:
    checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
    value = checkpoint.get("agent_model_recovery")
    return dict(value) if isinstance(value, dict) else {}


def recovery_revision(job: Any) -> int:
    value = recovery_checkpoint(job).get("revision")
    return value if type(value) is int and value >= 0 else 0


def eligible_handoff(value: Any) -> bool:
    if not isinstance(value, dict) or value.get("version") not in {1, 2}:
        return False
    failure = value.get("failure")
    if not isinstance(failure, dict):
        return False
    if value["version"] == 2:
        from ...model_runtime.cooldown import valid_cooldown_snapshot
        return (valid_cooldown_snapshot(failure) and value.get("reason") == "service_cooldown"
            and value.get("action") == "finish" and value.get("eligible_for_defer") is True
            and value.get("partial") == {"presented": False, "resumable": False}
            and isinstance(value.get("budget"), dict))
    try:
        transient = is_transient_failure(ModelFailure(**failure))
    except (TypeError, ValueError):
        return False
    return (transient and value.get("action") == "finish" and value.get("eligible_for_defer") is True
            and value.get("reason") in {"budget_exhausted", "timeout_allowance_exhausted", "wait_exceeds_budget"}
            and value.get("partial") == {"presented": False, "resumable": False}
            and isinstance(value.get("failure"), dict) and isinstance(value.get("budget"), dict))


def next_checkpoint(job: Any, facts: dict[str, Any], *, now: float) -> tuple[dict[str, Any], str]:
    """Accumulate facts, never restore a monotonic deadline or reset an episode."""
    handoff = dict(facts.get("handoff") or {})
    if not eligible_handoff(handoff):
        raise ValueError("subagent_recovery_handoff_invalid")
    previous = recovery_checkpoint(job)
    old_episode = dict(previous.get("episode") or {}) if previous.get("stage") != "cleared" else {}
    budget = handoff["budget"]
    episode = {"started_at": float(old_episode.get("started_at", now - max(0.0, float(budget.get("elapsed_s", 0))))),
               "probe_index": int(old_episode.get("probe_index", -1)) + 1}
    for key in COUNTERS:
        episode[key] = max(0, int(old_episode.get(key, 0))) + max(0, int(budget.get(key, 0)))
    # A's Retry-After is an absolute provider-derived wall-clock fact. We never
    # shorten a large valid service delay to the local automatic retry window.
    failure = handoff["failure"]
    retry_seconds = float(failure.get("retry_after_s") or 0.0)
    retry_at = float(failure.get("received_at") or now) + retry_seconds if retry_seconds else 0.0
    delay = PERSISTENT_DELAYS[min(episode["probe_index"], len(PERSISTENT_DELAYS) - 1)]
    due = max(now + delay, retry_at, float(previous.get("retry_after_at") or 0.0))
    if handoff["version"] == 2:
        due = max(due, failure["next_attempt_at"])
    deadline = episode["started_at"] + EPISODE_SECONDS
    manual = ""
    if now < episode["started_at"]:
        manual = "clock_discontinuity"
    elif now >= deadline:
        manual = "episode_exhausted"
    elif due > deadline:
        manual = "retry_after_exceeds_episode"
    anchors = dict(previous.get("anchors") or facts.get("anchors") or {})
    # Keep the original human stimulus forever; the latest turn is evidence of
    # the boundary just closed, not a replacement human message.
    if facts.get("anchors", {}).get("turn_id"):
        anchors["turn_id"] = facts["anchors"]["turn_id"]
    return {"anchors": anchors, "route_ref": str(facts.get("route_ref") or previous.get("route_ref") or ""),
            "project_ref": str(facts.get("project_ref") or previous.get("project_ref") or ""),
            "goal_ref": dict((previous.get("goal_ref") if previous.get("stage") != "cleared" else None)
                             or facts.get("goal_ref") or {}),
            "episode": episode, "handoff": handoff, "retry_after_at": retry_at,
            "next_attempt_at": due}, manual


class RouteReferenceRegistry:
    """Process-local opaque references to actual frozen targets; no secret hash.

    Reboot discards this registry deliberately. A persisted unknown reference
    requires explicit confirmation, never a same-name-client guess.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._routes: dict[str, tuple[Any, tuple[Any, ...]]] = {}
        self._request_snapshots: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _signature(route: Any) -> tuple[Any, ...]:
        target = route.target
        client = target.bundle.client
        # Credentials are compared privately in memory only. Neither this tuple
        # nor its hash is emitted, persisted or included in a model prompt.
        return (target.role, target.model, target.protocol, route.mode, route.thinking_mode,
                route.reasoning_effort, route.max_output_tokens, route.timeout_seconds,
                str(getattr(client, "api_key", "")), str(getattr(client, "base_url", "")))

    def known(self, reference: str) -> bool:
        with self._lock:
            return reference in self._routes

    def request_snapshot(self, reference: str) -> dict[str, Any] | None:
        """Only safe run fields; an unknown/restarted reference is not guessed."""
        with self._lock:
            snapshot = self._request_snapshots.get(reference)
            return ({**snapshot, "execution_context": dict(snapshot["execution_context"])}
                if snapshot is not None else None)

    def capture(self, route: Any, *, expected: str = "", confirm_current: bool = False) -> dict[str, Any]:
        client, signature = route.target.bundle.client, self._signature(route)
        with self._lock:
            if expected and not confirm_current:
                prior = self._routes.get(expected)
                if prior is None:
                    return {"ok": False, "reason": "route_identity_unverifiable"}
                if prior[0] is not client or prior[1] != signature:
                    return {"ok": False, "reason": "model_route_changed"}
                return {"ok": True, "route_ref": expected}
            for reference, prior in self._routes.items():
                if prior[0] is client and prior[1] == signature:
                    return {"ok": True, "route_ref": reference}
            reference = "route_" + uuid.uuid4().hex
            self._routes[reference] = (client, signature)
            self._request_snapshots[reference] = {"model": route.target.model,
                "reasoning_effort": route.reasoning_effort, "execution_context": route.metadata()}
            return {"ok": True, "route_ref": reference}
