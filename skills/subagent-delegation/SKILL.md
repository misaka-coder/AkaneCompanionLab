---
name: subagent-delegation
description: 子代理：为当前任务选用助手独立执行或复核，收回结果后由当前会话整合交付。
metadata:
  required_tools:
    - manage_subagents
    - spawn_subagent
    - agent_message
---
# 子代理

用户为这项任务选择子代理时，找出能独立推进的一块，交给合适的助手。已知合适会话就复用；不确定时用 `manage_subagents` 查看，确需新助手才用 `spawn_subagent`。任务不可拆时直接完成，不为凑人数派工。

用 `agent_message` 交代目标、分工边界、需要回报的结果；你继续做自己的部分，收到实际回报后核验并向用户交付。受理不等于完成。这次选择不是让下级继续派工的指示，也不要求建群。任务结束后，不把历史里的这份手册当作对新任务的委派要求。
