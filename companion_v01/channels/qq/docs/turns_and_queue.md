# QQ 回合、持久队列与主动观察

[模块地图](../README.md)提供入站/装配入口。本专题是 [conversation](../../../conversation/README.md) 的渠道适配：持久 claim、lease、会话顺序和处理开始状态归共享队列，模型循环与消费证据归 [Agent](../../../agent/README.md)，真实发送见[交付](delivery.md)与[文字流](streaming.md)。

<a id="runner"></a>
## 回合输入、插话与停止

[QQTurnRunner](../turns/runner.py) 经 `prepare_payload` 合并原输入、服装和来源，在 `run` 的入站关联作用域进入协调器。真实 actor 来自当前 QQ user，群共享 profile 是存储身份，不替代发言人；角色域、任务发起者和主人干预权限由原协调器核对。runner 仅为已准入渠道工作签发 `_memory_qq_ref`，先移除调用者自带值，不能由 client_mode/投递坐标自证来源。

忙碌时先持久 enqueue 保留消息，再 claim/offer_steer；接受的 claim 绑定精确 turn token 续租，拒绝归还原 FIFO 并唤醒。首轮请求期间也可接纳发起者或主人追加，其他群友独立排队；工具调用后随工具结果入下一请求，普通答复后未消费项归还队列。重复已 committed 来源只返回 suppressed，旧 failed 来源不自动重新受理；内存回退仍使用原 coordinator。

停止请求只发逻辑取消。主人可停止其他发起人任务，其他人受 actor 限制；忙于他人/已收尾/空闲分别回执。停止确认不经过模型流，直接把真实 `send_reply` 结果放入 `send_result.text_result`，协调器受理和待发确认不等于已送达。

`run_unlocked` 在 `_run_stream_processor` 使用 `threading.Event`/cancellation_scope，并 shield 等待真实模型与交付线程。外层取消、重复取消均须等线程退出才释放已有会话 hold；取回线程异常后仍传播原始 CancelledError，不给慢请求添超时。同会话后继不能与尚未结束的投递重叠。

<a id="queue"></a>
## 冻结目标、处理栅栏与恢复

[queue.py](../turns/queue.py) 注册原 durable queue 的 QQ handler/batch/yield 策略，无持久队列时用共享内存 FIFO；[work.py](../turns/work.py) 只负责键、载荷和时间。工单保存当时目标/角色/来源及材料 ID，不保存 native_user_images base64；领取后按原身份最多恢复五张真实图片，不重新按新 webhook 准入。

`restore_context` 校验工单 profile/session；[recovery.py](../turns/recovery.py) 的被动恢复进一步校验 Bot self_id、会话种类/目标、真实 actor、原事件 ID，重建媒体/@但保留冻结选择。损坏或不匹配输入失败，不猜目标。旧内存 context 仍由原入口接收。

