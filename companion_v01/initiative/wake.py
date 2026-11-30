"""Render the wake-up brief the initiative turn actually receives.

A wake-up is a whole turn, not a push notification: the brief replays why the
rule was written, what the surrounding facts looked like, and what the last few
proactive decisions were. Silence stays available.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .facts import describe_elapsed
from .rules import describe_trigger
from .service import rule_goal_id


def _stamp(ts: int) -> str:
    if int(ts or 0) <= 0:
        return "未知"
    return datetime.fromtimestamp(int(ts)).strftime("%m-%d %H:%M")


def _age_text(now_ts: int, created_at: int) -> str:
    if int(created_at or 0) <= 0:
        return "未知"
    return describe_elapsed(max(0, int(now_ts) - int(created_at)))


def _decision_lines(decisions: list[dict[str, Any]]) -> str:
    if not decisions:
        return "（这是第一次因为这个会话主动开口）"
    labels = {"spoke": "开口了", "silent": "决定不打扰", "failed": "没送出去"}
    lines = []
    for item in decisions[:3]:
        outcome = str(item.get("outcome") or "")
        note = str(item.get("note") or "").strip()
        prefix = labels.get(outcome, outcome or "未知")
        line = f"- {_stamp(int(item.get('created_at') or 0))} {prefix}"
        if note:
            line += f"：{note}"
        lines.append(line)
    return "\n".join(lines)


def render_initiative_brief(
    *,
    rule: dict[str, Any],
    facts: dict[str, Any],
    now_ts: int,
    recent_decisions: list[dict[str, Any]] | None = None,
    activity_guidance: str = "",
) -> str:
    """Return the message body used for one initiative turn."""
    trigger = rule.get("trigger") or {}
    reason = str(rule.get("reason") or "").strip() or "（当时没写理由）"
    intent = str(rule.get("intent") or "").strip() or "（当时没写，醒来再想）"
    since_user = facts.get("minutes_since_user_message")
    unanswered = facts.get("unanswered_own_messages")
    lines = [
        "[主动回合 · 由你自己写下的规则唤醒]",
        "这不是他发来的消息，也没有人在等你回答。是过去的你给现在的你留了张便条。",
        "",
        f"· 触发：{describe_trigger(trigger) if trigger else '（规则内容丢失）'}",
    ]
    if isinstance(since_user, int):
        lines.append(f"· 距离他上次开口：{describe_elapsed(since_user * 60)}")
    if isinstance(unanswered, int):
        if unanswered <= 0:
            lines.append("· 他上次说完之后，你还没有开过口")
        else:
            lines.append(f"· 你之后开口了 {unanswered} 次，都还没被接住")
    lines.extend(
        [
            f"· 写下这条规则：{_stamp(int(rule.get('created_at') or 0))}（{_age_text(now_ts, int(rule.get('created_at') or 0))}前）",
            f"· 你当时的理由：{reason}",
            f"· 你当时打算：{intent}",
            "",
            "最近几次主动：",
            _decision_lines(list(recent_decisions or [])),
            "",
            "想说话就说话，想用工具也可以。不想说就什么都不说——空 utterances 就是沉默，"
            "这一轮会记成“决定不打扰”，不算失败；once 规则到此完成，persistent 规则继续等待下一次。",
            "要是现在不想说又不想让它再响，就把规则改掉或删掉；要是还想再来一次，就说清楚下次什么时候叫醒你。",
        ]
    )
    if activity_guidance:
        lines.extend(("", activity_guidance))
    if rule_goal_id(rule):
        lines.extend(("", f"关联目标：{rule_goal_id(rule)}。先读取它的当前权威状态，再决定下一步；"
            "过去的理由、记忆和旧完成消息不是当前状态，也不构成恢复授权。"))
    return "\n".join(lines)
