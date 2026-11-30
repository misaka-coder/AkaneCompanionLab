# 后端开发地图

先按要改的能力读本地地图，再沿其中的实际调用链定位文件。[按任务导航](../docs/DEVELOPMENT.md)包含前后端共同入口，[项目总图](../docs/PROJECT_MAP.md)提供全仓定位；本页集中说明后端归属。

文档以模块地图和关键机制专题为主。按任务读取职责、状态归属、交接约束与验证入口，再核对源码与测试。维护方式见[开发文档规范](../docs/reference/development_documentation.md)。

## 跨模块机制

- [引擎与后台生命周期](docs/runtime_lifecycle.md)：回合 Context、写入者排空、同步 lane 与 asyncio 后续任务。
- [共享原语](docs/shared_primitives.md)：分页绑定、观测统计、文本脱敏、时间估算与安装产物审计。
- [搜索选型与协议](docs/search_providers.md)：选型快照、凭据配对、REST 客户端与错误边界。

## 启动与一次请求

```text
launch_akane_memory_v01.py → app:app → host/application
  → host/bootstrap + registry → bots/assembly → BotRuntime
  → engine：创建本 Bot 的共享服务、绑定现有 mixin
  → bots/http + host/application：绑定 HTTP/QQ/卫星入口

HTTP 或 QQ 消息 → 对应 routes / channels
  → conversation：原入队、顺序、插话与恢复
  → engine.process_turn[_stream] → agent/runtime：同一个回合主线
  → prompts / memcore_integration / model_runtime / tools / jobs
  → replies → 渠道 delivery：实际文字、文件、语音或桌面事件
```

这些模块不是每次请求都顺序经过的流水线。指令、背景群消息、设置读写和任务回执各在真实入口分流；具体见对应地图。Host 组织多个 Bot；每个 Bot/engine 复用自己的服务对象，公共类型或包导入不创建第二套业务状态。

## 按职责找模块

| 要改什么 | 地图 |
|---|---|
| 应用装配、多 Bot 登记、启动和关闭 | [host](host/README.md)、[bots](bots/README.md)、[instances](instances/README.md) |
| 引擎依赖、共享服务或 HTTP 接口 | [engine_services](engine_services/README.md)、[routes](routes/README.md) |
| QQ 消息/指令/图片来源、排队与交付 | [channels/qq](channels/qq/README.md) |
| 桌宠请求、附件、连接与回执 | [channels/desktop](channels/desktop/README.md)；共享模式/能力协议见 [channels](channels/README.md) |
| 会话排队、插话、持久入站或主人私人共享 | [conversation](conversation/README.md)、[private](conversation/private/README.md) |
| 协作房间、成员可见区间、桌面 P2P 总览 | [collaboration](collaboration/README.md)；真实入站和普通回复仍归原会话 |
| 模型回合、工具循环、停止或子代理 | [agent](agent/README.md) |
| 跨回合目标、可选清单、修订与模型管理 | [goals](goals/README.md)；自动调度仍归会话/Agent，目标不代替 Jobs |
| 非阻塞澄清问题、选项、持久回答与修订 | [questions](questions/README.md)；真实人类回答由原会话队列/插话边界受理，不充当工具审批 |
| 工具定义、发现、参数准备、调度和结果 | [tools](tools/README.md) |
| 持久任务、恢复、完成通知或消费回执 | [jobs](jobs/README.md) |
| 命令进程、输出、执行策略或桌面执行适配 | [execution](execution/README.md) |
| 开发项目选择、源码读写/搜索、补丁 | [project_workspaces](project_workspaces/README.md) |
| 提示词、历史渲染、冻结前缀或动态尾部 | [prompts](prompts/README.md) |
| 单次模型请求、提供商协议、取消与用量 | [model_runtime](model_runtime/README.md) |
| 最终回复、text/say/style、流式表现投影 | [replies](replies/README.md) |
| 记忆读写、检索和压缩接线 | [memcore_integration](memcore_integration/README.md)；通用记忆算法由 MemCore 包负责 |
| 嵌入服务、缓存、资源释放 | [embeddings](embeddings/README.md) |
| SQLite 表、迁移、业务记录转换 | [store](store/README.md) |
| 设置、模型表单、保存与运行时生效 | [configuration](configuration/README.md) |
| 能力配置/目录/授权、媒体或 ComfyUI 适配 | [capabilities](capabilities/README.md) |
| MCP 连接、发现和生命周期 | [mcp](mcp/README.md) |
| Skill 发现、资源读取和热发布 | [skills](skills/README.md) |
| 插件加载、进程、管理、宿主端口和 SDK 接入 | [plugins](plugins/README.md)、[公开 SDK](../akane_plugin/README.md) |
| 附件、生成文件、材料工作台和引用 | [materials](materials/README.md) |
| 图片观察、输入来源、GIF 和识图路由 | [vision](vision/README.md) |
| TTS、ASR、播放确认和实时通话 | [voice](voice/README.md) |
| 歌曲身份、歌词、共听和时间线 | [music](music/README.md)；进程内装配入口 [MusicFeature](music/feature.py) |
| 养成、库存、商品和主人共享 | [care](care/README.md)；进程内接入 [CareFeature](care/feature.py) |
| 主动规则、活动目标契约、原会话唤醒与结算 | [initiative](initiative/README.md) |
| B 站活动定义、账号/通知来源与历史兼容；通用执行归 initiative | [activities](activities/README.md) |
| 角色包、人设、资源与表情 | [characters](characters/README.md) |
| 沉浸场景、剧本和表现回执 | [scene](scene/README.md) |
| 共用图卡排版、图像合成 | [rendering](rendering/README.md)；制作与实际发送分别归属 |
| 托管浏览器、无头访问和个人 Chrome | [browser](browser/README.md) |
| PCUse 协议、观察和操作流程 | [computer_use](computer_use/README.md) |
| 出站公网 URL/DNS/HTTP | [network](network/README.md)；入站凭据与请求授权见 [host/security](host/security/README.md) |

