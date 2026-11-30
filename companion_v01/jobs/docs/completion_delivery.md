# 完成发布、消费与交付

[模块地图](../README.md)说明身份。本篇对应 [publication](../completions/publication.py)、[Store completion](../store/completion.py)、[delivery](../completions/delivery.py)及 [results](../results.py)。

## 通知发布

- publication 只发布已持久 pending 终态；调度和真正 callback 前均重新读原 Job/hold，旧快照、已取消或撤权通知不能重新唤醒。completion_state 窄读也包含 cancel_requested，在读正文前排除取消结果。
- 活跃回合尚需模型的结果交给同一个 [tracking](../../agent/completions/tracking.py)持有，hold 的真实返回值决定暂存。`_completion_scheduled` 防进程内重复安排，在 finally 释放；通知使用独立 completion lane，callback 不可用/失败保留 pending，recover 重投已有终态而不重跑业务。
- Bot lifecycle 绑定/解绑 terminal_callback。scheduled/held/回调受理不是模型成功；mark_completion_delivered 只表示通知受理。admission_only 回执不覆盖已有 delivery 阶段；重投继续核对 completion_event_id，不能清空旧消费证据来重试。
- 原回合关闭后的未消费结果经 publication→Bot→[Agent dispatch](../../agent/completions/dispatch.py)→[会话完成意图](../../conversation/job_completions.py)→原渠道队列；已发出的模型请求保持冻结。

## 模型消费证据

- collection 在下一模型请求边界取可用结果，request_observation/request_receipts 从最终 provider 输入检查完整调用/结果配对、可信来源与终态；tracking 的成功响应 commit 才批量写 model_consumed_by。维护 fork、失败/取消请求、遗漏结果、旧来源均不能被这一观察器确认消费。
- Store consume_model_completions 同一事务比较 owner/角色/渠道/completion_event_id，任何身份不符整体回滚；数据库失败保留错误。已观察真实 Shell 终态可领先后台落盘，但不改变原执行状态。
- delivery 的 model_status=completed 是渠道模型阶段，不证明每个 Job 出现在成功请求；本模块不补写 model_consumed_by，也不因渠道发送失败撤销已证明消费。显式历史兼容：processes.observe_query 无 completion_work 时仍按终态观察直接消费；TurnCompletionWork 的 legacy offered/queried 模式沿自身契约，不冒充 provider wire 证明。
- 普通工具查询/前台结果走同一消费登记，未读续页和生产者分页保留；任务完成、返回结果、通知受理、成功模型消费四者分开。

## 结果与文件回执

- stored_tool_result 保存真实工具结果和流事件、模型图片、分页 envelope；产物仅提取既有 generated_file_ready/file_ready 的 handle/交付偏好，不复制文件或执行发送。completion_result 发现 capability_result 的 followup 字段时使用 SDK Result，否则基础 CapCore CapabilityResult；保留业务 value、错误、插件扩展及独立宿主 FollowupDecision，不重新推导它们。
- job_delivery_events 在真实 scope 内准备原产物事件，实际发送归渠道。record_completion_delivery 按原 completion 身份保存模型参与和真实发送；持久失败抛出，不制造已送达。
- desktop direct 文件在同批 required 模型请求前交付，job_ids 隔离先交付 Job 和稍后模型 Job；仅此入口 retain_file_results 按本 Job generated_id 保存 ID/ok/status/reason，跨传输前先落 unknown、发送中 processing，回执后记录真实 queued/stored_for_display/失败。
- 重入只补明确 failed/not_started 项，不盲重发 queued/unknown/部分成功；批次模型失败、取消/撤权和意外异常保留已有逐文件证据。queued/stored_for_display 不证明物理送达，direct 交付不伪造模型消费。QQ 使用其聚合回执语义。

验证重点 `test_tool_completion_request_guards`、`test_idle_completion_consumption`、`test_tool_completion_restart`、`test_desktop_completion_file_scope`，覆盖 SDK扩展重开/真实 wire遗漏/失败取消/partial unknown重入；完整入口见[模块表](../README.md#验证入口)。
