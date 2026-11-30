"""Tool-round configuration and warning projection used by the agent loop."""

from __future__ import annotations
from typing import Any
import config



def _bounded_int(raw_value: Any, *, default: int, lower: int = 1, upper: int = 16) -> int:
    try:
        value = int(raw_value)
    except Exception:
        value = default
    return max(lower, min(upper, value))

def max_tool_rounds(*, domain_profile_id: str = "") -> int:
    del domain_profile_id
    try:
        return max(0, int(getattr(config, "TOOL_ROUND_HARD_LIMIT", 0) or 0))
    except Exception:
        return 0

def tool_round_warning_remaining(*, hard_limit: int | None = None) -> int:
    hard = max_tool_rounds() if hard_limit is None else max(0, int(hard_limit or 0))
    if hard <= 0:
        return 0
    try:
        configured = max(0, int(getattr(config, "TOOL_ROUND_WARNING_REMAINING", 8) or 0))
    except Exception:
        configured = 8
    return min(max(0, hard - 1), configured)

def build_tool_round_warning(
    *,
    used_rounds: int,
    hard_limit: int,
    memcore_enabled: bool,
) -> str:
    """Explain the one-time continuation warning without changing permissions."""

    used = max(0, int(used_rounds or 0))
    hard = max(1, int(hard_limit or 1))
    remaining = max(0, hard - used)
    if memcore_enabled:
        history_rule = (
            "工具历史可能以原文、可回读卡片或阶段摘要呈现；长任务也可能在本轮内压缩。"
            "需要卡片中的具体内容时按 source_id 用 open_memory 回读，不必把所有旧结果展开。"
            "当前有 remember_experience 时，可在收尾保存值得长期记住的经历与来源；静默结束也会结算已受理的笔记。"
        )
    else:
        history_rule = "按当前可见工具结果继续；历史可能因上下文维护而精简，需要时回读相应来源。"
    return (
        f"【工具预算提醒：已使用 {used}/{hard}，还剩 {remaining} 轮】\n"
        "工具仍然可用。"
        f"{history_rule}\n"
        "单次卡片可以恢复对应结果，但不会自动把分散在多轮调用中的任务目标、关键决策、修改位置、"
        "验证状态与剩余工作整理成可靠的续作说明。如果预计不能在剩余预算内完成，请趁工具仍可使用，"
        "在真实项目中写入或更新一份可检查的续作记录，说明当前目标、已完成改动、关键文件与位置、"
        "实际测试结果、剩余事项、已知失败和下一步。不要复制大段已有输出，不要记录未经验证的结论。"
        "若能在本轮完成，则继续正常执行，无需额外创建文件。"
    )
