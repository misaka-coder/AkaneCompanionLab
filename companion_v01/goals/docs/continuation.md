# 目标续跑与恢复资格

[模块地图](../README.md)说明持久目标与 UI；本篇聚焦 [GoalContinuationService](../continuation.py) 的进程内 grant、原队列交接和持久恢复复验。

## 授权与一次性信封

- `arm` 绑定真实 actor、目标 scope、当前目标 active 修订及发起 token/activation 状态。模型修改需匹配原回合 token；UI 恢复只继承同 goal 已绑定且仍 active 的 token。锁内比较 starting grant，旧上下文失败只退休自身 grant，保留后来的显式选择。
- grant 保存在本进程，包含 generation、真实权限与投递引用。`execution_state` 独立返回 available/armed/status/reason；SQL 的 active 和安全比较引用均不能恢复已失效的资格。
- 原成功最终回复释放 hold 后标 pending；只有原队列真正空闲且 coordinator 不忙才 `_issue` 唯一 nonce。信封精确绑定 boot/generation/nonce/goal/coordinates，入模前再次校验原 token、actor 和当前 active 目标。普通成功续跑不要求每回合增加业务 revision。
- 主角色经 `HostTurnRequests.submit(HostJobTurnIntent)` 回到原 desktop/QQ 队列；foreground claim 提交、worker idle 后才能进入。工作 Agent 在原 Job 真正 terminal 结算、lease 释放与 next-head 调度之后，经 `AgentMessageService.send` 回到同 Agent 原队列；Jobs 锁保护空闲检查与受理。待处理人类输入优先，自动信封入模前发现人类排队会消费旧 nonce 并保持 pending，等待下一次真正空闲。
- `restore_authority` 只从有效 grant 恢复真实 actor/auth。模型可见 `host.goals` 事件的 goal_id 经引用 store 映射为当前坐标的 goalN；grant、nonce、原信封及权限字段保持原值。无 engine/job_store 时保留原 ID，展示引用不是执行凭据。

## 停止与失败

- pause/blocked/终态、用户停止、执行/交付终态失败撤销资格；停止经准确 token 与 actor/activation 状态约束，迟到结果不能重新武装。进程重启后旧 boot 信封失效。
- 最终回复有非空正文、且没有模型终态失败时，`_memcore_failure.delivery_status == "model_reply_preserved"` 只是记忆诊断，不撤销续跑资格。空回复、停止和真实失败不能借该标志推进；它也不是渠道投递成功回执，不能绕过队列终态或原 Job 成功结算。
- 原队列 `RetryableSessionWorkError`（含入模前 `PendingTurnCooldown`）表示原 claim 已重排，保留同一 grant/nonce，原队列负责等待重试。普通终态异常撤权；以异常类型判断，避免把原因文本误作可重试契约。
- 工作 Agent 模型失败只有真实 `_recovery_stage_receipt` 为 dict、`ok is True` 且 stage_revision 为非 bool 正整数，且结果未 stopped，才记内部 waiting。原 hold 释放保留同一 grant，清 pending/nonce；等待不是成功，不签发后继目标 Job。queued/paused 恢复等待不触发 terminal 的 `after_agent_job`；stage 失败、取消/停止仍撤权。
- 派发失败记录原因并撤销自身资格；after-turn 观察不改写已完成回合，也不替换原执行错误。

## 持久恢复复验

`capture_recovery_authority(agent_id=...)` 返回安全比较引用 `goal_id/revision/generation/actor/coordinates`，不导出 nonce、authority 或 grant，也不执行 arm。

- 没有当前目标或只有 complete/cancelled 历史时返回 `{}`；有未结束目标但未 armed 时仍保留目标字段，generation/actor 为空。
- `validate_recovery_authority` 重新读取领域权威。非空引用必须匹配当前 active 的精确修订、原进程 grant 的 generation/actor/坐标及工作 Agent；空引用只在当前仍无未结束目标时可视为 not_required。
- 旧 active 引用即使目标随后完成也失效；不能丢弃引用借终态豁免。当前目标关联不是新任务意图，新明确任务不被历史终态绑成待执行。
- 持久恢复调用方在 stage、due、driver 入模前复验，使用安全引用接口而非读取 `_grants`。人工 continue 不代替 arm；修订变化、暂停、停止、actor/generation/坐标变化或进程重启都使原恢复资格失效。

## 验证

- `python -B -m unittest tests.test_goal_continuation tests.test_goal_activation_races tests.test_goal_continuation_integration`：真实 coordinator/队列及临时 Store，覆盖 final→原队列续跑、冷却重排、终态失败、人类优先、UI 空闲恢复/准确停止、旧结果与新恢复竞态，主角色与工作 Agent 的 loopback 闭环。
- `python -B -m unittest tests.test_goal_model_recovery`：waiting 保 grant 而不 issue、后续真实成功才推进、伪造 bool/stage 失败/停止撤权，以及修订、身份和重启使旧引用失效。
- `python -B -m unittest tests.test_goal_reference_outlets tests.test_goal_job_correlation tests.test_goal_question_references`：事件短引用与原权限不变、无引用 store 的原 ID 兼容、Job 受理关联与目标/问题独立权威。

修改入队、停止或 actor 规则时，同时核对两类队列、桌面适配和真实 native 集成；本地测试不替代真实渠道投递或外部模型验收。
