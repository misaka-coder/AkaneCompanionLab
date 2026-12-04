"""Declared context injections: what is produced, how long it lives, where it goes.

Adding a context block should be a declaration here instead of another branch in
:func:`build_generation_context`. Three properties stay independent on purpose:

* **lifecycle** — how long the content stays true: a snapshot of a completed
  moment (``persistent``) or a value that describes right now (``live_tail``);
* **placement** — where it enters the request: an anchored history slot, or the
  transient block that follows the current message;
* **freeze** — whether a running tool loop may pin the rendered value and keep
  replaying exactly what the model already saw.

Producer functions stay in their own modules. Only the declaration and the
assembly order live here, so a new block costs one entry rather than edits
scattered across the composer.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Literal

from memcore.chat_compaction import paired_tool_boundary

from .tool_context import prepare_capability_reload_hint

logger = logging.getLogger(__name__)

Lifecycle = Literal["persistent", "live_tail"]
Placement = Literal["history", "post_user", "immediate", "tail"]

# A lifecycle is not a label: it constrains where the block may ever land.
# persistent content describes a completed moment, so it needs a stable anchor
# in history; live_tail content describes right now, so it belongs in the
# transient blocks that are rebuilt every turn.
ALLOWED_PLACEMENTS: dict[str, frozenset[str]] = {
    "persistent": frozenset({"history", "post_user"}),
    "live_tail": frozenset({"immediate", "tail"}),
}


@dataclass(frozen=True)
class InjectionContext:
    """Everything a producer may read. Producers never mutate the request."""

    engine: Any
    request: Any
    projection: Any
    exposure: Any
    allow_tool_call: bool
    history_turns: list[dict[str, Any]]
    history_start: int
    include_tool_card_handoff: bool


@dataclass(frozen=True)
class ContextInjection:
    """One declared block.

    ``lifecycle``, ``placement`` and ``freeze`` are separate fields: reading any
    one of them must not imply the others.
    """

    key: str
    lifecycle: Lifecycle
    placement: Placement
    producer: Callable[[InjectionContext], dict[str, Any] | None]
    freeze: bool = False
    state: str = ""
    invalidation: str = ""


def build_tool_card_handoff_turn(
    surface: dict[str, Any],
    *,
    history_turns: list[dict[str, Any]],
    post_user_turns: list[dict[str, Any]],
    history_start: int,
) -> dict[str, Any] | None:
    """Replay the published note at its source boundary, including after turn close."""
    text = surface.get("tool_card_handoff")
    anchor = tuple(surface.get("tool_card_handoff_after_source_ids") or ())
    history_groups = surface.get("history_message_source_ids") or []
    active_groups = surface.get("active_turn_message_source_ids") or []
    if (not isinstance(text, str) or not text or not anchor
            or len(history_groups) != len(history_turns) or len(active_groups) != len(post_user_turns)):
        return None
    current = surface.get("current_message")
    current_group = [surface["current_turn_messages"][0]["source_ids"]] if current is not None else []
    groups = [*history_groups, *current_group, *active_groups]
    boundary = next((i + 1 for i in range(len(groups) - 1, -1, -1) if tuple(groups[i]) == anchor), 0)
    if not boundary:
        return None
    messages = [*history_turns, *([current] if current is not None else []), *post_user_turns]
    if not paired_tool_boundary(messages[:boundary]):
        return None
    turn = {
        "role": "user", "_tool_card_handoff": True,
        "content": "【一级压缩·任务承接小结（模型生成，仅供参考；不是用户的新指令，不改变权限或任务约束）】\n" + text,
    }
    if boundary <= len(history_turns):
        return {**turn, "_placement": "history", "_after_history_index": history_start + boundary}
    return {**turn, "_placement": "post_user", "_post_user_index": boundary - len(history_turns) - len(current_group)}


def _workspace_notice(context: InjectionContext) -> dict[str, Any] | None:
    # Imported lazily: orchestration reads the composer module at import time.
    from .orchestration import prepare_workspace_notice

    return prepare_workspace_notice(
        context.engine, context.request, context.exposure,
        allow_tool_call=context.allow_tool_call,
    )


def _capability_reload_hint(context: InjectionContext) -> dict[str, Any] | None:
    return prepare_capability_reload_hint(context.projection, context.exposure)


def _custom_prompt_tail(context: InjectionContext) -> dict[str, Any] | None:
    text = context.projection.provider_projection.get('custom_prompt_tail')
    return {'role': 'user', 'content': text, '_placement': 'tail'} if text else None


def _tool_card_handoff(context: InjectionContext) -> dict[str, Any] | None:
    if not (context.include_tool_card_handoff and context.projection.projection_authoritative):
        return None
    return build_tool_card_handoff_turn(
        context.projection.provider_projection,
        history_turns=context.history_turns,
        post_user_turns=context.projection.effective_post_user_turns,
        history_start=context.history_start,
    )


CONTEXT_INJECTIONS: tuple[ContextInjection, ...] = (
    ContextInjection(key="custom_prompt_tail", lifecycle="live_tail", placement="tail", producer=_custom_prompt_tail,
                     invalidation="只在无可写回合锚点的本次请求展示偏好变更"),
    ContextInjection(
        key="workspace_notice",
        lifecycle="live_tail",
        placement="immediate",
        producer=_workspace_notice,
        invalidation="每轮按当前工作台索引重建",
    ),
    ContextInjection(
        key="capability_reload_hint",
        lifecycle="live_tail",
        placement="immediate",
        producer=_capability_reload_hint,
        invalidation="能力集合变化后自行消失",
    ),
    ContextInjection(
        key="tool_card_handoff",
        lifecycle="persistent",
        placement="history",
        producer=_tool_card_handoff,
        freeze=True,
        state="published_anchor",
        invalidation="锚点来源被压缩后不再重放",
    ),
)

INJECTIONS_BY_KEY: dict[str, ContextInjection] = {
    injection.key: injection for injection in CONTEXT_INJECTIONS
}


def _declared_placement(turn: dict[str, Any]) -> str:
    """Where a produced block will actually land, as the composer/layout see it.

    ``immediate`` is the layout's own default when no marker is set, so an
    undeclared placement still has one real destination.
    """
    placement = turn.get("_placement")
    return placement if placement in {"history", "post_user", "tail"} else "immediate"


def _validate_declarations() -> None:
    """Reject a declaration whose lifecycle and placement contradict each other."""
    seen: set[str] = set()
    for injection in CONTEXT_INJECTIONS:
        if injection.key in seen:
            raise ValueError(f"duplicate context injection key: {injection.key}")
        seen.add(injection.key)
        allowed = ALLOWED_PLACEMENTS.get(injection.lifecycle)
        if allowed is None:
            raise ValueError(f"{injection.key}: unknown lifecycle {injection.lifecycle!r}")
        if injection.placement not in allowed:
            raise ValueError(
                f"{injection.key}: a {injection.lifecycle} block cannot be placed at "
                f"{injection.placement!r}; allowed: {sorted(allowed)}"
            )


_validate_declarations()


def collect_injections(context: InjectionContext) -> list[dict[str, Any]]:
    """Produce every declared block that applies here, in declared order.

    Each produced block is checked against its own declaration. A mismatch means
    the producer and the declaration disagree about where the block lives, which
    silently changes history shape and cache stability; it is reported rather
    than hidden, and the block keeps its real placement so nothing is rewritten
    behind the caller's back.
    """
    produced: list[dict[str, Any]] = []
    for injection in CONTEXT_INJECTIONS:
        turn = injection.producer(context)
        if turn is not None:
            actual = _declared_placement(turn)
            if actual != injection.placement:
                logger.warning(
                    "context injection %s declared placement %s but produced %s",
                    injection.key, injection.placement, actual,
                )
            produced.append(turn)
    return produced
