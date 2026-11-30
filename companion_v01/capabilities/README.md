# 宿主能力管理开发地图

本模块保存能力配置、投影只读目录、判定调用许可，并接入 Akane 的服务适配。模型当轮工具集合由 [tools/exposure](../tools/README.md) 管理，执行沿 handler、执行服务、MCP manager、语音服务和工作流任务推进；配置、目录可见、许可和执行成功是不同事实。

## 按修改目标定位

| 修改目标 | 实现入口 | 交接与机制 |
| --- | --- | --- |
| 配置根、文件、私人分区与写入 | [configuration/common.py](configuration/common.py)、[storage.py](configuration/storage.py)、[definitions.py](configuration/definitions.py) | [配置存储](#storage)；HTTP 鉴权归 routes，Bot 通用设置归 [configuration](../configuration/README.md) |
| 能力审批模式、请求人、一次性确认 | [configuration/approval.py](configuration/approval.py)、[approval_policy.py](configuration/approval_policy.py)、[authorization](authorization) | [调用许可](#authorization)；执行器与确认入口复用 engine 的请求库 |
| Host MCP 登记、发现和工具适配 | [configuration/mcp.py](configuration/mcp.py)、[mcp_validation.py](configuration/mcp_validation.py)、[adapters/mcp.py](adapters/mcp.py) | [MCP 配置与快照](#mcp)；连接及生命周期归 [MCP](../mcp/README.md) |
| 设置目录、服务状态和回退显示 | [catalog/service.py](catalog/service.py)、[tools.py](catalog/tools.py)、[providers.py](catalog/providers.py)、[resolutions.py](catalog/resolutions.py) | [目录与探测](#catalog)；实际 provider 选择归 voice |
| 本地 provider 地址、保存与健康检查 | [configuration/providers.py](configuration/providers.py)、[provider_validation.py](configuration/provider_validation.py) | [目录与探测](#catalog)；运行使用方持有服务实例 |
| 声线文件、参考音频与情绪映射 | [configuration/voice_profiles.py](configuration/voice_profiles.py)、[voice_validation.py](configuration/voice_validation.py) | [声音配置](#voice)；实际合成/缓存/播放归 [voice](../voice/README.md) |
| 工作流文件、输入槽、预检与执行 | [configuration/workflows.py](configuration/workflows.py)、[workflow_validation.py](configuration/workflow_validation.py)、[adapters/comfyui.py](adapters/comfyui.py)、[workflows.py](adapters/workflows.py) | [工作流](#workflows)；任务、资产与恢复归 [jobs](../jobs/README.md) |
| 回环 ASR、媒体健康与上传类型 | [adapters/media.py](adapters/media.py) | [媒体客户端](#media)；客户端由 engine 工厂持有 |
| 本地 Python 能力 | [adapters/python.py](adapters/python.py) | Akane 函数声明交 `capcore_adapter_python`，目录读取同一 descriptor |

<a id="storage"></a>
## 配置存储与公开边界

- [common.py](configuration/common.py) 统一配置根：显式 `capability_config_base_dir` 优先，其次传入配置的 `DATA_DIR`，缺失保持 None。profile 文件位于根下 `<profile>/capabilities/capabilities.yaml`，Host MCP 登记位于 `capabilities/mcp_servers.yaml`；解析路径后验证仍在根内。能力与语音 HTTP 路由共用此规则。
- [storage.py](configuration/storage.py) 读取 JSON/YAML，区分 missing、invalid_config、partial_invalid_config；一个 `_CONFIG_WRITE_LOCK` 串行化同进程更新。同目录临时文件替换目标，失败清理临时文件。
- 全量设置保存保留磁盘最新 `pluginConnections` 和 `toolExposure`，防止较早读出的表单覆盖后续凭据轮换或会话偏好。私人分区通过专用 accessor 在同一锁内读改写；tool exposure 回调成功且 changed 才落盘。普通 DTO 隐去 pluginConnections、sessionSelections 和 legacyDisplayRecovery，专用 accessor 保留内部数据。
- 配置读取 DTO 与面向界面的公开条目各有用途。公开 provider/声音/MCP/工作流条目由各业务投影裁剪；私人连接、参考音频路径/文本和凭据仅供运行消费者使用。共同统计 `total/configured/enabled/byStatus` 归 common，MCP 工具数、工作流 executionReady 由业务提供。

<a id="authorization"></a>
## 调用许可与确认

[许可机制专题](docs/authorization.md) 说明可信 actor 与存储 profile 的区别、策略覆盖、请求指纹、TTL、一次性 grant 和恢复绑定。身份校验在审批/派发之前；批准动作只授权原请求，不改变请求人。

<a id="mcp"></a>
## MCP 配置、发现与快照

[MCP 机制专题](docs/mcp.md) 说明 Host/profile 优先级、坏记录诊断、历史配置兼容、公共投影身份、已确认工具元信息以及 adapter 运行代次。manager 持有连接与生命周期，tools/exposure 持有当轮展示和 adapter 缓存，本目录衔接配置与实际 client。

<a id="catalog"></a>
## 目录、provider 与显式探测

[catalog/service.py](catalog/service.py) 读取实际 handler、Python descriptor、配置 provider、工作流、MCP 和 prompt module，投影插件服务状态、审批策略、排序及计数。[configured.py](catalog/configured.py) 负责配置条目，[projection.py](catalog/projection.py) 负责公共 CapCore 字段。目录列表不授予执行权，也不替代当轮工具选择。

- 歌词可用性来自 `plugin_capability_source.list_services("music_lyrics")`，TTS 同样消费插件服务状态；可调用、实际查询成功和外部网络可用分别呈现。歌词目录读取不安装插件或发外部健康请求。[resolutions.py](catalog/resolutions.py) 显示请求/活动 provider、候选与回退原因，实际语音选择仍在 voice。
- 本地媒体客户端是读取健康状态的明确例外：`catalog/providers.py` 调用其 `capability_status()`，由客户端两秒缓存和回环 `/health` 请求提供状态。不能把整个目录读取描述成无 I/O。
- [provider_validation.py](configuration/provider_validation.py) 只接受无 URL 凭据的回环 HTTP(S) provider 地址，规范化为 origin；保存配置不执行生成任务。`check_provider_health` 是显式、有超时的检查，记录状态；Irodori 检查实际 `/akane/status`。
- [catalog/probes.py](catalog/probes.py) 仅在用户主动环境检查时按 [definitions.py](catalog/definitions.py) 的已知目标顺序探测 socket，默认单项 0.35 秒，返回 `autoEnable=False`。探测成功只表示端口可达，不自动开启服务。

<a id="voice"></a>
## 声音配置、ID 与私人样本

声音档案读写和 GPT-SoVITS 模型目录扫描归 [voice_profiles.py](configuration/voice_profiles.py)。文件路径和参考文本进入私人运行配置，公开情绪样本仅给 emotionId、aliases、音频文件名与文本长度；修改元数据时沿用同名样本已有的音频/文本配对，缺一或均缺都返回明确错误。

[voice_validation.py](configuration/voice_validation.py) 区分两条 ID 边界：

- 创建/导入/读取配置键使用 `normalize_voice_profile_id`：不安全字符转 `_`，去掉首尾 `._-`，截到 120 后再去尾分隔符；结果重复规范化不变。
- 读取运行配置与 [voice/tts/selection.py](../voice/tts/selection.py) 使用 `lookup_voice_profile_id`：只校验已存 ID 形状，长度≤120、安全字符、非 `.`/`..` 且首尾不是点，保持名称与大小写。`secret_garden`、`mytokenvoice` 是合法普通名；路径校验与凭据脱敏在各自边界完成。

实际 provider、voice 选择、音频缓存、合成和交付由 voice、插件服务及渠道持有，不由档案保存推断成功。

<a id="workflows"></a>
## 工作流预检与执行

配置保存使用 [workflow_validation.py](configuration/workflow_validation.py) 的安全相对 JSON 路径、允许的输入槽和材料句柄规则。[workflows.py](configuration/workflows.py) 将文件解析到 profile 根内，原子保存文件，检查 provider 启用、绑定、必填槽和实际 JSON 路径，提供执行前预检及运行绑定验证。

[Bot 接线](../bots/bindings/jobs.py) 向 jobs 注入 `ComfyUiWorkflowRunner`；runner 执行时重新读取当前配置并检查 provider/工作流启用与绑定，取得输入资产字节，经 `capcore_adapter_comfyui` 上传、轮询并取输出。缺输入、坏配置、失败或缺真实输出资产都返回失败；成功结果携带实际资产。`adapters/workflows.py` 只调用注入的 Protocol/callable 并用上游契约规范化结果。任务记录、资产归档、恢复和发送由 jobs/渠道负责。

<a id="media"></a>
## 回环媒体客户端

`LocalMediaExecutorClient` 由 [engine 工厂](../engine_services/service_factories.py) 创建，voice/ASR 与目录消费同一实例。端点要求无凭据的回环 HTTP；健康结果有实例锁和两秒缓存，force 可刷新。音频以字节上传，超时和服务失败保留原因，上传后缀校验也供 [本地能力宿主](../../scripts/akane_local_capability_host.py) 使用。GPU/ASR 业务在实际服务，音乐分轨/转录编排在 [music/timeline/preparation.py](../music/timeline/preparation.py)。

ASR 客户端与可选[翻唱插件](../../plugins/akane_cover_song/README.md)的 `RemoteRvcClient` 分属不同消费者；后者持有 RVC 字节协议与翻唱业务，独立媒体服务也复用该业务管线，不恢复旧宿主 `CoverSongService` 为缓存/混音权威。loopback 健康、SSH 转发和 Satellite 短任务 offer 不是同一状态：端口可达或工具声明存在不证明 ASR/RVC 推理、产物登记或 QQ 交付成功。客户端与云端交换实际音频字节，不以互认本机绝对路径替代上传。

## 验证入口

| 修改范围 | 现有测试（`tests.` 模块） |
| --- | --- |
| 配置、路径、原子写和私人字段保留 | test_local_capability_config、test_local_capability_storage、test_local_capability_modules、test_plugin_connection_settings、test_tool_cabinet_preferences |
| 目录、回退与歌词服务状态 | test_local_capability_catalog、test_capability_diagnosis、test_lyrics_plugin_service、test_bundled_lyrics_installation |
| 请求身份、审批和恢复 | [许可专题验证](docs/authorization.md#verification) |
| MCP 发现、配置与投影身份 | [MCP 专题验证](docs/mcp.md#verification) |
| 声线保存/重读/选择与 ID | test_voice_profile_id_contract、test_tts_provider_selection、test_irodori_integration |
| 媒体/工作流缺输入、拒绝、坏结果和真实输出 | test_local_media_executor、test_local_workflow_runners、test_capability_adapter_comfyui、test_host_workflow_jobs |
| HTTP 路由与装配 | test_capability_route_modules、test_backend_route_modules |

按修改边界选择测试，覆盖非法/缺失配置、并发更新、失败与重入。真实 QQ、桌宠设备、外部提供商、模型目录和 GPU 服务仍需相应环境验收。
