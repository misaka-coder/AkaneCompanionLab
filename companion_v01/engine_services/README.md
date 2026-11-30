# 引擎接线开发地图

[engine.py](../engine.py) 是单 Bot 的共享服务容器和公开入口；本目录将领域服务、工具、插件及记忆的既有实现接到同一个对象。领域规则、存储、任务执行和实际发送各归对应模块。应用/多个 Bot 的装配见 [host](../host/README.md)、[bots](../bots/README.md)。

## 接线入口

| 文件 | 实际职责与下一站 |
|---|---|
| [__init__.py](__init__.py) | 包标记，不创建服务或转发内部实现。 |
| [service_factories.py](service_factories.py) | 按原配置创建/复用回环媒体客户端、本地转写、审批 Store、Skill registry、命令执行 provider 和项目工作区服务。配置/路径来源和失败降级保持；执行 SDK 挂载的源码根仍在此文件定位。 |
| [materials.py](materials.py) | 复用 engine 持有的收件箱、接入、材料工作台、生成文件和图片解析服务，接入 QQ 附件等待与真实产物交付状态；实现归 [materials](../materials/README.md) 和 QQ 接入。 |
| [vision.py](vision.py) | 原 VisionObservationRouter 和观察调度/完成接线：附件观察交给材料 inbox，视觉服务仍由 engine 持有；推理和缓存归 [vision](../vision/README.md)。 |
| [visual_state.py](visual_state.py) | 读取当前视觉字段或已存回复，刷新并投影现有资源清单；不另存场景/角色状态，资源归 [characters](../characters/README.md)。 |
| [tool_execution.py](tool_execution.py) | 静态组合原工具 mixin、Agent 批次和 MemCore 历史投影；请求观察端口显式选择实际模型、构造 MemCore binding、再组合 Jobs 候选，不依赖 super/MRO 串联观察器，实际执行仍由工具调度器与 handler 承担。 |
| [tool_capabilities.py](tool_capabilities.py) | 把 engine 的真实服务传给 tools/assembly；绑定 QQ 发送端口，按 client/profile/session 选择原 handler 和能力快照。商店构造只传已有资源/registry、卡片目录及按现有 manager.enabled 判断的事件函数；QQ authority 在 Bot 绑定。定义/暴露规则归 [tools](../tools/README.md)，连接归 MCP/插件。 |
| [tool_protocol.py](tool_protocol.py) | 工具决策与 engine 上下文接线：保留 provider 调用身份、原拒绝回执和可选轮次上限；参数解析/单次准备交给 tools/protocol 与 tools/execution。 |
| [tool_prompt_context.py](tool_prompt_context.py) | 把真实 handler/能力、执行环境和工具结果转为原提示区段；媒体路由常量在此直接使用。整体布局/冻结归 [prompts](../prompts/README.md)。 |
| [tool_hooks.py](tool_hooks.py) | 绑定 plugin hook broker，围绕真实单次执行发出 before/after 事件，并保留取消和失败结果；插件处理/进程归 [plugins](../plugins/README.md)。 |
| [tool_trace.py](tool_trace.py) | 把工具前言、完整配对、材料证据和结果状态写到原记忆/trace，执行既有脱敏；压缩/卡片策略归 [memcore_integration](../memcore_integration/README.md)。 |

`tool_trace.py` 与 `tool_hooks.py` 从 CapabilityResult、失败事件及真实执行状态判定结果；不搜索工具正文中的 `<tool_use_error>`。正文可能只是成功读出的源码/日志。保留失败、超时、取消、待审批和执行不确定；失败生产方必须给结构化事实，QQ OneBot 的失败回执在其 handler 边界补齐。历史 trace 将执行器的 running/queued/paused/pending/cancelling 和后台受理快照记为 accepted，不能把受理成功压成任务完成。MemCore 的 status 同时用于配对结算，直接写 running/pending 会错误阻止当前对话回合结束；accepted 表示本次调用已返回，不表示后台业务完成。原始回执保留具体状态与任务引用，可沿 source_id 回读；旧冻结卡片不重写，不修改依赖或 Jobs 消费状态。验证：`test_tool_result_status_facts`、`test_pending_tool_trace_projection`、`test_execution_wiring`。

