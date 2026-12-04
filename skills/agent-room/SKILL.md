---
name: agent-room
description: 协作群：在桌面群聊中公开对齐当前任务的分工、决定和交接，按需点名或唤醒全组。
metadata:
  required_tools:
    - agent_room
---
# 协作群

群已明确，直接用 `post` 发本任务的分工、待定问题或交接；群不明确，先 `list` / `info`，仍有歧义就问用户。没有合适的群且确需共用空间时才建群；选群不等于招募子代理。

普通进展只同步；要人接手用 `mentions`，要全组行动用 `wake_policy="all"`。发帖不等于有人接手，最终回复仍在当前会话。
