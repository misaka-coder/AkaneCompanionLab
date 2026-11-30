# 合成、音频交付与客户端播放回执

返回[语音地图](../README.md)。TTS 选择/服务负责得到已校验音频；实时合成执行器发布不可变制品；播放通道负责把已有音频交给原客户端并接收真实 ACK。**合成完成、发送字节、排入客户端队列、开始播放、播完是不同事实。** QQ 上传/发送仍归[QQ](../../channels/qq/README.md)，桌面 HTTP/SSE/实时 WebSocket 是各自消费者；本模块不以文件存在或传输成功代替播放证明。

<a id="selection"></a>
## 提供商和声音选择

[selection.py](../tts/selection.py) 解释输入/角色偏好并返回 `provider_id/voice_profile_id/reason`；[providers.py](../tts/providers.py) 结合角色声音策略形成 resolution，不保存另一份设置。

- 支持 Edge、GPT-SoVITS、Irodori、text_only 的既有别名；提供商 ID 按 `[A-Za-z0-9][A-Za-z0-9_.-]{0,119}` 校验。无指定提供商时，有 profile 倾向 GPT-SoVITS，无 profile 使用 Edge；显式未知值不静默替换。运行解析可保留未知 ID 交给已绑定插件服务判断。
- GPT-SoVITS/Irodori 缺声线返回 `requested_voice_profile_missing`；text_only 返回禁用原因而非空音频成功。声线 ID 复用[配置侧查找规则](../../capabilities/configuration/voice_validation.py)，不因正常 ID 含 secret/token 等字样而整条丢弃。
- 角色身份来自角色资源端口，语言/样式策略由 [policy.py](../policy.py) 解释，speech_output 由[角色配置](../../characters/pack_config.py)读取；系统提示规则由 [prompts/context/speech.py](../../prompts/context/speech.py) 组装。共享 [replies](../../replies/README.md) 解析 text/say/style，TTS 合成 say，不拿字幕替换发音文本。
- speech_units 的非 Irodori 样式从角色允许集合选择，不匹配时使用配置默认并保留 fallback 标记；Irodori 使用有界 caption，不把 caption 当另一条提供商选择。`tts_resolution_failure` 要求实际与请求提供商一致，保留 text_only、缺配置、未知提供商等原因；失败由渠道保留文字，不擅自换服务/声线。

<a id="speech-units"></a>
## 双文本启用与风格配置

模型提示由客户端声明 `speech_units_v1`、角色 `speech_output.enabled=true` 及有效声音策略共同决定；`scene_presentation_v1` 显式保留场景协议。`utterances[].text` 是显示正文，`say` 是配音；缺失、null 或空 say 不改读 text。表情 emotion 与声音 style 独立，组内表情可继承，style 不跨组继承。字段顺序、增量和恢复对账归[回复地图](../../replies/README.md)。

角色 `character.json` 的 GPT-SoVITS 配置形状为：

```json
{"speech_output":{"enabled":true,"language":"日语","default_style":"calm","styles":{"calm":{"profile_id":"example_calm","description":"平静柔和"}}}}
```

`profile_id` 指向当前配置作用域中的既有声音档案，不是参考文件路径。有效 default 必须在 styles 中；提示只展示短 ID/描述，不暴露档案 ID 或路径。四种风格不是固定枚举，GPT 风格选择不加载或切换模型权重。参考台词、语言和音频仍由既有档案维护。Irodori 使用角色固定声线和自然语言 style/caption，不要求这份 GPT 映射，见[集成指南](../../../docs/irodori_tts_integration_v1.md)。

安全角色读取在每次策略解析时重新读取配置；原子替换后的新提示/解析可见，不追溯改写已经生成的提示或音频。QQ在首次await前解析该回复所有选择，实时客户端则在每次出队时解析；不能承诺整轮持有同一配置快照。关闭 enabled 恢复提示选择，不撤销在途副作用。保存成功不等于目标服务、参考、权重或客户端已经可用；不要把日语档案直接绑定给仍传中文的旧入口。

QQ 双文本入口在缺 utterances 时保留文字并报 `speech_units_required`，不回退旧 TTS；完整双文本合成不传旧语音句数 cap，旧协议仍有其上限。自动文字/语音选择、发送与部分失败归 [QQ 交付](../../channels/qq/docs/delivery.md)，不能把通用 helper 可选 max_segments 当固定回复截断规则，也不能将普通服务审批当固定回复专口的必要条件。历史模型/四风格试听、用户发现9句截3句后的修正与未验范围见[第一版记录](../../../docs/archive/speech_units_20260929/speech_units_multilingual_voice_v1.md)。

