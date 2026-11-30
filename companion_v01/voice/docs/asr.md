# 文件识别与实时 ASR 的事实边界

返回[语音地图](../README.md)。ASR adapter 负责提供商协议与归一化修订；Host/VoiceCore 负责输入轮状态、final/commit 唯一性、journal 重放与记忆投影。识别过程、早期候选、最终转写、模型回复分别结算；打开麦克风连接不等于人已说话，partial 也不是最终用户消息。

<a id="local"></a>
## 文件输入、共享本地服务与缓存

[LocalTranscriptionService](../asr/local.py) 由 [ServiceFactoryMixin](../../engine_services/service_factories.py) 按需创建复用，持有唯一实例级 `_whisper_model_cache`。模型键是 model_size/device/compute_type/download_root；参数归一化、准备音频和识别委托 [services/asr_business.py](../../../services/asr_business.py) 加载的业务库，不复制模型实现或另启一套缓存。此字典不是跨进程缓存或全局并发锁。

业务库绑定与启用模型可见文件转写插件是两件事；本地语音入口可使用随发行版提供的库，不因调用共享库就安装/启用插件。库缺失或依赖不可用保留 `asr_business_missing/unavailable`，不让可选转写功能的缺失假装识别成功。

[HTTP /asr](../../routes/voice.py) 负责 multipart 与上传边界：接受 file/audio，超当前 `ASR_MAX_UPLOAD_MB`（默认 20 MiB）返回 413，少于 512 bytes 返回 audio_too_short，缺文件/解析失败单独处理。该大小检查在读取上传 bytes 后发生，不宣称底层流式内存上限。文件名后缀只用于安全临时命名，支持既有音频/容器后缀，未知值按 MIME/默认后缀收敛；不把用户原路径当写入位置。

HTTP 选择已配置 OpenAI-compatible adapter 时，结构化返回失败原样返回；只有实际调用抛异常才记录 provider fallback 并进入本地路径，不把所有远端失败统一重试本地。本地优先使用既有 local_media_executor；否则在临时目录中准备音频、调用 FFmpeg/共享库与 cached model，再返回真实转写和语言/时长。归一化语言/模型/device/compute 及降级状态仍由共享库解释，原输入 bytes 不被修改。QQ、材料与桌面消费者的权限/句柄读取各留在原入口，不由本缓存授予。

<a id="providers"></a>
## 实时提供商快照

[providers.py](../asr/providers.py) 从一个 Bot 设置快照构造 `VoiceASRProviderResolution`，由 [runtime/service.py](../runtime/service.py) 接入。当前 Fun-ASR 实时入口默认关闭；缺 DashScope key/host 分别返回 missing_config，构造参数 TypeError/ValueError 为 invalid_config。ready 必须同时有 adapter，不能只看 status 字符串。

实际客户是 `AliyunFunASRRealtimeClient`，对外包成 `OpenAICompatASRAdapter`；保留配置的 model、audio format、sample rate、词表及静音阈值，semantic punctuation 与 heartbeat 在此关闭。敏感值只进既有客户端参数，不写公共原因/记忆。这里不把关闭/缺配置偷偷改为另一个实时提供商。

<a id="bridge"></a>
## 提供商修订到单一 Host 输入轮

[VoiceASRSessionBridge](../asr/bridge.py) 由 [runtime/coordination.py](../runtime/coordination.py) 构造，绑定 voice_turn/audio_stream 和 event factory；自身不调模型、不保存音频帧。open 必须有身份和合法 message/interaction disposition；同轮同流 duplicate，不同流 conflict。

归一化 PARTIAL、STABLE_CHECKPOINT、FINAL 分别发 `voice.asr.partial/checkpoint/finalized`，带 stable_text、unstable_tail、修订号和已有语言/置信度/替代修订证据。final 被 Host 接受后再请求 commit，只有 authoritative finalized/committed 状态可推进。事件回执按原 provider_receipt 或修订内容生成稳定标识，final 重放不重复生成用户消息/待处理命令。final-only 提供商不能伪装成已流过 partial。

