# 语音开发地图

这里负责共享 TTS/ASR 接入、实时语音运行、播放回执和语音持久事实。按任务进入机制专题，再核对实际实现与消费者。

## 按问题定位

| 要改什么 | 先读 | 主要入口与交接 |
|---|---|---|
| 提供商、声线、text/say/style、固定 QQ 回复配音 | [合成与播放](docs/synthesis_playback.md) | [policy.py](policy.py)、[tts/providers.py](tts/providers.py)、[tts/service.py](tts/service.py)、[tts/connections.py](tts/connections.py)；角色声音声明来自 [characters](../characters/README.md)，提示正文在 [prompts/context/speech.py](../prompts/context/speech.py) |
| 文件识别、本地模型缓存、实时识别与早期候选 | [ASR](docs/asr.md) | [asr/local.py](asr/local.py)、[asr/providers.py](asr/providers.py)、[asr/realtime_turn.py](asr/realtime_turn.py)；HTTP/材料入口、共享 ASR 适配器 |
| 单轮/持续通话、PCM、断线、播放传输归属 | [实时协议与传输](docs/realtime.md) | [realtime/dispatch.py](realtime/dispatch.py)、[realtime/turn.py](realtime/turn.py)、[realtime/call.py](realtime/call.py)；[routes/voice.py](../routes/voice.py) 与客户端 |
| 语音模型生成、流式文本、候选验证、取消/恢复 | [生成与推测](docs/thinking.md) | [thinking/executor.py](thinking/executor.py)、[thinking/stream_bridge.py](thinking/stream_bridge.py)；[Agent](../agent/README.md) 与后台任务 |
| 会话快照、命令和有序投影 | [Host 装配与推进](docs/host_assembly.md) | [host/runtime.py](host/runtime.py)、[runtime/assembly.py](runtime/assembly.py)；VoiceCore 状态机、执行端口和 journal |
| Bot 服务复用、初始化失败、关闭排空、共享私聊 | [运行与生命周期](docs/runtime_lifecycle.md) | [runtime/service.py](runtime/service.py)、[runtime/lifecycle.py](runtime/lifecycle.py)、[runtime/private_session.py](runtime/private_session.py)；[Bot](../bots/README.md)、[私人作用域](../conversation/private/README.md) |
| 重启后的事件、命令回执、音频制品与未知结果 | [持久台账与制品](docs/storage_ledger.md) | [storage/journal.py](storage/journal.py)、[storage/artifacts.py](storage/artifacts.py)、[storage/files.py](storage/files.py)；执行器恢复与 MemCore 投影 |
| 合成慢、取消后结果、已发送但未播放、旧 ACK | [合成与播放](docs/synthesis_playback.md) | [tts/scheduling.py](tts/scheduling.py)、[playback/channel.py](playback/channel.py)、[playback/receipts.py](playback/receipts.py)；Host 持久确认与真实客户端 |

## 普通文字配音与文件识别

```text
Agent/replies 的 text、say、style
  → QQ reply_audio / petdesk audio / HTTP TTS
  → tts/providers、connections 解析服务绑定和声音选择
  → tts/service → 插件服务租约、Broker、预算与取消 → 合成音频
  → 渠道准备并实际发送，或客户端实际播放
音频材料或 HTTP 上传 → 材料/路由边界 → 共享 ASR 适配器或 asr/local → 识别文本
```

QQ 主角色已选回复走固定 reply TTS 入口，保留 profile/会话/角色/可信 actor；它与普通工具和 HTTP 配音的准入用途不同，停用、撤销、schema、预算及音频校验仍有效。声音选择不是另一份配置保存，合成也不等于上传、发送或播放完成。提供商配置见 [capabilities](../capabilities/README.md)；输出解析归 [replies](../replies/README.md)，实际 QQ 发送归 [QQ](../channels/qq/README.md)，桌宠交付归 [桌面通道](../channels/desktop/README.md)。

## 实时单轮与持续通话

```text
routes/voice 鉴权与工厂 → realtime/dispatch 选择 turn/call → runtime 复用/装配
  → ASR 输入 → Host 持久记录后推进快照 → thinking 模型流与文本制品
  → TTS 后台合成与音频制品 → playback offer → realtime 传输 → 客户端播放 ACK
  → Host projection outbox → runtime/events → MemCore
```

HTTP/WebSocket 可信身份与主人恢复租约沿路由和原会话协调解释；realtime 不重新选择记忆身份。识别候选、最终转写、模型生成、合成完成、传输和播放终态各有独立事实，服务端记录与 fence 核对旧轮/晚到回执。

## 本地 GPT-SoVITS 启动与维护

Irodori 的独立服务配置、启动/就绪、caption 与连续分组边界见[集成指南](../../docs/irodori_tts_integration_v1.md)；当前提供商接缝仍归[合成播放](docs/synthesis_playback.md)。部署和音质实验记录与现行指南分开，保存配置不代表服务重载或已听到声音。

[共享启动器](../../scripts/akane_voice_runtime.ps1)负责已配置本地 API 的准备与复用，不负责声线模型实现。启动入口、显式参数与 `PrepareOnly` 的写入边界见[本地测试档指南](../../docs/akane_pure_local_test_profile.md)；历史 `local-test` 桌面快捷方式名称不是当前启动档权威。

