# 对话准入、流式收尾与迟到事件

[think](../think.py)负责 HTTP 和队列适配；同一回合执行归 [Agent](../../agent/README.md)，持久输入及协调归 [conversation](../../conversation/README.md)。[模块地图](../README.md)说明装配。

## 准入与控制

`_admit_desktop_turn` 为 `/think`、`/think_once` 共同执行 JSON/对象检查、可信来源标记、PublicThinkGuard 并发/每日额度准入，再 `_reserve_desktop_turn` 保留持久输入。名额不能替代桌面身份、session queue 或工具授权。坏 JSON/非对象不占额度；queued/duplicate 返回 202 不运行模型；保留失败、异常和等待取消在准入处释放已占名额，执行接管后由对应 finally 释放。

`/think/steer` 要求原 DurableSessionWorkQueue，缺失返回 503 `agent_turn_queue_unavailable`。忙碌回合先保留输入/claim 回执，再用 queue.offer_steer 交协调器；未接收时按原 claim requeue，不能随 HTTP 寿命丢失输入。工具续接在下一请求边界取入，普通答复后的交还沿原队列。`/think/stop` 的 202 只证明停止请求受理，finalizing 返回 409。两者 actor、profile/session 均经当前身份映射，细节见[输入队列](../../conversation/docs/queues.md#steering)。

## 流式收尾

- `/think` 在插件发布和会话锁等待前输出 NDJSON `stream_start/received`；这是接收回执，不代表模型已经开始。持久 claim 在等待/执行期间续租，真实 hold 内绑定 active_turn，前台仅把 model_retry 投原工作台观察表。
- [iterate_turn_events](../think_stream.py)在同一个复制的 Context 中创建同步 engine stream，每次只以 worker 推进一步。5 秒 `turn_progress/waiting_response` 是进度心跳，不推进第二次、不创建或重放模型请求。
- 断开时设置取消事件，shield 等待正在执行的 next 排空，随后在同 Context 关闭生成器并退出取消 scope。不能在 next 未结束时抢 close，亦不能将 HTTP 断开写成 provider 已确认停止。该关闭使引擎有机会完成原记忆回合收尾，不依赖跨 Context 垃圾回收。
- `_stream_active` 收集实际 final_frame，finally 先 aclose，再 `_finish_inbound` 保存 streamed/disconnected/failed 与真实 reason；无 final 不伪造最终回复。未断开时另输出 stream_end。外层统一结算持久 reservation 并释放 guard，包括在 stream_start 或锁等待阶段被取消的情况。
- `/think_once` 使用同一 claim/hold，在 worker 调原 engine.process_turn；`_transient_final_failure` 不标记完成。响应编码失败保留 `desktop_response_encoding_failed`；response_ready 与 stream 的传输事实都不证明用户物理收到。记忆实际持久化和事务归[引擎回合](../../docs/runtime_lifecycle.md#turns)及其 owner。

## 后台完成与来信

桌面系统事件从已核验会话引用的 `profile` 填入既有 `actor_profile_user_id` / `authorization_profile_user_id`，沿用该用户的能力审批策略；`actor_stable_id` 仍为 `host:plugin_event`，事件正文不决定权限。主角色继续发往工作 Agent 时沿用这组字段，不新增审批层。QQ 事件仍按其签名引用中的真实发言人身份准入。

普通 desktop_pet 队列取得同一 turn 后，先给无需模型 followup 的 direct Job 交付产物并立即记录各自回执，再执行 remaining required 模型 Job。后者失败或撤权不覆盖已交付图片证据。每个文件继续核对准确来源 Job 授权与显式 turn 停止；单个文件失权不取消其他 required 模型。

逐 generated_id 去重保存在原 Job 交付回执：交付前先写 unknown，异常/中断不抹除 unknown 或已有 ACK；unknown/queued 不盲目补发，明确 failed/not_started 才允许补偿。queued 只证明客户端入队，stored_for_display 只证明原展示表保存。打开过的工作台会话可用 queued_delivery 接收迟到通知，无需卫星在线；其他桌面入口仍需原 ACK。持久结果与交付分层见 [Jobs](../../jobs/docs/completion_delivery.md)。

`host.agent_messages / agent.message` 仅按精确 ID 与已核验队列身份检查 parent_message_recorded。已在活跃请求边界入历史的来信，在桌面可用性判断前退休，取得 turn hold 后再核对等待期间竞争。recorded 不代表模型已答复或客户端已送达；不同 actor 的插话资格、未采集/晚到输入仍走原准入。台账见[Agent 来信](../../conversation/docs/agent_messages.md)。

## 目标续跑

目标 HostJobTurnIntent 继续进入原 desktop_pet 队列；host nonce 恢复真实 actor 并保留结构化事件，旧信封在桌面可用性重试前退休。真实桌面入站持久传递本次 actor，定时字段透传到共享 runtime guard，实际交付后才结算唤醒。目标 UI 状态变更在 workbench/goals adapter，不在 think 复制目标状态。

验证：tests.test_desktop_turn_admission（异常/取消/重复额度释放）、tests.test_desktop_chat_waits（锁前回执、单次 next、同 Context 排空）、tests.test_desktop_completion_file_scope（直送先行/撤权隔离/unknown去重）、tests.test_desktop_agent_message_dedup（真实来信台账/锁竞争/离线/来源）、tests.test_backend_route_modules、tests.test_completion_model_cancellation。