真实 provider failed/cancelled 经对应 Host 事件保留 reason、retryable、provider status 和安全摘要；桥接接受只表示这些观察成功进入 Host，不把“已记录失败”解释为识别成功。未 open、非法 update/quality、终局后冲突均显式失败。

声学 interruption 必须来自客户端确认的活动及非负 audio_clock，并绑定当前 playing 单元；没有活跃播放时只是无需打断。普通新消息仅在 commit 后按配置取消旧响应，重叠发声继续交给语义控制器。speech_without_transcript/unconfirmed_acoustic_activity/utterance_discarded 取消可能转成当前 suspected interruption 的 false_positive；不根据单纯连接建立生成打断事实。

<a id="turn"></a>
## PCM、早期候选、finalize 与取消

[VoiceASRRealtimeTurnCoordinator](../asr/realtime_turn.py) 持有本轮 session、唯一 finalize task、latest candidate 和 settled result；[PrivateVoiceCoordinator](../runtime/private_session.py) 在原入口包装主人私人会话协调，不由 ASR 决定共享记忆身份。

- open 只尝试一次，先打开 Host 输入轮，再打开 adapter session。复用 call-scoped session 必须显式 retain 且支持 commit_turn；不支持时明确失败，不重新建一套假持续会话。
- PCM 接口委托 `PCMStreamNormalizer` 核对格式、序列和音频时钟；重复帧不重复交给提供商，无输出的缓冲帧返回 pcm_frame_buffered。无 normalizer/输入非法保留原因；非法 PCM 尝试取消原 session，清理失败影响 retryable。
- 传输层的[protocol.py](../realtime/protocol.py)限定首帧输入描述：s16le/f32le、整数采样率 8000..192000、声道 1..8；单个实时二进制帧上限 1 MiB，由实时入口执行。ASR 不绕过这些限制，序号/时钟规范化仍归共享 PCM 组件。
- Host 接受的 stable checkpoint 还须 `control_significant` 且稳定正文非空，才提供带原 turn revision 的 early candidate，仅供不可播放的推测工作；模型不能把它当 final 用户消息。部分转写、无稳定正文和重复 checkpoint 不制造最终提交。
- finalize 前先 flush PCM tail，只有成功才启动唯一 task。单轮调用 session.finalize；持续通话调用 commit_turn，不关闭共享提供商。再次 start/settle 使用已有 task/result，不重复远端终结。
- settle 用 shield 等待同一个 finalize task，取消等待者不隐式取消远端任务；显式 cancel 才取消并 gather 未完 finalize，再调用 session.cancel，保留真实取消失败。finalize 开始后拒绝继续 feed。
- 只有包含 FINAL、Host 已 committed 且 disposition=message 的成功结算才触发 response starter。interaction 不凭空生成回复；finalize pending 时保持捕获/候选态。provider open/feed/finalize/cancel 异常均转明确阶段原因，不给空文本成功。

当前轮响应取消经 bridge 发真实 cancel_requested，并要求原 interruption runtime driver 推进命令；缺 driver/驱动失败返回可重试失败，不能仅发事件就宣布播放已停止。实际音频/控制终态仍由[播放回执](synthesis_playback.md#receipts)确认。

## 验证入口

| 机制 | 可复验测试与关键断言 |
|---|---|
| 文件业务库、原音频与缓存 | `tests.test_file_asr_consumers`：缺库降级、真实 ASGI 文件识别、同参数 model 对象复用、原 bytes 不变、不从临时目录泄露路径 |
| 实时配置 | `test_voice_runtime_asr_provider`：关闭、缺配置、invalid、实际 adapter 参数 |
| Host 修订投影 | `test_voice_runtime_asr_bridge`：partial/checkpoint/final 只形成一条 user voice、final 重放无新增投影、final-only 不伪造 partial、真实声学活动绑定播放单元 |
| 候选/慢 final/PCM/复用 | `test_voice_runtime_asr_realtime_turn`：pending final 只有 checkpoint 投影；结束后才有 user message；两轮使用一个 session 的 commit_turn；取消与输入错误 |

测试定义及关键断言是机制依据，本次文档整理未运行这些业务测试。外部实时服务、真实音频设备、断网与客户端录音验收须在相应环境补做。
