"""Bilibili reminders and explicit read-only tools for ordinary character turns."""
from __future__ import annotations


READ_ONLY_TOOLS = frozenset({
    "load_skill", "capability_list", "capability_load", "capability_invoke", "load_images",
    "remember_experience", "retrieve_memory", "read_memory_timeline", "browse_memory", "open_memory",
    *["akane.bilibili." + name for name in (
        "bilibili_account", "bilibili_discover", "bilibili_read", "bilibili_search", "bilibili_recommendations",
        "bilibili_dynamics", "bilibili_dynamic", "bilibili_comments", "bilibili_comment_thread", "bilibili_thread",
        "bilibili_user", "bilibili_article", "bilibili_library", "bilibili_account_data", "bilibili_comment_image",
        "bilibili_notifications", "bilibili_operation")],
})


def activity_guidance(target, options):
    """A reminder describes an opportunity; the character chooses what to do."""
    topic = "看看 B 站收到的回复和 @" if target == "bilibili_notifications" else "去 B 站逛逛"
    lines = [
        f"过去的你想{topic}。现在仍在你自己的日常对话里，沿用这里的记忆和聊天背景。",
        "结合眼前的对话自行决定：去浏览、继续陪他聊天，或静默结束都可以；这次没有浏览也算正常决定。",
        "想浏览时先读 bilibili-leisure 手册。区分实际读过的标题、简介、字幕、评论与真正看过的画面。",
        "收尾可用 remember_experience 留下有来源的经历、感想、交流对象和后续线索；finish_turn=true 可以记好后静默结束。",
    ]
    return "\n".join(lines)
