# 语音装配与会话状态推进

[模块地图](../README.md)区分普通 TTS 与实时通话；本篇定位 Bot 服务、会话 Host 和 effect 端口。服务资源关闭见[运行生命周期](runtime_lifecycle.md)，落盘与恢复证据见[持久台账](storage_ledger.md)。

## 公开入口与声音策略

- [voice.__getattr__](../__init__.py)按 `_EXPORT_MODULES` 懒加载真实定义并缓存同一对象；未知名抛 AttributeError，读取音频制品端口不要求加载整套 realtime/ASR/生成客户端。内部代码直接从负责模块导入。
- [policy](../policy.py)读取角色资源的 speech_output 配置，提供语言/声线策略与 Irodori caption；系统规则和示例归 [prompts/context/speech](../../prompts/context/speech.py)，text/say/style 解析归 [replies](../../replies/README.md)，不能在语音 Host 再建一套输出协议。
- `tts/providers.resolve_tts_runtime_provider` 在 speech_units_v1 且未显式 text_only 时检查角色策略；缺失返回 character_speech_policy_unavailable。Irodori 以注册 speaker 和描述型 style 工作，不要求 GPT 参考映射；其他样式需有效 profile_id 与 default_style。caption 最长80字符，归档标记、旧样式ID和非法控制字符返回具体原因，不改写模型原始意图。

## Bot 与会话装配

- [bots/assembly._bind_voice_runtime](../../bots/assembly.py)创建每 Bot 唯一 [AkaneVoiceRuntimeService](../runtime/service.py)，注入 engine/settings/state_dir、instance/bot 身份和按角色解析的 TTS 客户端。service 持有 Host/各执行器/制品/通道缓存、后台 runner、状态锁与关闭登记，不把它们分散到 mixin 中另存。
- [RuntimeAssembly._resolve_host](../runtime/assembly.py)按 canonical_conversation_id 复用 Host；构造阶段登记 `_RuntimeResources`，失败清理尚未完成则返回 initialization_cleanup_pending，不能另造第二份 Host 覆盖旧工作。
- 初始化先建 journal/replay，接入 MemCore 投影和文本/音频端口，再构造 thinking、semantic pulse、candidate、TTS、playback 执行器与命令路由。依次排 outbox、排持久命令回执、清理重启候选、恢复允许的 pending 命令、收口重启前生成、恢复生成任务；成功启用 live 命令并接回调后才发布缓存。任一步失败保留明确原因与可重试性，已造资源由 finally 清理。
- 命令路由按 command_kind 指向实际执行器；模型生成、TTS 合成、播放入队与播放控制有各自 owner。Host 的 start/accepted 不是麦克风、网络发送或客户端播放成功。

## 序列化与持久后推进

- [AkaneVoiceRuntimeHost](../host/runtime.py)持有单会话 VoiceCore snapshot，复用 voicecore.reduce_event，不复制 reducer。恢复 snapshot 校验类型、conversation/generation、policy/capability 与内部完整性后 clone；不接受其他会话快照。
- raw Host 要求调用方序列化；生产 `_SerializedVoiceRuntimeHost` 用会话 RLock 包住 accept_event、drive、outbox/receipt drain。每 Bot 的 service 状态锁、会话锁、journal 事务锁是不同边界。
- accept_event 先 reduce；未 ACCEPTED 不落盘、不发布。可序列化的事件和投影经 [HostPorts](../host/ports.py)一起 append 成功后才替换 snapshot。序列化或 journal 失败 `snapshot_advanced=false`；随后投影失败仍 accepted、snapshot_advanced=true，reason=projection_emit_failed，不能回滚事实或重做外部动作。
- [contracts](../host/contracts.py)是端口/结果契约。HostPorts 检查实际结果类型、状态、重试标志，将异常和非法结果转结构化失败；不能把 truthy 对象或空回执当成功。
- after_drive 启动具备条件的生成，finally 通知播放通道并检查私聊结算；after_observation 也在事件/投影处理后触发私聊检查，保证最后播放 ACK 没有新命令时仍能收口。

## 命令意图与恢复

- [HostCommands.drive_once](../host/commands.py)先排投影 outbox，再排命令回执；任一未静止不执行新 effects。已重放观察的这一轮返回，不把新派生命令递归执行到底；正常执行取当时 pending ID 快照，每条先持久 begin 再调用执行器。
- 成功必须是 VoiceCommandExecutionResult、outcome_known=true、有合法 VoiceEvent 观察，且携带该 command_id 的完成观察恰为最后一条。异常、非法结果、空成功观察、unknown 的 not_started 都保留未知；只有确认 outcome_known 的可释放结果才能 release。in_progress 表达活跃异步 effect，不能释放/重试，也不阻塞无关控制命令。
- [HostReceipts](../host/receipts.py)先恢复 executing：真实 not_started 才释放供后续安全执行；running 保留；成功观察先落盘再逐条 accept_event。观察 duplicate 可继续，投影未排空或持久失败立即留待恢复；最后 mark_completed。已不在 snapshot 的命令按 receipt 阶段释放或完成，不重做外部效果。
- durable 结果已保存但事件提交/终态确认失败时，恢复重放同一观察并重试确认，而非重新合成/播放。未知结果与可重试存储故障分开；succeeded、quiescent、pending IDs 和 outcome_known 必须一起看。

## 投影与聊天历史

- [HostProjections](../host/projections.py)按 outbox 顺序 emit，再 mark_projection_delivered；任一步失败立即返回当前及剩余 projection IDs，稳定重试标识。sink 成功与 outbox ACK 成功是两件事；sink 须用 projection_id 去重以处理 ACK 崩溃窗口。
- [MemcoreVoiceProjectionPort](../runtime/events.py)把 host/runtime 的 voice.* 转成 memcore event.voice.* 并保留原 target/kind，其余投影沿 typed writer。传入真实 profile/session/character/actor；失败给安全 reason/公开摘要，不泄露 provider 异常细节。
- journal 保存语音事件、命令与投影回执，MemCore 保存聊天历史/工具卡片/摘要；投影成功不等于音频已传输或已播放。共享私聊的可信作用域与租约见[主人共享私聊](runtime_lifecycle.md#主人共享私聊)。

## 验证入口

- [test_voice_runtime_imports](../../../tests/test_voice_runtime_imports.py)：懒加载与公开对象一致。
- [test_voice_runtime_host](../../../tests/test_voice_runtime_host.py)、[test_voice_host_boundaries](../../../tests/test_voice_host_boundaries.py)：持久后推进、unknown 与真实 not_started、非法端口、观察提交后异常不重执行。
- [test_voice_runtime_durable_ports](../../../tests/test_voice_runtime_durable_ports.py)：投影 ACK 崩溃、观察重放与终态确认。
- [test_voice_production_boundaries](../../../tests/test_voice_production_boundaries.py)：构造各阶段故障、缓存发布和清理重试；真实硬件/外部提供商仍需单独验收。
