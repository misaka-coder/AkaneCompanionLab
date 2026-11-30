# 语音生成、候选校验与语义打断

本目录把语音事实接入现有 [Agent](../../agent/README.md) 模型循环，不拥有另一份聊天历史。[模块地图](../README.md)说明完整链路；[实时协议](realtime.md)只传输，不能把生成、发送、播放确认混为一谈。

<a id="owner"></a>
## 状态、装配与并发

[executor.py](../thinking/executor.py)组合 commands/context/scheduling/recovery/stream，唯一持有 job、running response、cancel fence、failure settlement、每轮 callback 和 RLock。[runtime/assembly.py](../runtime/assembly.py)将该执行器与 candidate/semantic_pulse、TTS/playback 接入同一命令 router；单会话 Host 外包 `_SerializedVoiceRuntimeHost`，使快照推进串行，而模型工作在线程外执行。

运行服务创建 [BackgroundTaskRunner](../../background_tasks.py)(default_workers=1)。thinking、candidate、semantic 使用各自 `voice-*-<conversation后缀>` lane：同 lane 串行，不同 lane 可并发；这不是整个会话只能一个后台任务。重复调度在锁内再次核对 job 对象/closed/running，保证一次提交；worker 完成不直接绕过 Host 写聊天记忆。

<a id="commands"></a>
## 命令、上下文与启动顺序

[commands.py](../thinking/commands.py)同步返回可持久化观察。没有 response_id 的 start 命令按 idempotency_key/command_id 哈希创建 response；speculative 必须有 candidate_id，初始不可播放。带 response_id 的阶段校验 turn_revision/response_generation，建立不可变 `_GenerationJob` 后返回 generation_started；只有 Host 已落盘并应用为 generating，[scheduling.py](../thinking/scheduling.py)才提交模型任务。

[context.py](../thinking/context.py)对 committed 输入使用 committed_projection_id，调用 MemCore `resolve_voice_projection_turn`，绑定 profile/session/角色及 voice_turn，恢复真实 source_id、turn_id、正文和时间。缺投影、缺解析器、读取异常或结果非法都返回原因，不编造记忆输入。speculative 只从指定 revision 的 stable_text+unstable_tail构造临时上下文，memcore_turn_id 留空。

`conversation_generation`、`response_generation`、source turn_revision 和 response/voice_turn ID 随观察传递；恢复 event factory 使用既有会话代次与独立 recovery session ID，不把重连/设备 epoch 当作生成版本。各任务保存创建时的 event factory、交付通知与展示 callback；旧 job 释放仅清理仍与它相同的注册，避免覆盖新轮同名注册。

<a id="stream"></a>
## 流、制品、记忆与历史事件兼容

[stream.py](../thinking/stream.py)在进入模型前及逐事件检查 cancel fence，并传入 [playback/context.py](../playback/context.py)渲染的未结算播放事实（排除自身），不暗示未播放文本已经被听见。committed 用 `process_voice_turn_stream`和原 source/turn；speculative 用 `process_voice_candidate_stream`，由 [engine.py](../../engine.py)及 [turn preparation](../../agent/turns/preparation.py)接入临时输入/输出和禁工具候选路径。

[stream_bridge.py](../thinking/stream_bridge.py)保留原流协议：

