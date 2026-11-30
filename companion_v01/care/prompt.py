"""Declare care's stable model contract and adapt legacy free-text mode inputs."""
from __future__ import annotations

import re
from typing import Any

from promptpack_core import PromptBlock


CARE_SYSTEM_BLOCKS = (
    PromptBlock(
        id="state_request",
        text=(
            "Include `state_request` inside trailing `<meta>{\"state_request\":{\"affinity\":...}}</meta>` only when the interaction meaningfully advances or hurts the relationship; "
            "omit it for routine chat, tool execution, or factual Q&A.\n"
            "`state_request.affinity` is the integer delta for this turn (-5 to 5, never the total score), "
            "judged through your persona. Receiving care, food, or comfort while hunger/energy is critical "
            "may warrant +3 to +5."
        ),
    ),
    PromptBlock(
        id="care_runtime",
        text=(
            "`care.state` is the authoritative current physical/relationship state from the host, superseding "
            "older chat history or past feedings. Weave it naturally into your tone, focus, and expression "
            "choices without reciting raw numbers.\n"
            "- `hunger` & `energy` (0–100, lower is worse; bracketed tier: `normal` / `low` / `critical`): "
            "show subtle signs at `low`; at `critical`, naturally ask for food when hungry or sound sleepy/concise "
            "when exhausted (reflect both if both are critical, and pick matching emotions).\n"
            "- `affection` (`stranger` -> `familiar` -> `warm` -> `close` -> `bond`): reflects accumulated closeness "
            "with the current interlocutor (`bond` allows deep private trust and attachment). Express it organically "
            "through your persona and context without forcing stock lines. Respect the current conversation's state and interlocutor; "
            "affection does not change identity or permissions.\n"
            "- `pending_tier_event` (`up` / `down`) marks a newly noticed relationship tier shift; `work_task=active` "
            "means you are currently out working."
        ),
    ),
)
CARE_SYSTEM_BLOCK_IDS = frozenset(block.id for block in CARE_SYSTEM_BLOCKS)

_LEGACY_CARE_LINE_MARKERS = (
    "state_request 用于",
    "affinity 是",
    "根据当前角色的性格判断方向",
    "普通闲聊、工具调用和日常问答不提交状态变化",
    "特别时刻：如果角色在饥饿/疲惫临界",
    "好感显著上升的时刻",
    "不改变养成状态",
    "care.state",
    "hunger_level",
    "vitality=critical",
    "affection_tier",
    "scope=qq_text",
    "pending_tier_event",
)


def strip_care_prompt_contract(value: str) -> str:
    """Adapt historical free-text mode settings, never declared blocks or user text.

    Historical settings do not have reliable structural spans. Keep the existing
    compatibility matcher here at that input boundary; it is not a general parser.
    """
    cleaned_lines: list[str] = []
    for raw_line in str(value or "").splitlines():
        line = re.sub(r",\s*state_request(?=[，。])", "", raw_line)
        line = re.sub(r"state_request\s*,\s*", "", line)
        line = re.sub(r',\s*"state_request"\s*:\s*null(?=\s*})', "", line)
        if any(marker in line for marker in _LEGACY_CARE_LINE_MARKERS):
            continue
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines).strip()


def normalize_state_request(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, Any] = {}
    affinity = value.get("affinity")
    if affinity is not None:
        try:
            result["affinity"] = max(-5, min(5, int(affinity)))
        except (TypeError, ValueError):
            pass
    return result or None
