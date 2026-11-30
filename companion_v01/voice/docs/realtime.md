# 实时语音协议与传输

[模块地图](../README.md)说明 ASR、Host、生成、合成、播放与持久投影的完整链路。本专题负责 WebSocket 输入/输出和归属，不重新决定身份、记忆作用域或播放事实。

<a id="entry"></a>
## 鉴权、版本和入口

[routes/voice.py](../../routes/voice.py)先按 AdminWriteAuth 与主人私聊策略鉴权；策略启用且鉴权失败时以 1008 拒绝。受信工厂解析角色并 stamp desktop 身份，将宿主生成的 `conversation_ref` 放入不可变请求；此字段不从客户端 JSON 解析。共享主人作用域的恢复工厂在原 turn coordinator 的 `voice_recovery` 租约内执行，因为 journal 恢复也可能写投影。具体身份/兼容模式仍归路由与私人会话策略，不能把首帧里的 profile/session 当作授权。

[dispatch.py](../realtime/dispatch.py)在已授权连接上 accept 一次并读取首帧：`client.call.open` 选择持续通话，其余交给单轮入口自行校验。两种入口共享[protocol.py](../realtime/protocol.py)类型和解析，但保留独立状态机：

- 单轮 `client.open` 必须 protocol_version=1；持续 `client.call.open` 必须版本2。整数不接受 bool。持续 open 复用输入规格校验，丢弃首帧 turn/stream ID；之后 `client.turn.start` 要求自己的非空 `voice_turn_id` 与 `audio_stream_id`，版本省略默认2。
- profile/conversation/session 和角色、语言字段按长度/控制字符校验。输入为 s16le/f32le、8000–192000 Hz、1–8声道；输出省略为 text_only，音频模式用 playback 的既有常量，协商音频模式而无 channel 则失败。
- ready 返回实际 provider、voice_session_id、输入规格、归一化 s16le/16000Hz/单声道，以及是否需要 ACK、支持的 duck/resume/stop；工厂 unavailable/异常、类型不符、open 失败都给真实原因，不伪造 ready。

<a id="input"></a>
## PCM 输入与 finalize

[turn_input.py](../realtime/turn_input.py)和[call_input.py](../realtime/call_input.py)每次只保存一个待消费音频头。`client.audio` 提供非负整数 sequence/audio_clock_ms（不接受 bool），随后二进制帧消费该元组；没有头、头尚未消费、超过1MiB或 finalize 已启动各自拒绝。PCM 的顺序/重复识别归原 ASR coordinator，传输层不另建转写状态。

endpoint 先要求没有悬空二进制，再调用 `start_finalize_pcm`、发送 finalizing 并建立后台 settle task。重复 endpoint 回 duplicate，不重复提交输入。协议的 `settle_finalize_with_timeout`只共享 wait_for 超时后尝试 cancel 的动作；两入口仍传自己的超时/原因、处理各自失败文案（当前 finalize 默认12秒）。输入空闲检查当前为45秒，只在输入轮活动且未 finalize/final 时启用，不是整个电话或播放的总时限。

接收、finalize、delivery wait 并发等待，但事件循环串行处理完成事件；同批完成时先处理 finalize，再交付，再接收。final 缺失、provider 失败与回复启动失败分别可见。识别 final、输入 commit_status、回复 response.status 是不同事实，不把识别文本当成已经生成或播放。

<a id="sessions"></a>
## 单轮与持续通话的归属

[turn.py](../realtime/turn.py)拥有单轮 request/coordinator/pending_audio/各 task 和 channel；input/delivery mixin 共享这些字段。无音频交付的单轮在 final 后结束；有 channel 的单轮继续等待回复终态。

[call.py](../realtime/call.py)拥有整通电话、当前唯一输入轮以及各轮独立 delivery channel/task/owner 表。前轮输入 finalize 后清空 current_request/coordinator，电话可接受下一轮，同时旧回复继续交付。新输入开始不重建提供商会话；多轮复用归 [runtime/sessions.py](../runtime/sessions.py)。当前输入存在时拒绝第二次 turn.start。兼容已有输入事件时，`_matches_current_turn`允许省略 voice_turn_id，若提供则必须等于当前轮；不能把这个兼容规则扩展为任意轮回执路由。

区分 transport session/voice_session_id、voice_turn_id、audio_stream_id、转写 turn_revision，以及 Host 的 conversation_generation/response_generation。后两者是语音状态版本，不是桌面设备连接 epoch；此协议没有另造一个 client epoch 授权字段。流输入 sequence 也不是播放完成或记忆版本。

<a id="delivery"></a>
## 音频、控制与真实播放确认

[events.py](../realtime/events.py)只构造展示/控制/音频帧：[turn_delivery.py](../realtime/turn_delivery.py)和[call_delivery.py](../realtime/call_delivery.py)先发 `server.speech` JSON（delivery/turn/response/speech_unit ID、ordinal、text、媒体类型、byte_length、binary_follows），紧接音频 bytes，再 `mark_sent`；控制先发送 control/command/delivery ID 与 resume/interruption 字段，再 `mark_control_sent`。发送确认失败终止传输，不声称播放完成。

`client.playback.enqueued/started/completed/interrupted/failed/control_ack`交给 [playback/receipts.py](../playback/receipts.py)及控制回执校验，enqueued 不能早于 sent。持续通话按服务端 `delivery_owners`/`control_owners`找到原 voice_turn，而非使用 ACK 中声称的当前轮。旧轮 ACK 只能结算旧回复、删除旧归属与回调，保留新输入、pending_audio 和新 channel；未知 owner 拒绝。

最终 `server.response.completed/failed`取 channel 的真实 outcome，并单列 delivery_status、speech 与失败原因。candidate_ready 永远标 speculative=true/playable=false。partial/checkpoint/final 在单轮使用 `server.*`，持续通话使用 `server.turn.*`；保留各自旧事件格式，不统一改名。展示先由生成侧暂存，只在 VoiceCore 接受相应结果后提供；interaction 终态必须在 ASR final 之后发送，即使语义 worker 更早完成。

<a id="cancel"></a>
## 取消、断线与清理

单轮 cancel 在 final 前取消输入；final 后若接了 channel 则调用并等待 `cancel_response`，失败/异常只发 failed，不先发 cancelled。持续通话 `client.response.cancel`必须命中目标 channel，等待目标取消后只关闭该回复，保留电话；`client.call.close`取消活动 finalize/输入、关闭各 channel，再按是否存在活动输入选择 call.cancel 或 finish。

[call_lifecycle.py](../realtime/call_lifecycle.py)集中清理 receive/finalize/delivery 与 retired tasks、原轮 owner、channel 和未关闭的 call。两入口在 shield 清理后继续向外抛父任务 CancelledError。wait_activity 失败给可观察终态，不反复 rearm。断线清理部分关闭异常按实现尽力处理；metrics 的一次性 ok/closed 记录不是设备已停止、语音已播放的证明。

## 验证入口

- [传输契约](../../../tests/test_voice_realtime_transport_contract.py)：异步取消先结算、取消失败无成功回执、delivery wait 失败、父取消清理后传播、旧 ACK 不污染新输入。
- [持续通话](../../../tests/test_voice_realtime_call_route.py)：两轮复用、重复 endpoint、interaction 终态、目标取消与断线；[单轮路由](../../../tests/test_voice_realtime_route.py)覆盖打开/输入/终态。
- [模块边界](../../../tests/test_voice_realtime_boundaries.py)覆盖惰性公共别名及直接实现导出。真实麦克风、声卡和外部 ASR/客户端播放需另做端到端验收。