养成直接在 engine 装配 [CareFeature](../care/feature.py)，共享回合显式调用准备/结算。engine 的公开桌宠入口适配既有可信 scope，见[养成地图](../care/README.md#装配与回合)。

## 工具交接

- `tool_execution` 每次只选择一次实际模型：请求冻结 `_agent_config.model_client` 优先，否则 `engine.llm`；先构造 MemCore binding，再传给 Jobs completion observer。顺序为清候选 → 精确绑定/捕获 → 成功保存候选；实际消费凭对应有效响应提交，维护捕获不替换主候选。实现见 [request observation](../agent/completions/request_observation.py)。
- `tool_protocol` 只消费 runtime Native 载体，保留 provider 身份、真实参数、冻结 CapabilitySelection 与原拒绝回执；root `tool_call` 被丢弃，叙述、URL 或重试措辞不合成动作。source/id 校验不认证正文，正文剥离归 [runtime parsing](../model_runtime/parsing.py)。历史回读不进入该执行入口。
- `tool_hooks` 的 before 来源只透传调用实际 source，缺失为空；Hook 是观察，不授执行资格。执行异常/空结果转成结构化失败，after 使用真实状态。工作台摘要从同一脱敏参数选目标、折叠空白并限制 160 字，完整正文与元数据分开；私有续传不进入公开观察。duration_ms 为本边界总计，timing 仅透传已有 admission/business/foreground 阶段，不能相加重叠时间。结果观察投影异常记日志，不重试已执行工具。见 [工作台契约](../channels/desktop/workbench/CONTRACT.md)。
- `tool_trace` 通过 [feedback](../tools/results/feedback.py) 整形，把完整调用/结果配对落库并检查数量；随后才将 `ToolExecutionResult.tool_instruction_documents` 作为独立物料追加，把来源交本次 followup。配对不足、说明写入失败均返回明确失败，不能用受理代替持久化。
- `tool_capabilities` 将已有记忆 manager 同时交给读取和 remember_experience；sticker_assets、资源、会话 registry 与商店卡目录显式注入。商店事件回调持有同一个 manager，调用时重新判断 enabled，不可用返回 None，异常由商店报告；QQ authority 在 Bot 接线时绑定。

## 实例与调用链

```text
bots/assembly → AkaneMemoryEngine.__init__
  → 原路径/配置视图、Store、嵌入、LLM 与 MemCore
  → 同一个 BackgroundTaskRunner、材料、时间线、视觉与角色资源
  → Skill/执行/审批等工厂 → tools/assembly 的实际 handler
  → bots/bindings：接上插件、QQ/桌宠、队列与持久 jobs

engine.process_turn / process_turn_stream
  → 原插件/私人/记忆作用域 → agent/runtime.run_turn
  → tool_execution 的既有 mixin → 各真实服务/handler
  → replies → 原渠道交付
```

`_get_*` 方法优先返回 engine 已有实例；缺失时才按原规则创建并缓存。回环媒体无配置或构造 ValueError 返回 None；命令执行显式关闭或构造异常时返回 None，已创建但不可用的 provider 保留真实 unavailable。默认命令工作区可由宿主创建，显式配置目录缺失不自动另建。材料四组服务的构造规则唯一归 `materials.py`，正常 engine 初始化调用同一 getter。workspace/inbox 先于视觉 router，ingest 后于视觉服务；缺少 Store 的不完整宿主返回 None。Inbox/Outputs 优先取工作台分层，历史材料根仍交给服务读取。项目工作区工厂复用同一 Store，并将 runtime_layout 的数据/状态/日志/缓存/运行目录传作保护根。QQ 发送端口在 gateway 存在后绑定；工具定义/构造与实际发送是不同职责。

内部服务缓存直接写入当前 engine；写入失败不能吞掉后返回一个未缓存实例。工具提示直接消费当前 `CapabilitySelection` 和 `_build_loadable_capability_catalog_projection`，不探测旧版内部方法。执行宿主事实只调用 provider 的 `prompt_environment`（不运行版本探测），字段由真实 provider 提供；工作坐标由 execution handler 返回。没有会话就不渲染坐标；已知项目/路径错误显示 `execution_coordinates: unavailable` 并记录原因类型，不伪造 `execution_root` 或“没有项目”。可选执行功能关闭时仍不显示执行环境。

工作 Agent 与非工作会话均由执行 handler 解析坐标供宿主观测；模型侧统一只把默认目录作为 `working_directory_prefix` 随稳定背景送出，不带项目展示名和登记 ID。展示与工具现场解析的关系见[请求生命周期](../prompts/docs/request_lifecycle.md#执行坐标展示)。

`tool_prompt_context` 的稳定执行提示只提供平台、Shell、访问范围、执行宿主/绑定设备的区别和凭据保密提醒；不硬编码读地图、依赖清单或浏览器专项流程。项目约定仍由原项目来源加载，Skill 不在此改写。Python 装配或固定文字修改需运行后端加载后生效。

engine 的同步和流式入口绑定同一个 `agent/runtime.run_turn`。流式 `_ContextBoundGenerator` 保持整个生成器的 Context；私人作用域、插件 scope 和记忆 guard 在原完成、异常、取消边界退出。改主循环去 [agent](../agent/README.md)，改 schema/协议去 [tools](../tools/README.md) 或 [replies](../replies/README.md)，不在容器中新增第二条循环。

生产提示装配直接读取 `_build_tool_prompt_context_sections`。`_build_tool_prompt_context` 只把同一份结构化区段串联为诊断文本，不探测宿主是否缺少区段方法，也不替代生产装配。轻量测试宿主需提供同一接口，不能以测试缺项为由在生产中合并不同生命周期的区段。

## 关闭与配置生效

持久目标由 engine 在 Store 初始化后创建一份 `goal_service`；`tool_capabilities` 注入目标 handler，提示从同一服务取快照。目标只保存领域状态，不在本目录开启自动循环或创建第二数据库，见[目标地图](../goals/README.md)。

非阻塞问题使用同一 Store 的 `question_service`；`tool_capabilities` 注入问题 handler 与实际接收端/当前委派资格检查。接收端存在只表示支持持久待答问题，不代表窗口已显示；委派检查读取准确 run ID 的 Jobs origin，而不是凭 Agent 名字或分支谱系猜测。答案由渠道复用原会话输入边界，见[问题地图](../questions/README.md)。

Bot lifecycle 先处理渠道/队列/服务退出，再调用 engine.close。engine 保持原取消信号、浏览器/MCP、后台 worker、视觉、MemCore、子代理 client 和共享 embedding 的关闭顺序及失败记录。未排空的写入者会阻止提前释放共享模型。关闭成功复用结果；后台、视觉、MemCore、embedding 的超时/异常可再次排空，失败的子代理 client 保留引用以便重试。浏览器/MCP 未确认排空的错误仍阻止放行，不能靠其重复 close 的空成功掩盖。

模型设置沿 Bot 的 reload 更新已有 LLM/视觉服务；其他设置的启动生效/重启边界见 [configuration](../configuration/README.md)。`service_factories` 的 `__file__` 路径、engine 的资源根、实例数据根和已保存媒体路径保持不变。

## 修改与验证

改实际规则先找领域地图；只在本目录处理需要 engine 服务、请求作用域或跨模块端口的交接。模块内 helper 直接从实际负责文件导入，生成反馈常量在 `agent/generation/constants.py`，媒体路由常量在 `tool_prompt_context.py`。

| 修改范围 | 相关验证 |
|---|---|
| 构造、关闭、实例边界与 reload | test_core_backend_dependencies、test_bot_runtime、test_bot_runtime_boundaries、test_instance_runtime、test_instance_writer_shutdown、test_memcore_shutdown |
| 媒体/时间线接线 | test_local_media_executor、test_file_asr_consumers、test_optional_media_binding、test_audio_separation_plugin、test_file_transcription_plugin |
| 工具组合、准备、调度和前言 | test_tool_execution_modules、test_tool_foreground_execution、test_turn_mainline_contract、test_tool_turn_prompt_snapshot |
| 请求观察组合、维护捕获与消费 | test_request_observer_composition、test_host_completion_batch、test_memcore_integration |
| Hook 观察、工具状态与 trace | test_workbench_observations、test_tool_result_status_facts、test_pending_tool_trace_projection、test_tool_instruction_snapshot |
| 原生载体与执行提示 | test_native_web_search_tooling、test_vn_extensions、test_execution_wiring、test_coding_project_skill |
| 问题接收端与委派身份 | test_question_managed_invocation |
| 工作流装配与真实状态 | test_local_workflow_runners、test_host_workflow_jobs、test_backend_route_modules |
| 视觉与材料交接 | test_vision_observation_router、test_vision_inbox_completion、test_visual_context_engine |

[隔离 smoke](../../scripts/smoke_core_backend.py)覆盖真实应用启动、两轮 loopback 聊天/记忆、本地命令与关闭。真实 QQ、桌宠界面、音频设备及外部服务需对应环境。修改接线时同步本地图与领域两侧。

当轮目录展示由 tool_prompt_context 按当前坐标生成并交给 prompts 保存，续调沿用该展示快照；不因工作台选择变化在同轮刷新前缀。该快照不是后续新操作的 cwd 或授权依据：新源码操作、命令与登记按 tools/project_location 的当前项目选择及显式绑定解析；已受理任务的 execution_scope 保持固定。详见 [执行坐标](../project_workspaces/README.md#contracts)、[调用时项目规则](../tools/handlers/project_location.py)和[提示区段](../prompts/docs/request_lifecycle.md#执行坐标展示)。

原 `engine.request_shutdown` 还通过 `model_runtime.cooldown.retire_runtime` 退休本 owner 路线 scope，旧 capture/工作模型 freeze 在 SDK 准入前失效，另一活 Bot 不受影响；不提前关闭 MemCore，不改变原后台/视觉 writer 排空与 retryable close 顺序。见 [engine](../docs/runtime_lifecycle.md#shutdown) 和 `test_route_cooldown`、`test_instance_writer_shutdown`。
