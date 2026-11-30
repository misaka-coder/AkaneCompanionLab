"""Prepare shared feeding facts for dialogue and memory."""
from __future__ import annotations

from typing import Any


def format_care_feed_prompt(
    *,
    item_name: str,
    item_description: str = "",
    hunger_delta: int = 0,
    energy_delta: int = 0,
    affection_delta: int = 0,
    current_hunger: int = 0,
    current_energy: int = 0,
    current_affection: int = 0,
    actor_label: str = "我",
    quantity: int = 1,
    extra_facts: list[str] | None = None,
    user_message: str = "",
) -> dict[str, Any]:
    """Format an already executed feed's dialogue facts and memory message."""

    def _signed(n: int) -> str:
        val = int(n or 0)
        return f"+{val}" if val > 0 else str(val)

    qty_suffix = f" x{quantity}" if quantity > 1 else ""
    feed_lead = f"刚才发生的互动：{actor_label}投喂了你「{item_name}」{qty_suffix}。"

    status_line = (
        f"状态变化：饥饿 {_signed(hunger_delta)}，精力 {_signed(energy_delta)}，好感 {_signed(affection_delta)}。"
    )
    current_state_line = (
        f"当前状态：饥饿 {int(current_hunger or 0)}/100，"
        f"精力 {int(current_energy or 0)}/100，"
        f"好感 {int(current_affection or 0)}/100。"
    )

    description = " ".join(str(item_description or "").split())[:120]
    description_line = f"商品介绍：{description}" if description else ""
    lines = [feed_lead, status_line, current_state_line]
    if description_line:
        lines.append(description_line)
    if extra_facts:
        lines.extend(f for f in extra_facts if f)
    if user_message:
        lines.append(user_message)

    turn_message = "\n".join(lines)
    memory_message = user_message or feed_lead

    return {
        "turn_message": turn_message,
        "memory_message": memory_message,
        "turn_kind": "desktop_pet_care_feed",
        "feed_lead": feed_lead,
        "description_line": description_line,
        "status_line": status_line,
        "state_line": current_state_line,
    }