- 根目录来自显式参数或 `AKANE_GPT_SOVITS_ROOT`，不扫描模型目录；新服务使用该目录自带解释器和原 `api_v2.py`，仅监听 loopback。同端口互斥，其他服务占端口则拒绝，新启动失败只清理本次进程。退休旧 PID 前核可执行文件和命令片段；已存在 API 的复用只核 `/openapi.json` 含 `/tts`，不是该进程归属、声线、合成、播放或最新适配已加载的证明。
- [薄启动适配](../../scripts/launch_gpt_sovits_api.py)加载配置目录原 API，保留上游推理权威。支持时以 PyTorch 装饰器在生成器每次恢复执行时进入 `inference_mode`，yield、close、throw 时退出，不把线程上下文挂在外层异步请求；不支持时保留原调用。
- 事件循环中受管合成的主动清理请求在无活动生成器后延迟连续空闲 10 秒；下一次受管合成取消计时。失败请求清理也须等待其他活动生成器结束；无事件循环的同步／工作线程调用保持原即时清理。Python 自动 GC 不变，活动计数不是 GPU 串行锁，也不增加并行推理或复制模型实现。延期清理的维护异常只记固定 reason，不改变其他即时原清理分支的异常契约。
- 已运行服务仍可能被复用，源码保存不等策略重载；变更服务需另核进程归属与操作授权。API ready、WAV 就绪、客户端开始播放和用户听感分别验收；单机冷／热样本不作端到端延迟或固定性能收益保证。

验证入口：`tests.test_voice_runtime_launcher`、`tests.test_gpt_sovits_idle_cleanup`、`tests.test_gpt_sovits_inference_mode`；前两类使用临时进程／HTTP 端口或 pipeline 替身，上下文用例在可用 PyTorch 上检查逐 yield 与线程隔离，不执行真实模型合成。真实音频和用户反馈见[2026-09-08 记录](../../docs/archive/voice_runtime_20260908/tts_idle_cleanup_repair_20260908.md)。

## 状态和边界

- reducer 的权威规格在[独立 VoiceCore 索引](../../docs/voicecore_state_machine_v1.md)；[集成入口](../../docs/voice_runtime_v1.md)连接现行机制与阶段历史，不另维护一套状态机或把旧 Slice 状态当当前装配结论。
- **runtime**：一个 Bot 的 Host/执行器/制品/播放通道缓存、初始化资源登记及关闭重试；持续 ASR 会话与输入/播放归属在 sessions 与 realtime 会话实例。私人共享由 `private_session` 接入主人会话租约。
- **host**：单会话 VoiceCore 快照、命令和 effect 端口；`runtime/assembly` 的串行包装保护事件与 drive。持久事件写失败不推进快照，投影发送失败与事件已接受分开表达。
- **storage**：journal 的 schema、事务、命令 intent/observation/完成回执、projection outbox，以及不可变文本/音频制品。磁盘命名空间仍是 `voice_runtime`。未知合成/播放不会因重启被推定成功或自动重放；播放临时音频无需变成工作台材料。
- **thinking / tts / playback**：各自任务与取消 fence、合成容量和回执确认、播放队列/控制/ACK 由其原实例与锁持有。本地 ASR 模型缓存归 `asr/local`。
- 聊天历史、工具卡片和摘要压缩归 [MemCore](../memcore_integration/README.md)；通用模型循环归 Agent，提供商实现归插件/共享 [TTS](../../services/tts_client.py) 与 [ASR](../../services/asr_business.py)。原生录音与真实播放在客户端。根 [__init__.py](__init__.py) 按需导出公共端口，读取制品不应加载实时、ASR 或生成客户端。

## 修改与验证

| 改动边界 | 定向测试模块（tests 下） |
|---|---|
| 提供商/声线/字幕与公共 TTS | test_tts_provider_selection、test_tts_client、test_irodori_integration、test_plugin_tts_service、test_qq_reply_tts_admission |
| 提示与输出消费 | test_speech_units、test_speech_format_tail、test_qq_voice_delivery、test_petdesk_bridge |
| 本地/实时 ASR | test_file_asr_consumers、test_voice_runtime_asr_provider、test_voice_runtime_asr_bridge、test_voice_runtime_asr_realtime_turn |
| Host、持久回执和制品 | test_voice_runtime_host、test_voice_host_boundaries、test_voice_runtime_durable_ports、test_voice_durable_boundaries |
| 合成、生成与播放 | test_voice_runtime_tts_executor、test_voice_tts_boundaries、test_voice_thinking_boundaries、test_voice_playback_delivery_boundaries、test_voice_playback_context |
| 资源复用、关闭与主人共享 | test_voice_runtime_production、test_voice_production_boundaries、test_owner_private_session、test_bot_runtime |
| 单轮/持续通话、传输与按需导入 | test_voice_realtime_route、test_voice_realtime_call_route、test_voice_realtime_transport_contract、test_voice_realtime_boundaries、test_voice_runtime_imports |

后端 smoke 入口为 [scripts/smoke_core_backend.py](../../scripts/smoke_core_backend.py)。按改动选择不可用、慢请求、取消/迟到回执、关闭重试、持久化故障和多轮复用等分支；隔离测试不替代麦克风/声卡、QQ/桌宠、外部提供商验收。既有迁移与基线见 [语音执行单](../../docs/archive/responsibility_reorganization_20261014/voice_responsibility_execution_plan_v1.md)，本次文档整理范围见 [精简执行记录](../../docs/plans/backend_documentation_simplification_20261107.md)。
