"""Interpret existing care snapshot values and behavioral memory anchors."""
from __future__ import annotations

from datetime import datetime
from typing import Any


def build_desktop_care_expression_lines(
    *,
    hunger: int,
    energy: int,
    affection: int,
    hunger_low: int,
    hunger_critical: int,
    energy_low: int,
    energy_critical: int,
    affection_familiar: int = 20,
    affection_warm: int = 45,
    affection_close: int = 70,
    affection_bond: int = 88,
    now: Any = None,
) -> list[str]:
    return [
        f"- hunger: {hunger}/100 ({_care_level(hunger, hunger_low, hunger_critical)}); "
        f"energy: {energy}/100 ({_care_level(energy, energy_low, energy_critical)})",
        f"- affection: {affection}/100 ({_care_affection_tier(affection, affection_familiar, affection_warm, affection_close, affection_bond)})",
    ]


def _care_level(value: int, low: int, critical: int) -> str:
    if value <= critical:
        return "critical"
    if value <= low:
        return "low"
    return "normal"


def _care_affection_tier(
    affection: int,
    familiar: int,
    warm: int,
    close: int,
    bond: int,
) -> str:
    if affection >= bond:
        return "bond"
    if affection >= close:
        return "close"
    if affection >= warm:
        return "warm"
    if affection >= familiar:
        return "familiar"
    return "stranger"


def _build_anchor_lines(anchors: Any) -> list[str]:
    """Format memory anchor hints for injection into the care prompt.

    Returns an empty list if not enough history exists yet (total_turns < 5).
    Care owns interaction facts; acquaintance dates come from the memory timeline.
    """
    if not isinstance(anchors, dict):
        return []
    total_turns = int(anchors.get("total_turns") or 0)
    if total_turns < 5:
        return []

    detail_lines = [f"聊过 {total_turns} 轮"]

    first_fed = anchors.get("first_fed")
    if isinstance(first_fed, dict) and first_fed.get("name"):
        detail_lines.append(f"她第一次收到的投喂是「{first_fed['name']}」")

    late_night = int(anchors.get("late_night_turns") or 0)
    if late_night >= 3:
        detail_lines.append(f"其中深夜聊天 {late_night} 轮")

    max_streak = int(anchors.get("max_checkin_streak") or 0)
    if max_streak >= 3:
        detail_lines.append(f"历史最长连续签到：{max_streak} 天")

    if not detail_lines:
        return []
    return ["【关系记录】"] + [f"- {l}" for l in detail_lines]


def get_desktop_care_time_phase(now: Any = None) -> str:
    hour = None
    if isinstance(now, (int, float)) and now > 0:
        try:
            value = float(now)
            if value > 1_000_000_000_000:
                value = value / 1000
            hour = datetime.fromtimestamp(value).hour
        except (OverflowError, OSError, ValueError):
            hour = None
    elif isinstance(now, str) and now.strip():
        try:
            hour = datetime.fromisoformat(now.strip().replace("Z", "+00:00")).hour
        except ValueError:
            hour = None
    if hour is None:
        hour = datetime.now().hour

    if 5 <= hour < 9:
        return "清晨，适合轻一点、慢慢醒来的语气"
    if 9 <= hour < 18:
        return "白天，适合清醒但不过度兴奋的日常陪伴"
    if 18 <= hour < 23:
        return "傍晚，适合松弛一点的陪伴感"
    return "深夜，适合收声、短句、带一点困意"


def _vitals_state_label(
    h: int,
    e: int,
    h_low: int,
    h_crit: int,
    e_low: int,
    e_crit: int,
) -> str:
    """Return a concise state label covering all hunger×energy combinations."""
    h_critical = h <= h_crit
    h_low_state = h_crit < h <= h_low
    e_critical = e <= e_crit
    e_low_state = e_crit < e <= e_low

    if h_critical and e_critical:
        return "又饿又困——两项都到临界线"
    if h_critical and e_low_state:
        return "极度饥饿，且有些疲惫——以饿为主"
    if h_critical:
        return "只饿不困——极度饥饿，精力还有"
    if e_critical and h_low_state:
        return "精力告急，且有些饿——以困为主"
    if e_critical:
        return "只困不饿——精力告急，不饿"
    if h_low_state and e_low_state:
        return "有些饿也有些困"
    if h_low_state:
        return "只饿不困——有些饿，精力还行"
    if e_low_state:
        return "只困不饿——有些倦，不饿"
    return "吃饱了也有精神——状态很好"


def describe_desktop_care_vitality(
    hunger: int,
    energy: int,
    hunger_low: int = 25,
    hunger_critical: int = 12,
    energy_low: int = 25,
    energy_critical: int = 12,
) -> str:
    if hunger <= hunger_critical and energy <= energy_critical:
        return "身体状态很差，像是又饿又困"
    if hunger <= hunger_low and energy <= energy_low:
        return "身体状态偏低，容易没精神也惦记吃的"
    if energy >= 70 and hunger >= 50:
        return "身体状态不错，可以自然接话"
    if energy <= energy_low:
        return "精力不足，回应会更轻、更短"
    if hunger <= hunger_low:
        return "饥饿感明显，注意力会偏向吃的"
    return "身体状态平稳，按当前对话自然回应"


def coerce_bounded_int(value: Any, minimum: int, maximum: int, *, fallback: int = 0) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        number = fallback
    return min(maximum, max(minimum, number))