<a id="connections"></a>
## 配置作用域与参考音频

[connections.py](../tts/connections.py) 只把当前配置投影为调用连接，不探测提供商、不合成、不管理独立凭据库。

| 提供商 | 投影内容与失败边界 |
|---|---|
| Edge | 当前 voice/rate/volume/pitch 设置 |
| GPT-SoVITS | 已配置 endpoint、匹配提供商的声线、语言/格式/推理参数；默认 timeout 45s，值由运行配置决定 |
| Irodori | 已配置 endpoint、匹配声线及必需的 `irodoriVoiceId`；客户端 timeout 90s |

QQ 的 `qq_voice_config_profile` 决定**读取哪份声音配置**：显式配置、主人默认，或 conversation/context/current 对应当前 profile。它不替换调用的群会话与 actor 权限。其他调用按执行 context 的 profile 读取配置。预览参数只能经宿主 private parameters 进入，并核对 voice 与预览请求相同。

GPT-SoVITS 的 `refAudioPath` 仅来自既有私有配置，向插件投影为 `voice-reference:` opaque handle 并登记在本次 issued resources；绝对路径不进入插件业务参数。提供商 disabled/missing/invalid/unreachable 与声线提供商不匹配各保留具体原因。

<a id="providers"></a>
## 消费入口、身份与分句合成

[ResolvedTTSClient](../tts/providers.py) 保存 profile/session/角色身份，在每次出队执行时重新解析提供商；Bot/语音 runtime 装配调用 `resolve_character_tts_client`。它不把创建时的声音选择永久缓存。

普通 `synthesize_tts_resolution/synthesize_speech_units` 与固定 QQ 回复 `synthesize_reply_tts_resolution/synthesize_reply_speech_units` 共用结果处理，但准入入口不同。固定回复必须是 QQ 模式、有显式 profile/session，并只从可信宿主 reply payload 投影 actor，不回填 master；普通 HTTP、桌宠和模型调用不读取该字段来取得回复权限。

分句合成先解析整条回复所有段的声音选择，再开始 await，拒绝跨提供商混合。Irodori 将同一 utterance、样式、声线的相邻段合并后按 continuous voice chunks 分块；其他提供商保持各段。合并音频要求 WAV，声道数、采样宽度、采样率一致，累计 PCM 字节受音频上限约束；空段、格式不合或中途失败不会返回伪造完整音频。最终 fingerprint 由各段真实声线 fingerprint 汇成。

<a id="service"></a>
## 插件准入与音频校验

[service.py](../tts/service.py) 普通入口调用 `EnginePluginCapabilityProvider.call_service`；固定回复入口调用 `call_reply_tts`。后者只是宿主已选 QQ 回复的固定 Python 消费入口，不接受 request_context/业务 JSON 的免审开关，不给 actor 通用能力批准。插件停用/撤销、owner-only 身份限制、schema、执行预算与取消仍有效。QQ 是否实际发语音由渠道决定，工作 Agent 的纯文字边界不变。

两入口复用同一临时音频作用域和核验：

1. 服务结果必须恰有一个 managed artifact，provider/profile 与请求相同，MIME 与 artifact 一致，artifact 来源能力与实际服务 origin 相同。
2. 句柄在当前 profile/session 或本次 transient scope 解析，拒绝失效/越域句柄。返回值分开保留实际插件 origin、提供商/声线与制品来源。
3. 音频必须非空且不超过 32 MiB。WAV 校验帧数与读出长度；MPEG/FLAC/OGG 依赖 ffprobe 核对格式及音轨；其他类型拒绝，不靠后缀宣称有效。
4. 读取前后都检查服务代次是否仍允许交付，读取后再核对取消。临时音频读取结束即离开 scope，结果不暴露普通工作台生成句柄。

caption 有长度约束且仅 Irodori 接受。`TTSServiceError` 保留 reason/status/origin 和 `outcome_known`，不要把未知提供商结果当成已确认失败后重试。

<a id="execution"></a>
## 实时合成命令与单实例状态

