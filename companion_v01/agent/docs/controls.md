# 回合控制、插话与取消

[模块地图](../README.md)的角色和工作 Agent 共用本机制。持久排队与输入 lease 属于 [conversation](../../conversation/docs/queues.md)，任务终态属于 [Jobs](../../jobs/README.md)；本目录管理活跃回合邮箱、精确 token 和安全请求边界，不另建持久队列。

<a id="coordinator"></a>
## 活跃登记与封口

[TurnCoordinator](../controls/coordinator.py) 按 `(profile_user_id, session_id)` 以 async lock 串行化同身份回合，线程锁保护跨 HTTP/QQ 事件循环与 engine worker 的控制邮箱。`hold` 在读取上下文前执行 before-turn 维护，再登记 `_ActiveTurn`；finally 只释放自己 token 的记录与锁引用，后继不受旧 token 影响。重启维护 fence 仅在无活跃/等待回合时成功。

`offer_steer` 核验 actor、渠道、记忆域、running phase 与 accepts_steering；可信 operator 由调用方授予，`may_control_actor_task` 只认同发起者或该标记。首工具前也做身份校验，显式调用方可要求 require_tool_activity。QQ attention/plugin 可选回合遇真实定向输入时请求安全结束，由渠道将新输入排队，不吞入旧可选回合。维护回合和 finalizing 不接插话。

`begin_finalization` 原子地区分待控制与可封口状态。普通答复用 `include_steers=False` 保留请求发出后到达的 pending；`hold` 退出后通过 `bind_input_release_listener` 交还原 durable 队列。释放任务使用 shield 等到完成，之后才传播外层取消，避免已受理消息遗失。绑定方是 [HostTurnRequests](../../conversation/requests.py)；after-turn 观察在原锁/活跃登记退出后执行，观察异常不覆盖原回合结果。

activation 监听与真实工具 Job 撤权 stop 监听分开：pause、active/token/finalizing/idle stop 推进 epoch，`activation_allowed` 核对原 token/actor/初始 epoch；暂停或停止不因此自动恢复目标续跑资格。业务接线归 [GoalContinuationService](../../goals/continuation.py)。

<a id="steering"></a>
## 请求边界与输入证据

[steering.py](../controls/steering.py) 的 `apply_turn_controls` 先检查停止，再应用插话。[loop/model_round.py](../loop/model_round.py) 在下一 ContextRequest 组装前取入 pending 文本/图片；[loop/rounds.py](../loop/rounds.py) 在请求之后以 include_steers=False 读取停止，不改写已发送请求。

[input_recording.py](../controls/input_recording.py) 对持久插话先读原 inbox claim、核对 token 并 begin_processing；陈旧/丢失 lease 不写用户消息或 MemCore，不进入模型。共享记录成功后分别提交 applied/failed 回执；MemCore 拒绝不作成功，结算异常保留失败诊断。lease 由 [queue steering](../../conversation/docs/queues.md#steering) 持有到结算/turn 退出；已开始但结果未知的输入不自动重放。

只有 applied 来源参与原生图片/桌面附件合并，更新 current_attachment_ids 与实际模型目标，再构造下一请求；不放宽工具权限，不删除本轮已完成工具证据。停止也先记录/结算已接纳输入，保留 artifacts、tool_events 与真实 execution_cancellations；对已知仍 running 的命令走原 cancel_task，取消请求本身不算确认终止。自管 MemCore 回合由原 abort 入口结算，外部管理回合不被此处关闭。

<a id="cancellation"></a>
## 运行作用域与暂停

[cancellation.py](../controls/cancellation.py) 是当前运行取消检查的唯一 ContextVar，嵌套 scope 组合检查、退出恢复 token，不改其他并行运行。coordinator 的 `execution_scope` 绑定外部撤权/lease 检查；先在锁外读取 Store 等 authority，再在锁内复核同一 active 对象/检查器，避免锁反转或旧读覆盖后继。

pause/resume 在模型/工具批次边界等待；retry 通过原 Condition 观察暂停/停止但不消费插话邮箱。`request_stop_token` 只命中准确活跃 token；工作 Agent 产品控制还匹配 [run/epoch](subagents.md#jobs)。stop 返回 requested/stopping 是请求事实，不能宣称 HTTP、设备或进程已经终止；执行 unknown 保留原 provider/Jobs 原因。正常 final 不等价 stop，后台持久工作继续由原 owner 运行。

<a id="work"></a>
## 活跃任务引用

[TaskWork](../controls/work.py) 只追踪本次 driver 的 inspect/cancel/observe 回调，不存第二份执行事实，重启不重建一轮 driver 来重放副作用。collect 从真实 authority 收终态；wait 用 Condition 等变化/恢复/取消，不轮询模型或占父会话锁。停止时并发新登记立即请求取消，旧回调失败不能复活任务；close 返回未确认停止的 key，不把未知写成已停止。

完成主线的 [TurnCompletionWork](completions.md#tracking) 使用此容器，但正常 `HostCompletionWork.close` 只转交未消费通知，并不调用 TaskWork.close 去取消后台任务。修改两者时区分回合结束、模型消费与任务执行寿命。

## 验证入口

- [test_turn_coordination](../../../tests/test_turn_coordination.py)：同身份串行、跨 actor 拒绝、主人插话保留真实作者、旧 token 与最终化竞争，以及多次外层取消前完成 pending 交还。
- [test_session_steer_leases](../../../tests/test_session_steer_leases.py)：真实 lease 续租；过期重领不写记忆；append 异常落 `session_turn_outcome_unknown` 而不重播；续租失败仅停止原 owner，后继 token 不受影响。
- [test_turn_mainline_contract](../../../tests/test_turn_mainline_contract.py)、[test_task_work](../../../tests/test_task_work.py)：文本/图片插话与停止保留工具证据、暂停/等待与 busy/idle。
- [test_completion_model_cancellation](../../../tests/test_completion_model_cancellation.py)、[test_completion_satellite_cancellation](../../../tests/test_completion_satellite_cancellation.py)：取消传给真实模型/设备接线，未确认终态不假报成功；[test_qq_queue_processing_fence](../../../tests/test_qq_queue_processing_fence.py) 核对未接纳输入仍排队。以上 fixture 不代替外部设备强停或生产网络验收。
