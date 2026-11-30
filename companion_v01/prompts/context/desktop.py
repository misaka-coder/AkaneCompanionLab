"""Render desktop clues and assemble existing extra turn context once."""
from __future__ import annotations

from typing import Any
from companion_v01.channels.protocol import ClientCapability, ClientMode, ClientProtocolContext
from companion_v01.channels.desktop.inbound.context import sanitize_desktop_context_text
from companion_v01.care.snapshot_context import (
    coerce_bounded_int,
    build_desktop_care_expression_lines,
    _build_anchor_lines,
)
from .activity import build_desktop_activity_prompt
from ..blocks import merge_extra_user_context


def build_turn_extra_user_context(
    payload: dict[str, Any] | None,
    client_context: ClientProtocolContext | None,
    *,
    music_context=None,
) -> str:
    source = payload if isinstance(payload, dict) else {}
    return merge_extra_user_context(
        str(source.get("qq_action_note") or ""),
        str(source.get("extra_context") or ""),
        build_desktop_context_prompt(source.get("desktop_context"), client_context),
        build_desktop_care_prompt(source.get("desktop_care"), client_context),
        build_desktop_activity_prompt(
            source.get("desktop_activity") or source.get("current_activity"),
            client_context,
            music_context=music_context,
        ),
    )


def build_desktop_context_prompt(
    desktop_context: Any,
    client_context: ClientProtocolContext | None,
) -> str:
    if (
        client_context is None
        or client_context.effective_mode != ClientMode.DESKTOP_PET
        or not client_context.has_capability(ClientCapability.DESKTOP_CONTEXT)
    ):
        return ""
    if not isinstance(desktop_context, dict) or desktop_context.get("enabled") is False:
        return ""

    foreground = desktop_context.get("foreground") if isinstance(desktop_context.get("foreground"), dict) else {}
    title = sanitize_desktop_context_text(foreground.get("title"), 180)
    process_name = sanitize_desktop_context_text(foreground.get("process_name"), 80)
    source = sanitize_desktop_context_text(foreground.get("source"), 40)

    clipboard_payload = desktop_context.get("clipboard")
    clipboard_text = ""
    clipboard_included = False
    if isinstance(clipboard_payload, dict) and clipboard_payload.get("included") is True:
        clipboard_included = True
        clipboard_text = sanitize_desktop_context_text(clipboard_payload.get("text"), 500)

    lines = [
        "【桌面线索】",
    ]
    if title or process_name:
        if source == "foreground":
            window_label = "当前前台窗口"
        elif source == "last_external_window":
            window_label = "最近外部前台窗口"
        elif source == "nearby_process":
            window_label = "桌面上可见窗口线索"
        else:
            window_label = "桌宠附近窗口线索"
        window_text = title or "未知标题"
        if process_name:
            window_text += f"（进程：{process_name}）"
        lines.append(f"- {window_label}：{window_text}")
    else:
        lines.append("- 当前窗口：未知")
    if clipboard_included and clipboard_text:
        lines.append(f"- 剪贴板文本：{clipboard_text}")
    return "\n".join(lines)


def build_desktop_care_prompt(
    desktop_care: Any,
    client_context: ClientProtocolContext | None,
) -> str:
    if client_context is None or client_context.effective_mode not in {ClientMode.DESKTOP_PET, ClientMode.QQ_TEXT}:
        return ""
    if not isinstance(desktop_care, dict) or desktop_care.get("enabled") is False:
        return ""

    hunger = coerce_bounded_int(desktop_care.get("hunger"), 0, 100)
    energy = coerce_bounded_int(desktop_care.get("energy"), 0, 100)
    affection = coerce_bounded_int(desktop_care.get("affection"), 0, 100)
    thresholds = desktop_care.get("thresholds") if isinstance(desktop_care.get("thresholds"), dict) else {}
    hunger_low = coerce_bounded_int(thresholds.get("hunger_low"), 0, 100, fallback=25)
    hunger_critical = coerce_bounded_int(thresholds.get("hunger_critical"), 0, 100, fallback=12)
    energy_low = coerce_bounded_int(thresholds.get("energy_low"), 0, 100, fallback=25)
    energy_critical = coerce_bounded_int(thresholds.get("energy_critical"), 0, 100, fallback=12)
    affection_familiar = coerce_bounded_int(thresholds.get("affection_familiar"), 0, 100, fallback=20)
    affection_warm = coerce_bounded_int(thresholds.get("affection_warm"), 0, 100, fallback=45)
    affection_close = coerce_bounded_int(thresholds.get("affection_close"), 0, 100, fallback=70)
    affection_bond = coerce_bounded_int(thresholds.get("affection_bond"), 0, 100, fallback=88)

    is_qq_text = client_context.effective_mode == ClientMode.QQ_TEXT
    scope = "qq_text" if is_qq_text else "desktop_pet"
    lines = [
        "【care.state｜宿主当前值】",
        f"- scope: {scope}",
    ]
    if not is_qq_text and desktop_care.get("work_task_active") is True:
        lines.append("- work_task=active")

    lines.extend(
        build_desktop_care_expression_lines(
            hunger=hunger,
            energy=energy,
            affection=affection,
            hunger_low=hunger_low,
            hunger_critical=hunger_critical,
            energy_low=energy_low,
            energy_critical=energy_critical,
            affection_familiar=affection_familiar,
            affection_warm=affection_warm,
            affection_close=affection_close,
            affection_bond=affection_bond,
            now=desktop_care.get("now"),
        )
    )
    # Tier event is injected once on the first turn after crossing a threshold.
    tier_event = desktop_care.get("pending_tier_event")
    if isinstance(tier_event, dict):
        from_tier = str(tier_event.get("from_tier") or "")
        to_tier = str(tier_event.get("to_tier") or "")
        direction = str(tier_event.get("direction") or "up")
        if from_tier and to_tier:
            lines.append(f"- pending_tier_event: {from_tier} -> {to_tier} ({direction})")

    # Memory anchors: behavioral metadata — inject softly when enough history exists
    anchor_lines = _build_anchor_lines(desktop_care.get("anchors"))
    if anchor_lines:
        lines.extend(anchor_lines)

    return "\n".join(lines)