[runtime/assembly.py](../runtime/assembly.py) 构造 [AkaneVoiceTTSCommandExecutor](../tts/executor.py)，由 [commands](../tts/commands.py)、[scheduling](../tts/scheduling.py)、[synthesis](../tts/synthesis.py)、[results](../tts/results.py) 共享一个 `_guard`、jobs 表、Host 绑定、closed/live 标记。文本/音频端口只读/写制品；command context 校验 start_tts 形状、必需的 response/unit/制品标识及轮次字段，从既有快照提取 voice_session/turn 谱系，以执行器绑定的会话身份生成观察。它不另做播放层的完整快照归属比对。无后台 runner 时走同步合成；有 runner 时沿原 lane。

这把锁保护该执行器的内存状态，不是跨进程锁，更不是插件服务、文件发布与 journal 的统一事务。

<a id="scheduling"></a>
## 后台容量、取消与首音频

每会话最多两个已排定/运行作业，所有会话共享 `voice-tts` lane；额外命令保持 deferred。相同 command 复用同一 job，内容不同返回 conflict。没有 live client 的重启恢复不重新合成未开始的孤立单元。

- `_run_job` 合成后只驱动同一个 Host 的 `drive_once`，由原命令回执链应用观察，不直接修改 VoiceCore。取消后从 pending 删除的命令不重放旧观察。
- 仍在运行的旧作业继续占容量，不能因 pending 移除就允许无限堆积提供商调用。job 只在已有 result、journal 回执确实完成且命令已不 pending 时清理。
- `_refresh_confirmations` 读取真实 `drain_command_receipts`；快照已移除不代表持久 completion/release 已确认。派发失败、丢失 ACK、回执写失败保留 owner 以供重试。
- 分句流到达后可逐单元调度，但合成层不会把“模型首字/任务启动”计作音频首帧。首个可发送音频仍须完整制品发布，再经播放 offer 和 WebSocket 头/字节传输；本层不承诺提供商流式 PCM 首帧或实际播放已开始。

<a id="synthesis"></a>
## 不可变发布、未知结果与恢复

合成前检查关闭/取消，读取并解码 speech 制品后再次检查，再调用实际客户端。支持 `synthesize_command` 时传稳定 invocation_id、cancel 回调及 speech 协议/样式；普通嵌入端口只支持普通 say，有结构样式却无相应能力时明确失败。

音频先通过不可变 audio artifact 端口发布，再产生 `voice.tts.started/ready`，从不产生 playback 事实。发布期间关闭或旧结果晚到会被 `_audio_result` 的取消检查拦下，不能发 ready。提供商服务未确认异常或文件发布 ACK 丢失返回 unknown；普通非插件 effect 端口异常按已知失败事件处理，公开原因不带任意异常细节。

`recover` 优先复用现有 job；否则只读取命令对应的真实持久音频，使用确定性事件完成原回执。读不到/读异常为 `voice_tts_outcome_unconfirmed`，绝不因旧命令存在就宣称完成，也不盲目再次调用提供商。

`close` 禁止新效果；未开始作业变为失败观察，运行作业和未确认 journal 回执继续保留。只 drain 原回执，未结算抛 `voice_tts_shutdown_settlement_pending`，上层可再次关闭；不把发出取消请求写成已停止提供商。

<a id="delivery"></a>
## 播放 offer、队列与服务器归属

[VoicePlaybackDeliveryChannel](../playback/channel.py) 绑定唯一 Host、voice_turn、conversation 和 generation；[contracts](../playback/contracts.py) 定义音频/控制请求、结果和字段校验。runtime 仅在协商 playback output mode 时创建通道。[delivery.py](../playback/delivery.py) 在读取制品前核对快照身份、response/unit、ordinal、音频引用与 generation。

同 command、delivery_id 或 speech_unit 的重复 offer 只有请求一致才复用；冲突不覆盖记录。delivery_id 来自命令幂等键，音频带实际 sha256、MIME 与显示文本，speech 制品有 emotion 时透传；旧制品不强添空 expression 字段。

`take_outbound` 取待发请求；实时传输先发 speech JSON 头再发 bytes，成功后才 `mark_sent`。后者只置 sent 并释放本地记录里的音频字节，不推进播放事实。关闭通道不再取新音频/控制。

<a id="receipts"></a>
## ACK 次序、互斥与持久先行

