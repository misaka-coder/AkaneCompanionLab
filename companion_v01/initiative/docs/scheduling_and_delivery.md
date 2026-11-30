# 主动唤醒的调度与交付

触发语法、规则写入和活动策略见[模块地图](../README.md)。这里区分规则到期、队列受理、实际模型执行和渠道交付四个时刻；一次提醒不因生成或排队就算完成。

## 调度与排空

[Bot 装配](../../bots/assembly.py)构造 `InitiativeScheduler`，传入与主线相同的 Store、inbox、HostTurnRequests、会话引用和活动目录；[生命周期](../../bots/lifecycle.py)启动/关闭它。[scheduler.py](../scheduler.py)默认每 60 秒轮询（可配、最低 5 秒），同一个 asyncio 锁串行化 tick。

每轮先处理活动历史决定和到期规则，再按 `(profile, session, character, channel)` 游标分页作用域、按 `(created_at, rule_id)` 分页 armed 规则；遍历到末页，没有固定总条数截断。每个 scope 先检查开关和 pending，再读取本轮事实。关联目标、版本退避和 pending 判断先于边沿求值，避免未获准入就消费条件跨越。

可观测边沿变化用 `expected_revision` 写回；保存失败或版本已变就跳过该结果。每个 scope 一轮最多成功受理一次（包括空来源正常沉默）。`close` 设置停止事件并 shield 等待循环及在途线程工作；超时返回 draining，Bot 延后关库，不将取消等待当成写者已排空。

## 排队去重与恢复

[scheduler.py](../scheduler.py)的 `_fire` 先记录 pending 决定，再准备活动来源和队列意图；意图使用 `requires_queue=True`、`turn_kind=qq_initiative`、规则号/提交时刻组成的幂等键，带版本、持久模式、下期时间表与 channel 快照。成功受理后把 item_id 绑定原决定。

- pending 挡住同规则重复提交。默认 900 秒后才查原队列；queued/claimed/processing/running/paused/unknown 继续等待，缺 item_id、服务不可用或读取异常也保留 pending。确定原条目结束或缺失才原子结算 lost 并释放未消费边沿；不以等待太久猜任务丢失。
- 失败重试默认退避 300 秒，以 `(rule_id, revision)` 隔离。已经有决定的失败经 Store 结算释放边沿；尚未建立决定的引用签发失败用同版本 `_release_latch`。只退避不释放会让条件规则无法再次跨越。
- 开关或 pending 读取失败终止当前 tick，不当作已启用/空队列。事实读取失败仅让相应事实缺席。旧独立活动 pending 由[活动兼容层](../../activities/README.md#管理与历史兼容) reconcile；新决定记录 `mode=conversation`，沿原聊天队列恢复。

## 渠道与工作会话准入

QQ 只放行 master/qq_pri_* 私聊；群聊拒绝。会话引用按原 session 或当前网关 master_qq 签发，解析不出用户就失败。经 [QQ plugin_turns](../../channels/qq/turns/plugin_turns.py)校验引用与网关真实身份进入原队列，使用真实 actor 权限；owner-only 与能力审批继续走共享权限链。

桌面使用原签名引用，经 owner_private_policy 对照真实 memory_identity；无 Agent 的历史桌面规则可以按已有真实 scope 签发桌面引用。工作 Agent 必须带宿主保存的原引用、真实 actor 与父坐标，规则/目标属于自己的 `(agent_id, agent_id, '')`；目标编号不能补身份，桌面规则也不能借 QQ 投递。

`_submit_agent_wake` 经 `asyncio.to_thread` 调用 [AgentMessageService.submit_initiative_wake](../../conversation/agent_messages.py)。消息服务按原决定构造幂等消息身份，通过 [Jobs.submit](../../agent/subagents/jobs.py) 的 `only_if_idle=True` 在原 Jobs 锁内完成空闲检查和持久受理；人类在准备期间先入队就拒绝，忙碌/暂停不转成插话。等待查询委托 `initiative_wake_is_waiting`，按原回执精确 Job 和父 owner 读取，包括历史回执解释；scheduler 不读取队头或自行解释 Jobs 编码。

## 执行前复核

[outcome.py](../outcome.py)的 `initiative_wake_is_current` 在 [QQ runner](../../channels/qq/turns/runner.py)、[Agent runtime](../../agent/runtime.py)和[工作会话输入合流](../../agent/subagents/inputs.py)中按本次真实 memory_coordinates 运行：规则存在、armed、版本相同、未过期、开关仍开、关联目标当前可执行才放行。

确认失效才结算 superseded，并释放匹配版本未消费边沿；规则/开关/目标读取失败拒绝执行但保留 pending。旧 fire 快照没有 channel 时按 QQ 含义读取。编辑、删除或关开关使排队旧唤醒失效，不中止已经在执行的普通聊天。活动来源检查可能等待外部服务，空结果会再次执行此守卫后才静默结算，防止等待期间的撤销被忽略。

## 真实投递与结算

`_note_initiative_turn_outcome` 只由实际渠道交付之后调用：[QQ runner](../../channels/qq/turns/runner.py)、[桌面 think](../../routes/think.py)、[工作 Agent driver](../../agent/subagents/driver.py)。[Agent finalization](../../agent/turns/finalization.py)保存时间线与主动理由，不把已生成/已写记忆替代送达。

`_classify_delivery` 先检查模型失败、取消和缺最终帧；这些都记 failed，即使已有部分文字。完整模型回合再消费渠道事实：

| 事实 | 结果 |
| --- | --- |
| QQ `delivery_summary.reply_delivered` 为真 | spoke；文字/语音/文件/动作任一确认回复可成立 |
| 双发一介质成功、另一介质失败 | spoke 推进本次规则；渠道原部分失败与语音原因继续保留，不整轮重发正文 |
| 未确认发送、宿主错误通知、无回复的交付失败 | failed；计划内容与 unknown 不是送达 |
| 完整回合正常空 utterances、交付策略成功且无回复 | silent，正常消耗一次触发 |
| 桌面/工作 Agent | 消费其确认展示回执，成功正文或 visible_action 为 spoke，其余成功静默为 silent |

QQ 交付事实由 [delivery/outcomes.py](../../channels/qq/delivery/outcomes.py)汇总，经 [streaming.py](../../channels/qq/turns/streaming.py)和 runner 原样传递，initiative 不重新解释 OneBot 原始发送字段。

[Store.settle_initiative_fire](../../store/initiative.py)在同一事务中关闭 pending 并更新匹配版本规则，单个决定只能结算一次。spoke/silent 累加 fire_count/last_fired_at：once→fired，persistent→armed 并保存提交快照的下一期 due/edge。实际 silent 保留非空模型备注；其他结果记录真实回执。failed/superseded/lost 只释放未消费边沿，failed 首次结算再登记同版本退避。旧版本真实结果仍写历史，但不覆盖新编辑；`completed` 仅是历史后台决定含义。

边界测试集中在[生命周期](../../../tests/test_initiative_lifecycle.py)、[原子 Agent 交接](../../../tests/test_initiative_agent_handoff.py)和[QQ 主动交付](../../../tests/test_qq_initiative_delivery.py)：包括事务回滚、旧版本迟到、读失败、竞争受理、文字成功语音失败与模型取消。完整验证入口见[模块地图](../README.md#验证入口)。