## 根文件为什么保留

| 文件 | 职责与使用方 |
|---|---|
| [__init__.py](__init__.py) | 包标记。 |
| [app.py](app.py) | 对外启动入口 `companion_v01.app:app`，导出 Host 已装配的同一个应用。 |
| [engine.py](engine.py) | 单 Bot 服务容器和公开回合/关闭入口，绑定各自模块中的真实实现；详见 [接线地图](engine_services/README.md)。 |
| [background_tasks.py](background_tasks.py)（[机制](docs/runtime_lifecycle.md#lanes)） | 通用同步后台 lane/worker、任务 handle 和排空；由 engine 持有，附件、时间线、jobs 等复用。持久任务事实归 jobs。 |
| [async_task_supervisor.py](async_task_supervisor.py)（[机制](docs/runtime_lifecycle.md#async)） | 跟踪和取消宿主 asyncio 任务，记录失败；由 Bot/渠道接线持有，不替代会话队列。 |
| [paged_reading.py](paged_reading.py)（[机制](docs/shared_primitives.md#paging)） | 多种工具共用的分页游标绑定、预算切页和进度反馈。 |
| [text_utils.py](text_utils.py)（[机制](docs/shared_primitives.md#text)） | 现有文本/时间/语义标签与聊天行格式小工具；业务规则仍放对应模块。 |
| [credential_redaction.py](credential_redaction.py)（[机制](docs/shared_primitives.md#redaction)） | 无配置依赖的纯文本凭据脱敏原语，供模型配置和 model_runtime 错误出口复用；各出口保留原有限长、异常格式与状态。 |
| [cache_usage.py](cache_usage.py)（[机制](docs/shared_primitives.md#cache)） | 会话作用域哈希、按日读取缓存用量日志及旧日志字段兼容，供状态展示消费。 |
| [local_timings.py](local_timings.py)（[机制](docs/shared_primitives.md#timings)） | 本地阶段耗时测量及匿名作用域，供实际请求记录使用。 |
| [distribution_artifacts.py](distribution_artifacts.py)（[机制](docs/shared_primitives.md#artifacts)） | 已安装 Python distribution 的来源审计，供插件/Skill 加载和发布检查复用。 |
| [anysearch_rest_client.py](anysearch_rest_client.py)（[机制](docs/search_providers.md#anysearch)） | AnySearch REST 请求/错误协议客户端；搜索工具负责选择动作、查询和结果呈现。 |
| [deepseek_search_client.py](deepseek_search_client.py)（[机制](docs/search_providers.md#deepseek)） | DeepSeek 官方 Search/Fetch 客户端：查询映射、正文抓取和结构化错误；由 provider 选择构造。 |
| [search_provider_contract.py](search_provider_contract.py)（[机制](docs/search_providers.md#errors)） | 搜索 REST 客户端共享的 `SearchRestError` 与最小接口，不实现协议请求。 |
| [web_search_provider.py](web_search_provider.py)（[机制](docs/search_providers.md#selection)） | 检索 provider 选择、DeepSeek Key 解析和 REST 客户端构造；`WEB_SEARCH_PROVIDER` 在此生效。 |
| [plugin_api.py](plugin_api.py)、[plugin_subprocess.py](plugin_subprocess.py) | 已公开的插件兼容导入；真实契约和子进程生命周期由 `akane_plugin` SDK 负责。内部开发直接使用真实 owner。 |

`assets/` 保存实际使用的资源，消费位置见模块地图。定位当前源码使用 `rg`/`git ls-files`，运行版本核验见[源码到运行实例](../docs/source_to_runtime_update_v1.md)。

## 修改与验证

新增代码按状态、规则或外部协议的归属放置。跨模块交接尽量传现有服务或明确的端口，维持唯一队列、锁、任务台账和实例作用域。外部依赖包中的通用契约直接导入，不复制进宿主。只有公开启动入口和 SDK 兼容入口保留原契约；内部模块移动后同步调用方，不叠加旧路径门面。

修改职责、流程或配置生效方式时更新对应本地图及交接两侧；顶层入口变动才更新本页和总导航。具体约定见 [AGENTS.md](../AGENTS.md)。按模块地图选必要回归，最后运行 `git diff --check`；改真实装配/生命周期可用 [隔离后端 smoke](../scripts/smoke_core_backend.py)。它使用临时数据和 loopback 模型，不代表生产 QQ、桌宠、音频设备或外部服务已经验收。
