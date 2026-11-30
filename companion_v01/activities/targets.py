"""Bilibili contributes behavior; initiative owns scheduling and execution."""
from functools import partial

from ..initiative.targets import ActivityTarget
from .context import READ_ONLY_TOOLS, activity_guidance


def bilibili_targets(activities):
    reminder = ("这次 B 站活动已到预期收尾时间。请结合当前聊天，处理眼前的交流和结果、"
                "记录想记住的经历，再自然收尾；提醒不要求你必须浏览，现有工具仍可使用。")
    return (
        ActivityTarget(target="bilibili_browse", description="提醒自己逛 B站", wrap_up_message=reminder,
            guidance=partial(activity_guidance, "bilibili_browse"), read_only_tools=READ_ONLY_TOOLS,
            manual_defaults=activities.execution_defaults, check_available=activities.check_available),
        ActivityTarget(target="bilibili_notifications", description="检查 B站回复/@，没有新内容不请求模型",
            wrap_up_message=reminder, guidance=partial(activity_guidance, "bilibili_notifications"),
            read_only_tools=READ_ONLY_TOOLS, prepare=activities.rule_adapter.prepare_notifications,
            manual_defaults=activities.execution_defaults, check_available=activities.check_available),
    )