非被动回合进入 hold 后、可能产生模型/准备/发送副作用前调用 `begin_processing`。唯一前置让渡是普通 `kind=turn` 且无内部 turn_kind/request_id 的新角色输入：先恢复图片，再 `gate_pending_turn` 检查实际路线冷却；等待由原 queue.available_at 持有，prepared media 仅移交本次 payload，不写回 inbox。内部完成/插件接续及已处理任务不借冷却重投。处理已开始但结果未知不能自动 replay；恢复状态机见[共享队列](../../../conversation/docs/queues.md#processing)。

完成合批先 `prepare_completion_turn`，使用原文件目标授权和 processing scope，最后 `record_completion_delivery` 分别写模型状态、实际交付与文件回执；队列提交、模型完成、模型消费和 QQ 发送不是同一事实。模型消费由 Agent 真实请求/响应边界确认。`parent_message_recorded` 已确认入历史的 Agent 来信不再跑重复模型；显式 `agent_message` 才内部回信，普通最终正文不被旧 reply_target 捕获。

<a id="passive"></a>
## 被动记录与可重试范围

背景合批键含 profile/session/角色/client_mode/record_only，可跨同群发言人但不跨目标和记忆域。已准入消息先补引用/材料并写共享 MemCore，成功才安排主动观察。重试优先按稳定 source_id 读取第一份已写记录，核对 profile/session/角色/role，复用正文、时间和来源，不重新丰富媒体导致事实漂移。

记录失败保留工单；有稳定重放身份且次数小于 3 可延迟 5 秒再试，并允许后继绕过等待。empty_batch/mixed_batch_scope、无法稳定重放或耗尽次数明确失败，不提交为记录成功。record_only 仍入库但不触发观察。来源与记忆写入归入站/shared MemCore，不额外建立 QQ 历史库。

只有已失败的 `passive_memory_record_failed` 重试等待允许让行；普通未来可用时间和正在处理的写入仍遵守原顺序。被动维护与私人群导入以 `accepts_steering=False` 持有协调器，不能接收没有模型消费者的干预；真实消息改走原队列。pending 只统计 queued/claimed，清零不证明失败项已恢复。旧复审、修复及连接上线的先后见[2026-10-12恢复记录](../../../../docs/archive/qq_passive_memory_20261012/qq_passive_memory_recovery_v1.md)；其中隔离库成绩与重启连接不代替生产延迟、提供商缓存率或压缩阈值实测。

<a id="attention"></a>
## 主动观察的票据与身份

[attention_state.py](../turns/attention_state.py) 持有 RLock 下的票据、固定 deadline、冷却、参与者集合、dirty generation；[attention.py](../turns/attention.py) 编排候选和实际模型请求。off 关闭，engaged 仅在实际可见回复后的窗口，adaptive 可在闲置冷却外观察。新消息刷新内容不延后已排 deadline；claim 冻结参与者，运行期间只记 dirty，收尾后才给新 generation 重新计时。

窗口参与者可在尚未开始回复且协调器尚可停止时 supersede，陌生参与者不能抢占；begin_reply 与 supersede 在锁内互斥。旧任务只清理自己的 token，不清新票据/快照。忙碌/排队普通消息优先；失败或取消释放本票据，闲置失败保留冷却。实际正文/声音/文件/动作送达才标记参与，宿主错误通知与待发文字不是证据；transient 模型失败仍保留原排除规则。

观察使用已入库 MemCore 投影及 source lineage，review 指令仅当前请求，不能复制真实历史为合成消息。闲置观察清除 actor 权限字段，不继承恰巧最后说话的人；具体 engaged_followup 保留真实发起人的工具权限，但 message_addressing 仍为 observed。仅一张未@图片只登记，已有观察时才按作者/TTL绑定其精确像素；完全未解析的转发不触发观察。

选择共享子代理后，准入、排队合批、异步图片/链接准备后及再次调度前均查同一偏好，暂停主角色自动观察，背景记录照常；不因此唤醒子代理，退出不复活旧票据。明确 Agent 内部来信不受此自动观察门槛替代。

<a id="plugin"></a>
## 插件、目标续跑与后续回合

[plugin_turns.py](../turns/plugin_turns.py) 校验 HostTurnIntent、可信引用的 QQ channel/kind/角色和当前网关 profile/session，保留实际投递目标。私聊以已核对 resolved_profile 填 actor，群 actor 只来自可信引用，不把群 profile 或事件 data 提升为主人。Agent 来信用正常分句，只有明确 single_message 通知合成一条。

财经主动事件 `finance.news` 在入队前，以及 runner 执行前，均通过 [availability.py](../turns/availability.py) 调用网关只读 `self_check`；只有 OneBot 登录身份与在线状态已确认才允许进入 Agent。后台服务/插件 active 不等于 QQ 在线；离线、状态未知或自检失败返回 `qq_delivery_*`，不产生本轮模型或记忆副作用。已排队后才掉线的事件明确失败，不冒充已发送、不自动重放已开始的回合；新候选仍由插件原有重试、时效和幂等规则管理。此门槛只用于财经主动新闻，不改变普通对话、任务完成或其他插件事件。

目标续跑仅由 [GoalContinuationService](../../../goals/continuation.py) 的进程内有效 nonce 恢复真实 actor/auth；失效拒绝，内部 envelope/scope 由原目标服务控制，不成为模型事件授权。主动回合透传 turn_kind、initiative_rule_id 与 initiative_fire，手动活动没有 rule_id 也保留活动选项。执行前再次核对规则有效性，真实交付后才结算；模型完成且已有确认回复时双发语音失败不重跑整次唤醒，部分失败仍保留，见[主动交付](../../../initiative/docs/scheduling_and_delivery.md#真实投递与结算)。

[followups.py](../turns/followups.py) 通过原监督器/runner继续视觉或能力审批：视觉重查群识图开关、等待材料，真实像素可排除对应 pending，未就绪发真实失败通知而非猜图；审批恢复保留原授权 actor，用 transient 宿主事件，不伪造用户新消息。插件来源 URL 是溯源标记，不自动当作用户媒体下载请求。

## 验证入口

- [processing fence](../../../../tests/test_qq_queue_processing_fence.py)、[被动记忆恢复](../../../../tests/test_qq_passive_memory_recovery.py)：开始标记、冻结来源和失败不提交。
- [线程取消](../../../../tests/test_qq_runner_thread_cancellation.py)、[插话](../../../../tests/test_plugin_qq_inbound_turns.py)：真实 hold 到线程结束、重复取消、权限/FIFO。
- [主动观察](../../../../tests/test_qq_group_attention.py)、[主动投递](../../../../tests/test_qq_initiative_delivery.py)：固定 deadline、旧票据、身份与真实交付。
- [插件权限](../../../../tests/test_plugin_owner_permissions.py)、[目标续跑](../../../../tests/test_goal_continuation_integration.py)：私聊 actor/群拒绝与原队列接入。上述测试是对应行为验证入口，不代表已验收真实 QQ 网络。
- [财经离线准入](../../../../tests/test_qq_proactive_availability.py)、[插件回合](../../../../tests/test_plugin_agent_events.py)：离线不入队，排队后掉线不调用模型，未知状态不默认成功。