[receipts.py](../playback/receipts.py) 只针对已有 delivery/control 接收客户端回执：sent → enqueued → started → completed；interrupted/failed 可从 sent/enqueued/started 收尾。未知 ID、过早/乱序、非法 played_ms/resume_token 返回结构化失败；同终态同内容 duplicate，改内容 conflict。

单个 delivery 回执有 in-flight 预留，控制回执同时预留 control 与目标 delivery，防止 stop 与音频终态并发冲突。Host 调用在通道状态锁外进行，不持锁等待持久化；预留在 finally 释放。只有 Host 接受事件或明确 duplicate 才更新本地 ACK/terminal 状态；拒绝、异常与 journal 可重试原因不丢失，不先本地成功再补持久化。Host/VoiceCore 继续负责旧轮 fence 与最终投影。

<a id="controls"></a>
## duck/resume/stop

[controls.py](../playback/controls.py) 将 Host 控制命令解析为已存在 delivery 的 control offer，经独立队列发送并等待 `client.playback.control_ack`。核对 command_id、action、applied/failed 状态、非负 played_ms、0..1 applied_volume 与有界 resume token；命令重复/冲突及终态重复规则与音频一致。控制已发送不代表效果已应用；实际 applied/failed 由 ACK 转成 Host 观察。stop 与目标音频共用回执准入。

<a id="playback-execution"></a>
## 命令路由与重启孤立播放

[AkaneVoicePlaybackCommandExecutor](../playback/executor.py) 按服务端 voice_turn 找原通道，并核对会话/generation。offer 成功或重复返回 waiting-for-client-ack deferred，不直接确认播放；通道关闭/offer 失败保留相应失败观察。

重启没有 owning channel 时结算孤立播放而非重新播放。历史最小快照只允许没有通道时的孤立结算，不能借缺身份字段路由到 live 通道。旧通道注销时只有注册表仍指向同一对象才删除，不抹掉新通道。实际 transport 的 call/turn 归属核对仍在 realtime 层。

<a id="close"></a>
## 关闭、展示与响应结果

[lifecycle.py](../playback/lifecycle.py) 先关闭发送入口，再依次结算尚未 terminal 的控制和音频；offered/sent 按 failed，已入播放队列/开始按 interrupted，未知已播时长不补造数值。正在处理 ACK 时保留可重试 pending，ACK finally 再触发关闭；失败关闭再次调用只处理未完工作。

response_outcome 从 Host 快照得出：completed 无语音单元为 text_only，全部 delivered 才是 delivered，否则 partial。状态 terminal、delivery_status、failure 与 retryable 分开；输入型 backchannel 的 interaction committed 没有音频终态可等。通知使用原事件循环的线程安全唤醒，一次 terminal notifier 不代替持久 ACK。表情展示只在 response 已完成生成、committed/playable 且未取消时释放。

<a id="context"></a>
## 未收尾播放的临时模型上下文

[context.py](../playback/context.py) 在 generation 开始时渲染其他 committed、未终局响应的真实播放观察：delivered/playing/ducked，以及报告过播放时长的 interrupted/failed。排队尚未播放不写入；只保留最近两响应、每响应末六单元，有明确省略数；say 截长和读取失败显式标记。

这不是新的助手历史。只有 delivered 表示客户端确认整句已播完；其他状态的原文不代表用户全部听见，不能从毫秒数猜听到哪些字。记忆终局仍由后续真实停止/播放回执驱动。

## 验证入口

- 选择/样式/分句：`tests.test_tts_provider_selection`、`test_voice_profile_id_contract`、`test_irodori_integration`、`test_speech_units`。
- 实际服务准入与读后撤销：`test_plugin_tts_service`、`test_qq_reply_tts_admission`；群 profile/session 不借 master，普通入口不能靠 JSON 选择回复准入。
- 合成容量/取消/未知/关闭：`test_voice_runtime_tts_executor`、`test_voice_tts_boundaries`；包括真实后台线程晚回、音频发布后 ACK 丢失及不重复合成。
- 播放：`test_voice_playback_delivery_boundaries`、`test_voice_playback_context`、`test_voice_runtime_production`；覆盖 Host 拒绝不改本地状态、锁外持久回调、同目标互斥、重启不重播与失败关闭重试。

这些是可复验入口，不代表本次文档整理运行了业务测试；真实提供商、麦克风/声卡和 QQ/桌宠播放须另做设备验收。
