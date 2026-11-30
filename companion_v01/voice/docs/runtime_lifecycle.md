# 语音运行、共享私聊与关闭

[装配专题](host_assembly.md)负责单会话状态推进，本篇覆盖 [runtime/service](../runtime/service.py)、[coordination](../runtime/coordination.py)、[sessions](../runtime/sessions.py)、[private_session](../runtime/private_session.py)、[recovery](../runtime/recovery.py) 与 [lifecycle](../runtime/lifecycle.py)。

## 身份与输入准入

- HTTP/WebSocket 鉴权和可信身份归 [routes/voice](../../routes/voice.py)，具体条件见[入口权限](../../routes/docs/access_boundaries.md)。runtime 接收 VoiceRealtimeOpenRequest，校验类型、关闭状态、MemCore 可用性和 ASR provider ready，不把任意客户端字段当已授权身份。
- canonical 会话键区分真实 instance/bot/profile/session/conversation/character，非法编码在创建存储前拒绝。播放输出模式额外要求 TTS 客户端与 playback/text/audio 端口可用；只有识别或文本展示不伪造播放通道。
- `_build_turn_coordinator` 创建 event factory、PCM normalizer 和 ASR bridge；播放通道按 canonical_conversation_id + voice_turn_id 唯一登记，重复活跃轮 conflict，保留原通道。构造失败尝试关闭自己所建通道，只有真实关闭成功才释放；旧通道终态通知以对象身份比对，不能删除同键替代通道。
- 关键发布/登记位置重查 service._closed，异步 provider 开启或慢构造后不能把资源重新塞进已关闭服务。服务不可用与请求非法分别给明确结果，不制造 ready。

## 持续通话归属

- `open_call` 为异步开启计入 `_opening_calls`；成功需服务仍开放且 provider 支持 supports_turn_commit，才交给 AkaneVoiceRuntimeCall。否则取消未认领 session；取消失败留 `_unclaimed_asr_sessions` 与原 event loop/future，由关闭重试收口。
- call 复用一个 provider ASR session，逐轮创建 coordinator。新轮必须与初始请求的 profile、conversation、session、disposition、language、character、PCM 格式/采样率/通道、output_mode 和 host 签发 conversation_ref 一致；输入轮未终结时拒绝第二输入，voice_turn_id/audio_stream_id 不复用。
- `cancel_response` 只针对服务端记录的轮；`release_response` 在响应持久终态后移除 lookup，不凭传输结束提前删除事实。finish_call 成功才关闭；cancel 仅 cancelled/duplicate 才清理会话状态，未确认取消不能写作已停止。
- ASR 最终转写、模型候选、合成完成、offer、传输与客户端播放 ACK 各有事件与 owner；call/turn 的网络接收与实际发送归 realtime，播放队列与归属核对归 playback，不由 service 推测已听到。

## 主人共享私聊

- `_prepare_runtime_context` 仅在 owner_private_policy.resolve(payload).shared 时接入 PrivateVoiceLease/Memory；canonical journal 加 `_owner_private_v1` 隔离已丢弃的旧桌面历史，防止旧 journal replay 入共享 QQ 历史。真实记忆/身份策略见[私人作用域](../../conversation/private/README.md)。
- PrivateVoiceMemory 捕获可信入口 payload；后台写投影、resolve turn、build context 都在同一 policy.scope 中执行。用户语音投影标 desktop，首次成功而非 duplicate/already_completed 的 user/assistant 投影才记活动；投影成败不改造授权。
- PrivateVoiceCoordinator 在 open 前登记输入、获取原主人会话协调租约，open 异常/失败结算该输入。重叠输入复用同一租约，避免 barge-in 等待自身播放；空闲通话不持续阻塞 QQ/桌面文字。
- lease 用 async 锁管理 hold、RLock 管 turn 集；只有投影/失败或输入终态已满足且 thinking executor 无该轮活跃工作时 settled。播放 ACK 可经 after_observation 触发结算；租约 close 仅在 workers 停止且通道关闭后调用，不把请求取消当真实排空。

## 恢复与响应启动

- `RuntimeRecovery._recover_pending_commands` 只驱动允许恢复的生成启动/取消、TTS、入队播放、semantic pulse、候选验证；不支持命令返回明确 unsupported，pending IDs 重复而无进展返回 stalled，不能无限循环或盲目重播。
- `_start_response_generation` 按 snapshot 的 response/pending 事实判断：generating 交真实执行器；completed 返回完成；失败/取消/丢弃且无 pending 返回 terminal。候选验证仍异步可返回 started；streaming/generated 的有效 commitment 沿既有流程继续，started 不是最终回复或播放成功。
- 重启恢复按[装配次序](host_assembly.md#bot-与会话装配)先重放 journal/排回执再启用 live；无法确认的旧生成、TTS 或播放沿各执行器的恢复原因收口，不以目录或缓存变化作再次执行授权。

## 停止排空与重试

- `RuntimeLifecycle.close` 用独立 shutdown_guard 拒绝并发/重入假完成；第二关闭在第一仍执行时返回 degraded、shutdown_in_progress、retryable。首次在 service 锁内关闭新准入并把缓存资源移入 `_shutdown_resources`，连同 `_initializing_resources` 留存；耗时的外部清理在 service 状态锁外进行。
- 先关闭通道、再各执行器，再 background_tasks.close(timeout=10)。10秒是本次等待窗口，返回 false/异常仍是 shutdown_incomplete；检查尚在 open 的 call 和未认领 ASR 取消，全部无故障才释放私聊 lease。单项失败不跳过其他清理，失败对象留待重试。
- 状态只有无失败才 stopped，否则 degraded 且列出去重失败原因；重复 close 不会因为缓存已清空就谎报 stopped，已完成则返回 already_stopped。
- 初始化失败 cleanup 保留未关执行器及 pending_background，按该会话 lane 等待0.1秒；未排空不释放 lease、不允许构造覆盖。wait_idle 只观察后台工作，不等同客户端播放完成，也不停止任务。

## 验证入口

[test_voice_runtime_production](../../../tests/test_voice_runtime_production.py)、[test_voice_production_boundaries](../../../tests/test_voice_production_boundaries.py)覆盖 Host 复用、并发关闭、慢开启、部分初始化失败、旧通道通知、未认领 ASR 与私聊 lease 释放；[test_owner_private_session](../../../tests/test_owner_private_session.py)覆盖共享会话。应分别验证失败、取消未知、晚到回调、多轮复用与关闭重试；隔离断言不能代替真实麦克风、声卡、网络和客户端播放验收。
