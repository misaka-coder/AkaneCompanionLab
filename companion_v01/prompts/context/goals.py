"""Per-generation authoritative goal reconciliation, decoupled from tool results.

Goals are reconciled once per ``(namespace, compaction_generation)`` through the
append-only ``prompt-context:goal:<gen>:<scope>:<seq>`` channel before reading
the MemCore projection:

- **Cross-generation (including after stage-2 compaction)**: re-anchors one
  combined ``status + full body`` snapshot for active/paused/blocked goals;
  terminal goals (``complete`` / ``cancelled``) are not re-anchored.
- **Same generation, body changed**: appends one merged full snapshot.
- **Same generation, status-only change** (e.g. external pause/resume/cancel,
  or closing the anchored goal): appends a compact one-line status delta without
  repeating the goal body.
- **Same generation, unchanged**: writes nothing (preserves KV-Cache).
- **Stage-1 tool-card compaction**: does not advance ``compaction_generation``
  and never folds ``prompt-context:goal:*``, so no redundant re-injection occurs.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from ...tools.protocol.references import object_reference

GOAL_MARKER = "【当前目标快照（非用户发言）】"
GOAL_STATUS_MARKER = "【当前目标状态更新（非用户发言）】"
EPHEMERAL_GOAL_SNAPSHOT_STATE_KEY = "_ephemeral_goal_snapshot"

_GOAL_CONTENT_FIELDS = (
    "objective",
    "completion_criteria",
    "progress",
    "next_step",
    "blocker",
    "checklist",
)
_GOAL_FIELDS = ("goal_id", "revision", "status", *_GOAL_CONTENT_FIELDS)
_TERMINAL_STATUSES = frozenset({"complete", "cancelled"})


@dataclass(frozen=True)
class GoalSnapshotSpec:
    goal_ref: str
    revision: int
    status: str
    content_hash: str
    full_snapshot_text: str
    status_delta_text: str
    unavailable: bool = False


def _unavailable_text() -> str:
    return f"{GOAL_MARKER}\n目标状态读取失败（`goal_state_unavailable`）；勿假定无目标或从摘要恢复旧目标。"


def _render_full_snapshot(public_goal: dict[str, Any]) -> str:
    body = json.dumps(
        {key: public_goal[key] for key in _GOAL_FIELDS},
        ensure_ascii=False,
        sort_keys=True,
    )
    return "\n".join(
        (
            f"{GOAL_MARKER}\n不授权；以后续工具回执与最新输入为准，paused 不可续跑，勾选清单或回复不等于完成：",
            body,
        )
    )


def _render_status_delta(*, goal_ref: str, revision: int, status: str) -> str:
    if status in _TERMINAL_STATUSES:
        detail = "目标已终结，勿当作待办或从摘要重开"
    elif status == "paused":
        detail = "正文未变；不授权，paused 不可续跑，以后续工具回执与最新输入为准"
    else:
        detail = "正文未变；不授权，以后续工具回执与最新输入为准"
    return f"{GOAL_STATUS_MARKER}\n{goal_ref} (rev={revision}): status -> {status}（{detail}）"


def _compute_content_hash(public_goal: dict[str, Any]) -> str:
    canonical = json.dumps(
        {key: public_goal[key] for key in _GOAL_CONTENT_FIELDS},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def resolve_goal_snapshot(engine: Any, request: Any) -> GoalSnapshotSpec | None:
    """Read the current scoped goal and derive its content hash and rendered forms."""
    service = getattr(engine, "goal_service", None)
    if service is None:
        return None  # Optional service boundary; never infer a goal from history.
    try:
        goal = service.get_current(
            profile_user_id=request.profile_user_id,
            session_id=request.session_id,
            character_pack_id=request.character_pack_id,
        )
        if goal is None:
            return None
        if not isinstance(goal, dict):
            raise ValueError("malformed_goal_record")
        missing = [field for field in _GOAL_FIELDS if field not in goal]
        if missing:
            raise ValueError(f"missing_goal_fields:{','.join(missing)}")
        raw_goal_id = str(goal["goal_id"] or "").strip()
        status = str(goal["status"] or "").strip()
        revision = goal["revision"]
        if not raw_goal_id or not status or isinstance(revision, bool) or not isinstance(revision, int):
            raise ValueError("invalid_goal_header")

        goal_ref = object_reference(
            getattr(engine, "job_store", None),
            kind="goal",
            identifier=raw_goal_id,
            coordinates={
                "profile_user_id": request.profile_user_id,
                "session_id": request.session_id,
                "character_pack_id": request.character_pack_id,
            },
        )
        # Only model-facing fields, never owner scope or storage coordinates.
        public_goal = {key: goal[key] for key in _GOAL_FIELDS}
        public_goal["goal_id"] = goal_ref
        content_hash = _compute_content_hash(public_goal)
        return GoalSnapshotSpec(
            goal_ref=goal_ref,
            revision=revision,
            status=status,
            content_hash=content_hash,
            full_snapshot_text=_render_full_snapshot(public_goal),
            status_delta_text=_render_status_delta(goal_ref=goal_ref, revision=revision, status=status),
            unavailable=False,
        )
    except Exception:
        # A read failure is not absence. Never leak database paths or exception text.
        text = _unavailable_text()
        return GoalSnapshotSpec(
            goal_ref="",
            revision=0,
            status="unavailable",
            content_hash="",
            full_snapshot_text=text,
            status_delta_text=text,
            unavailable=True,
        )


def publish_goal_snapshot(engine: Any, request: Any, environment: Any = None) -> dict[str, Any]:
    """Reconcile the persistent goal anchor before reading the MemCore projection."""
    del environment
    if isinstance(request.request_projection_state, dict):
        request.request_projection_state.pop(EPHEMERAL_GOAL_SNAPSHOT_STATE_KEY, None)

    spec = resolve_goal_snapshot(engine, request)
    if spec is None:
        return {"ok": True, "written": False, "reason": "no_goal"}

    manager = (
        engine._memcore_manager_if_enabled()
        if callable(getattr(engine, "_memcore_manager_if_enabled", None))
        else None
    )
    if manager is None or not callable(getattr(manager, "reconcile_goal_snapshot", None)):
        ephemeral = (
            spec.full_snapshot_text
            if spec.unavailable or spec.status not in _TERMINAL_STATUSES
            else ""
        )
        if ephemeral and isinstance(request.request_projection_state, dict):
            request.request_projection_state[EPHEMERAL_GOAL_SNAPSHOT_STATE_KEY] = ephemeral
        return {
            "ok": True,
            "written": False,
            "reason": "memcore_unavailable",
            "ephemeral_snapshot": ephemeral,
        }

    anchor_source_id = "" if request.current_input_transient else str(request.current_user_source_id or "").strip()
    receipt = manager.reconcile_goal_snapshot(
        profile_user_id=request.profile_user_id,
        session_id=request.session_id,
        character_pack_id=request.character_pack_id,
        anchor_source_id=anchor_source_id,
        goal_ref=spec.goal_ref,
        revision=spec.revision,
        status=spec.status,
        content_hash=spec.content_hash,
        full_snapshot_text=spec.full_snapshot_text,
        status_delta_text=spec.status_delta_text,
        unavailable=spec.unavailable,
        unavailable_text=spec.full_snapshot_text if spec.unavailable else "",
    )
    ephemeral = str(receipt.get("ephemeral_snapshot") or "").strip()
    if ephemeral and isinstance(request.request_projection_state, dict):
        request.request_projection_state[EPHEMERAL_GOAL_SNAPSHOT_STATE_KEY] = ephemeral
    return receipt


__all__ = [
    "EPHEMERAL_GOAL_SNAPSHOT_STATE_KEY",
    "GOAL_MARKER",
    "GOAL_STATUS_MARKER",
    "GoalSnapshotSpec",
    "publish_goal_snapshot",
    "resolve_goal_snapshot",
]