- `speech_chunk`/UI/metadata 不生成语音单元；分句权威仍是原流解析。旧 `speech_segment`按连续 index 接收，同 index/同文 duplicate、冲突或跳号失败。
- `speech_units_v1`的 speech_segment 只是展示，真正 voice_segment 经 [VoiceEventReplay](../../replies/README.md#streaming)跨阶段/终局去重。speech_mode 开新阶段；final 合并尚未接收的 utterance 音声单元，不重播已输出声音。
- 音声文本制品的 key 由 conversation ID/generation、response ID/generation 和 ordinal 计算。先通过端口写不可变制品，再提交 `voice.speech_unit.declared`；端口异常、错误类型、缺 ref、Host 拒绝均给真实失败。
- final 的 speech 与可选 memory_metadata 形成唯一 generation_completed 正文；重复同文/同元数据幂等，冲突拒绝。final_ui 不是记忆正文。Host 再沿 [projections.py](../host/projections.py)与 [runtime/events.py](../runtime/events.py)写 MemCore，不由候选或音频发送器另写一份。

final 展示先 stage，随后再检查 cancel，只有 Host 接受终局才可暴露。`_transient_final_failure`、缺 final、流异常或不可提交观察不是成功；iterator 最终关闭，清理后让 private lease结算失败输入。模型生成完成与播放完成分开，由[实时交付](realtime.md#delivery)报告实际渠道状态。

<a id="candidate"></a>
## 推测候选与最终发言校验

[candidate.py](../thinking/candidate.py)仅验证已 generated 的 speculative response，要求 candidate/response/generation/source revision/final revision 与快照一致，且源转写、最终转写、候选正文证据齐全。`execute`需已 bind Host 且开启 live commands；同 command 的相同 job 返回 deferred，冲突失败；提交失败生成 incompatible观察。

校验模型只读真实 MemCore context projection，按当前 provider protocol 选择 profile；历史不可读、提供商不可用、模型 fallback/error、非布尔 compatible都判失败/不兼容，而非默认为可采用。请求禁 native tools，只比较临时发言、最终发言与候选回复。正常完成发送带版本/候选/command causation 的 validation_result；Host 接受后推进命令并尝试正式 fallback，最终是否采用、过期或可播放由 VoiceCore 核对。

候选生成、校验、可播放和真实记忆提交是不同阶段：在 final 转写/校验之前 candidate_ready不可播放、不得发送展示或污染用户/助手对话；通过校验才可转 committed。关闭后清空 Host/任务表，晚到 callback不再提交。重启恢复对未确认候选发送 incompatible/runtime_restarted且 `start_fallback=False`，因为原播放通道已不存在，不把旧回复生成到新电话。

<a id="semantic"></a>
## 语义脉冲、迟到与失效

[semantic_pulse.py](../thinking/semantic_pulse.py)读取正在被打断的 response、speech unit、当前稳定转写及真实 MemCore 历史。播放上下文只含 delivered/playing/ducked单元，解码实际制品的 say，附 played_ms/current/full_text；缺当前单元、制品读取/解码或历史失败都形成失败事件，不能补造已听内容。

模型仅输出有限 playback/input/response directive，不回复用户、不调工具。prepare_candidate 只允许 input_action=take_over；动作枚举、confidence范围和类型均校验，保留旧 nested interaction_directive格式。不能用关键词替代语义判断，也不能把控制请求当作客户端已停止/恢复。

任务提交前、模型执行前及返回后都查 interruption仍 suspected、semantic_pulse_revision与latest_revision一致、unit仍 ducked；失效返回 skipped。Host拒绝结果时尝试 semantic_result_stale skipped，而不强推旧控制。directive/failure/skipped事件使用稳定 outcome哈希、command causation及原 turn/response版本。控制 ACK pending 不应阻塞独立 response-created→generation-started，驱动最多8轮且无进展退出。

重启前未启用 live commands 时，旧 pulse按 semantic_runtime_restarted跳过，不重新请求模型操作已消失的播放通道。若异步观察已应用、pending中已无该command，recover只返回 observation_already_applied以释放持久回执。

<a id="recovery"></a>
## 取消、失败确认与恢复

取消命令核对原 response_generation/turn revision，设置 fence并生成 generation_cancelled观察；关闭同时挡住已排队任务、晚到上下文/restore和最终展示，不宣称底层模型请求已物理中止。释放 running/job与回调也不能覆盖新注册。

生成失败由 `_GenerationFailure`保留 Host、job和同一个失败event；journal/accept尚未确认时保留清理责任，不重新请求模型。下一次 start先重试失败结算，失败仍 pending则明确返回；持久化成功但ACK丢失时重复同一event收口。close未确认失败时抛 shutdown_settlement_pending，可再次close重试，原因码经过清洗不泄漏异常正文。

[recovery.py](../thinking/recovery.py)可从真实投影恢复 job上下文，但运行装配先对重启前 generating/streaming响应提交 runtime_restarted失败，并丢弃未确认候选/旧脉冲，恢复剩余命令后再启用 live。无法核验的旧生成不会假完成、自动重跑或重播；restore本身不等于外部执行已恢复。

## 验证入口

- [thinking边界](../../../tests/test_voice_thinking_boundaries.py)：并发start仅一次、close fence/晚到final/注册保护、失败确认重试同event、journal忙时保留cleanup、重启不新调模型。
- [运行集成](../../../tests/test_voice_runtime_production.py)：候选临时且禁工具、最终转写前无播放/展示/对话写入、采用后的真实投影、重启丢弃候选与跳过旧pulse、慢任务及取消。
- [实时传输契约](../../../tests/test_voice_realtime_transport_contract.py)核对取消/旧回执边界。以上是验证入口；隔离断言不替代真实模型、ASR/TTS、设备播放和重启后的端到端验收。
