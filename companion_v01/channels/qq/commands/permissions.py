"""Execution-side permissions for QQ conversation preference commands."""
from __future__ import annotations

from companion_v01.channels.qq.context import QQMessageContext


def may_change_group_preferences(
    context: QQMessageContext, *, master_qq: str, sender_role: str = ""
) -> bool:
    """Private preferences stay personal; group changes require a trusted role."""
    if not context.is_group:
        return True
    is_master = bool(master_qq) and str(context.user_id) == str(master_qq)
    return is_master or str(sender_role or "").strip().lower() in {"owner", "admin"}


def group_preference_denied() -> dict[str, object]:
    return {
        "handled": True,
        "ok": False,
        "status": "forbidden",
        "reply": "只有主人、群主或群管理员可以修改本群角色、服装和回复模式；查看仍对所有人开放。",
    }
