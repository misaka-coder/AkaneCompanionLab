# 开发入口

这是当前源码的任务导航。先选要做的功能，再读对应实现；后端模块及根文件职责见[后端开发地图](../companion_v01/README.md)，全量文件定位见 [PROJECT_MAP](PROJECT_MAP.md)。模块维护约定在 [AGENTS.md](../AGENTS.md)。

文档职责、按需机制专题、更新条件与代码注释约定见 [开发文档规范](reference/development_documentation.md)；从模块地图定位，按需读取关键约束，再核对实际函数与行为测试。

## 按任务找入口

| 要做什么 | 先读 | 最小验证 |
|---|---|---|
| 改引擎服务实例、mixin 组合或跨模块接线 | [引擎接线地图](../companion_v01/engine_services/README.md) | 按依赖选择领域/构造/生命周期检查及隔离后端 smoke |
| 新增或修改 HTTP/WebSocket 接口 | [路由地图](../companion_v01/routes/README.md) | 对应 ASGI/路由、身份/失败/慢请求检查；接线变动再做真实启动 smoke |
| 改回环媒体传输、ComfyUI runner 或工作流调用适配 | [能力适配地图](../companion_v01/capabilities/README.md) 的 adapters 部分 | test_local_media_executor、test_local_workflow_runners、test_host_workflow_jobs 及对应路由 |
| 改工具定义、发现、执行或结果 | [工具开发地图](../companion_v01/tools/README.md)；参数从领域定义或 handler 的 `tool_spec()` 入手 | 按地图选择协议、发现、批执行和真实 handler 检查 |
| 改托管网页、headless、页面观察/下载或个人 Chrome | [浏览器开发地图](../companion_v01/browser/README.md) | 页面/会话、输入、证据、下载与个人后端检查 |
| 改 PCUse 协议、流程、完成状态或模型呈现 | [PCUse 开发地图](../companion_v01/computer_use/README.md) | 参数/诊断、权限/传输、恢复与视觉批次检查；原生动作另做实机验收 |
| 改 PCUse/个人浏览器共用作用域、准备/审批派发或临时图像 | [共享执行地图](../companion_v01/execution/README.md) 的 desktop 部分 | PCUse/个人 Chrome、工具与 satellite 接线检查 |
| 新增普通插件工具、接第三方 API | [SDK 入门](../akane_plugin/README.md)、[函数示例](../examples/plugins/akane_sdk_math/) | 插件自己的测试、stage/install 后检查 active 并实际调用 |
| 改插件加载、更新、IPC、结果或宿主端口 | [插件宿主地图](../companion_v01/plugins/README.md) 中对应任务路径 | 按该路径运行宿主、进程、管理或结果集成测试 |
| 新增活动目标、改原会话活动或 B 站通知 | [通用目标与执行](../companion_v01/initiative/README.md)；[B 站活动](../companion_v01/activities/README.md)；B 站协议归 [插件](../plugins/akane_bilibili/README.md) | test_initiative_activity_extensions、test_initiative_activities、test_role_activities、test_role_activity_routes、test_experience_memory；部署后一次性只读规则验收 |
| 给桌宠增加交互窗口或小游戏 | [完整五子棋参考](../examples/desktop_features/gomoku/README.md) | 接线诊断、相关 Python/JS 测试、Tauri 构建与原生验收 |
| UI 与模型共用业务状态 | [五子棋共享状态链路](../examples/desktop_features/gomoku/README.md) | 插件服务与工具测试、`npm run test:gomoku` |
| 改了代码但运行没变化 | [源码更新到运行实例指南](source_to_runtime_update_v1.md) | 对应源码诊断、构建产物检查、运行实例核验 |
| 改桌宠聊天、气泡、声音 | `desktop_pet_next/src/pet/chat.js`、`bubble.js`、`voice.js` | 对应 `package.json` 中的 test/smoke、前端 build |
| 改 Agent 工作台、会话导航、工具轨迹或资源预览 | [工作台地图](../desktop_pet_next/src/workbench/README.md)、[HTTP 契约](../companion_v01/channels/desktop/workbench/CONTRACT.md) | `workbench:check`、`workbench:test`、`smoke:workbench-live`、前端 build；共享循环/压缩用 `test_workbench_shared_agent`，原生重开用 `test_workbench_native` |
| 改设置页与动作 | [设置动作指南](desktop_pet_control_center_v2/README.md#settings-action-development-guide)、`src/control-center/data-source/tauri.js`、`src/pet/settings.js` | `node --test scripts/settings-command-results.test.mjs`、`node scripts/control-center-action-bridge-smoke.mjs` |
| 改 QQ 指令或事件 | [QQ 开发地图](../companion_v01/channels/qq/README.md)、[指令开发指南](qq_commands_v1.md#开发者入口与新增指令指南) | 指令用 `tests.test_qq_command_dispatch`、`tests.test_qq_commands`；其他行为按 QQ 地图选取 |
| 改共享客户端 mode/能力声明、回退或输出状态 | [客户端协议地图](../companion_v01/channels/README.md)、[回复地图](../companion_v01/replies/README.md) | client_protocol、client_mode_architecture_docs、回复与工具消费检查 |
| 改单次角色/辅助服务对话目标、记忆域或 QQ 定向入口 | [conversation/targets.py](../companion_v01/conversation/targets.py)、[QQ commands/directed.py](../companion_v01/channels/qq/commands/directed.py) | qq_directed_dialogue、service_character_shop、私人作用域与工具检查 |
| 改房间/资源、逐句呈现回执或剧情 | [场景开发地图](../companion_v01/scene/README.md) | 按地图选房间、恢复、呈现、剧情和路由鉴权检查 |
| 改共享图卡排版/配图/缓存或表情资源 | [渲染地图](../companion_v01/rendering/README.md)、[角色地图](../companion_v01/characters/README.md) | text_cards、shop_artwork、sticker_assets 与 QQ 图卡/发送检查 |
| 改养成、库存、主人共享或商品 | [养成开发地图](../companion_v01/care/README.md)、`companion_v01/care/feature.py` | `tests.test_care_runtime`、`tests.test_care_owner_binding`，再按该地图选动作/入口检查 |
| 改聊天主线、插话、后台续接或子代理 | [Agent 开发地图](../companion_v01/agent/README.md) | 按地图选择主线、控制、完成消费和子代理检查 |
| 改跨回合持久目标、模型工具与尾部快照 | [目标地图](../companion_v01/goals/README.md)、[提示地图](../companion_v01/prompts/README.md) | test_goals、test_goal_tool、test_goal_prompt_snapshot、test_goal_runtime_integration；不把持久保存当自动续跑 |
| 改非阻塞提问、回答幂等和聊天问题卡 | [问题地图](../companion_v01/questions/README.md)、[工作台契约](../companion_v01/channels/desktop/workbench/CONTRACT.md) | test_questions、test_question_tool、test_question_managed_invocation；发布返回后继续原循环，答案不修改已发模型请求 |
| 改子代理直接对话、内部答复或静默分享 | [工作 Agent 会话](../companion_v01/agent/README.md#工作-agent-会话)、[会话地图](../companion_v01/conversation/README.md) 的 agent_messages、[QQ 指令说明](qq_commands_v1.md#直接与子代理对话) | `tests.test_agent_messages`、`tests.test_agent_model_adapter`、`tests.test_qq_subagent_dialogue`，再按 QQ 地图选投递检查 |
| 改宿主启动、Bot 登记、默认选择或统一启停 | [宿主开发地图](../companion_v01/host/README.md) | 档案、Host 构造/登记、多 Bot 与真实启动 smoke |
| 改单个 Bot 装配、服务接线、运行控制或生命周期 | [Bot 开发地图](../companion_v01/bots/README.md) | 工厂/失败清理、配置隔离、启停和实际业务消费者检查 |
| 改实例身份、物理数据根、进程锁或目录归属 | [实例开发地图](../companion_v01/instances/README.md) | 档案/适配、临时目录/系统锁、构造失败和迁移/打包检查 |
| 改部署凭据、入口鉴权、原请求并发/日额度 | [宿主安全入口地图](../companion_v01/host/security/README.md) | 部署/OneBot、桌宠/场景授权、guard、Bot/路由接线检查 |
| 改消息入队、顺序/合批、失败重试、插话领取或停机恢复 | [会话开发地图](../companion_v01/conversation/README.md) | 按地图选择 inbox、队列、QQ 恢复与渠道/请求接线检查 |
| 改主人桌宠/私聊共享、材料/养成作用域或私人对话群镜像 | [私人会话开发地图](../companion_v01/conversation/private/README.md) | 主人作用域、群镜像、养成绑定、查询权限和 Bot 边界检查 |
| 改持久任务、前后台控制、恢复、结果或完成通知 | [任务开发地图](../companion_v01/jobs/README.md) | 按地图选择 Store、任务适配、请求消费与交付回执检查 |
| 改提示词、历史显示、动态冻结或输入预算 | [模型输入地图](../companion_v01/prompts/README.md) | 提示/context、快照、历史与 MemCore 检查 |
| 改单次生成、缓存路由、流式或失败恢复 | [Agent 主回合](../companion_v01/agent/README.md#主回合)、[生成入口](../companion_v01/agent/generation/runtime.py) | generation contract、stream recovery、fallback 与真实主线检查 |
| 改模型目标、请求编码、提供商工具/流、取消或用量审计 | [模型调用地图](../companion_v01/model_runtime/README.md) | 按地图选择协议/工具历史、缓存、取消、压缩前缀和调用方检查 |
| 改 TTS/ASR、实时语音、播放 ACK 或语音恢复 | [语音开发地图](../companion_v01/voice/README.md) | 按路径选择提供商/消费、Host/持久化、生成/播放、实时通话与冷导入检查 |
| 改回复字段、text/say/style 或客户端投影 | [共享回复地图](../companion_v01/replies/README.md) | speech units、流事件、QQ 重放与客户端协议检查 |
| 改记忆写入、投影、查询权限或压缩接线 | [记忆接入地图](../companion_v01/memcore_integration/README.md) | 按地图选择回合、请求观察、查询、压缩与真实入口检查 |
| 改嵌入提供商、用途缓存、本地推理资源或启动探测 | [嵌入服务地图](../companion_v01/embeddings/README.md) | 提供商/缓存/运行时、导航/混合检索、关闭与真实启动 smoke |
| 改宿主 SQLite 表、旧库补列、记录转换或业务台账 | [Store 开发地图](../companion_v01/store/README.md) | 旧库原数据/重开、WAL/失败回滚、业务读写、共享作用域与后端 smoke |
| 改附件、产物、工作台读取、引用或材料上下文 | [材料开发地图](../companion_v01/materials/README.md) | 按来源选择接入、读取、分页、交付与资源检查 |
| 改公网 URL、DNS 回退、请求 IP/Host/SNI 或音频链接预检 | [公网访问地图](../companion_v01/network/README.md) | URL/网络兼容、实际材料下载、音频小样本与 QQ 发送适配检查 |
| 改图片观察、原图输入、识图路由或屏幕时序 | [视觉开发地图](../companion_v01/vision/README.md) | 按路径选择观察、图片来源、GIF、多模态路由和后台完成检查 |
| 改桌宠附件绑定、文件访问或材料面板 | [桌宠材料适配](../companion_v01/channels/desktop/README.md) | `tests.test_desktop_current_attachments`、`tests.test_desktop_workspace_panel`、相关路由检查 |
| 改桌面连接、命令回执、后台进度或会话鉴权 | [桌宠后端开发地图](../companion_v01/channels/desktop/README.md) | 按地图选择 satellite、后台交付、鉴权和多 Bot 检查 |
| 改歌曲身份、歌词、共听、时间线或播放控制 | [音乐开发地图](../companion_v01/music/README.md) | 按路径选择共听/歌词/时间线检查；桌宠执行回执用 test_local_music_control |
| 改配置保存、模型表单/探测与生效 | [配置开发地图](../companion_v01/configuration/README.md)、[配置生效链路指南](configuration_effect_v1.md) | 按地图选择设置覆盖、模型服务、Bot 装配/重载及实际消费者检查 |
| 改能力端点/声音/MCP/工作流配置、目录或授权 | [宿主能力管理地图](../companion_v01/capabilities/README.md) | 按地图选择配置保存/目录、请求绑定/消费与实际消费者检查 |
| 改 MCP 连接、发现、管理或传输 | [MCP 开发地图](../companion_v01/mcp/README.md) | 按地图选择长连接/目录失效、stdio/HTTP、工具暴露与宿主接线检查 |
| 改命令进程、运行输出/取消、资源交接或执行策略 | [共享执行地图](../companion_v01/execution/README.md) | 按地图选择真实子进程、stdin、分页、资源、broker/策略与实际装配检查 |
| 改开发项目、当前代码目录、源码读写/搜索或补丁回滚 | [项目工作区地图](../companion_v01/project_workspaces/README.md) | 项目/路径/补丁、执行 cwd、主人选择、桌宠桥接与材料登记检查 |
| 改 Skill 发现、正文/资源读取或发布 | [Skill 开发地图](../companion_v01/skills/README.md) | 按地图选择根目录、热更新/效率、发布回滚、插件贡献与提示冻结检查 |
| 做角色包 | [角色工坊](desktop_pet_character_workshop_v1/README.md) | 工坊导入、切换角色、资源检查 |

表中的 `src/` 指 `desktop_pet_next/src/`。先运行 `git status --short`，保留已有改动。

## 聊天请求从哪里走

QQ 群消息：`routes/qq.py` 调用 `channels/qq/assembly.py` 装配的事件入口，`inbound/router.py` 与 `context_builder.py` 确定消息指向和身份，再经 `turns/runner.py`、`streaming.py` 进入 `engine.process_turn_stream`。逐文件职责、指令/背景分流及交付出口见 [QQ 开发地图](../companion_v01/channels/qq/README.md)。
群会话是 `qq_group_shared_<group_id>`；发送人单独记录，群会话 ID 不是用户 ID。指令和只需记录的群消息会在入口分流。

桌宠消息：`src/pet/chat.js` → `backend.js` 生成当前 Bot 的 URL → `routes/think.py` → `routes/think_stream.py` 推进 `engine.process_turn_stream` 并返回流式事件。
主人共享由 [conversation/private](../companion_v01/conversation/private/README.md) 管理：scope 核验并映射记忆、材料及养成作用域，mirror 调度完整私人对话的单向群副本，receipts 保存原镜像回执。界面请求、工具和插件仍使用当前客户端的业务身份；MemCore 接入负责事实读写、检索及压缩，QQ 负责接收设置和实际收发。

[host/security](../companion_v01/host/security/README.md) 在 Bot 装配时解析原部署凭据，路由/QQ 消费原授权对象；PublicThinkGuard 只沿现有 /think、Petdesk 和场景请求领取/释放，和 QQ 准入/排队分别处理。[network](../companion_v01/network/README.md) 管既有出站公网 URL/DNS/HTTP 和音频预检，材料下载与 QQ 实际发送仍各归原服务。

宿主业务的 SQLite 读写见 [Store 地图](../companion_v01/store/README.md)：core 持有同一实例和连接，schema/migrations 管建表与旧库补列，各业务文件包含自己的 SQL、状态和记录转换。工作台文件关注在 store/workspaces，附件自身关注在 store/attachments；MemCore 的权威事实与压缩仍走独立存储。

桌宠后台任务由 `channels/desktop/turns.py` 接入同一 Agent，`delivery/events.py` 整理客户端事件，最终展示经 `satellite/frames.py` 发送并等待确认。共享连接、待执行调用和展示回执只由 satellite/service 持有；Bot runtime 负责创建和复用，assembly 绑定当前 Bot 的回调。输入、视图、内容访问和 Petdesk 的逐文件定位见 [桌宠后端开发地图](../companion_v01/channels/desktop/README.md)。

两端经 engine 的公开入口进入 [agent/runtime.py](../companion_v01/agent/runtime.py) 的同一主线：准备上下文 → 模型与工具循环 → 记忆结算和终局输出。后台完成与子代理也各有明确入口，见 [Agent 开发地图](../companion_v01/agent/README.md)。实际 QQ/桌宠发送归渠道。

主循环的 `loop/model_round.py` 组织一次请求，`agent/generation/runtime.py` 选择同步或流式实现：[prompts/assembly.py](../companion_v01/prompts/assembly.py) 组织模型输入，[model_runtime](../companion_v01/model_runtime/README.md) 选择目标、编码/观察请求并连接 services 提供商客户端，[replies/](../companion_v01/replies/README.md) 解释助手输出。合法工具调用返回工具循环；历史显示与 renderer 登记/记忆写入分别归 prompts/history 和 memcore_integration。

养成规则和状态集中在 [care/](../companion_v01/care/README.md)，聊天前准备与完成回合结算由显式 `care/feature.py:CareFeature` 接入，核心只在原准备/终局点传入已验证范围。QQ 图卡/交付、桌宠 HTTP 和模型工具留各自入口，身体、关系、账户的归属按养成地图核对。

插件宿主的现行职责与逐文件地图在 [plugins/](../companion_v01/plugins/README.md)；通用请求、意图和会话引用在 [conversation/](../companion_v01/conversation/README.md)。实际 QQ 通知发送归 QQ `delivery/`，插件模型工具适配归 `tools/handlers/plugins.py`。目录表达归属，不把发送、制品制作和模型循环混在一起。

[MCP](../companion_v01/mcp/README.md) 管连接、管理操作、传输和诊断，Host 登记与 profile 策略归 capabilities/configuration；模型暴露/冻结归 tools。[Skill](../companion_v01/skills/README.md) 管手册包解析、发现、读取与发布，插件 generation 提供贡献根，脚本执行沿既有执行器。HTTP、模型工具和宿主装配留各自入口；仓库根 `skills/` 存手册，`companion_v01/skills/` 存后端实现。

附件台账、接入、产物、读取、引用和模型材料视图归 [materials/](../companion_v01/materials/README.md)，服务装配由 `engine_services/materials.py` 连接实际依赖。QQ 的作者/来源与 OneBot 获取归 QQ inbound；桌宠材料适配归 [channels/desktop/](../companion_v01/channels/desktop/README.md)。材料交付准备与通道实际发送分别处理，本地 ASR 归语音模块。旧媒体赠礼/角色收藏已[退役](legacy_media_gifts_retirement_v1.md)，不再注册相关接口或挂载旧 user_assets；养成商店送礼仍归 care。

后台图片观察归 [vision/](../companion_v01/vision/README.md)。聊天原图由 `agent/turns/images.py` 整理，`model_runtime/targets.py` 选择现有模型目标，`model_runtime/requests/images.py` 形成实际图片块与标签；作者字段归材料，屏幕采样解析归桌宠。宿主完成分发连接材料台账，当前演出状态与提示装配分别在 `engine_services/visual_state.py` 和 `prompts/context/visual.py`。

歌曲身份、音乐状态、共听记录、控制设置、歌词查询/缓存和时间线归 [music/](../companion_v01/music/README.md)，进程内音乐装配和明确准备归 `music/feature.py`（由 engine 注入原 Store、材料、能力调用及后台 runner）。播放命令/claim/执行回执归桌宠 `music_control.py`，提示正文归 `prompts/context/music.py`；真正播放、系统媒体采集和通用音频处理仍走原客户端、执行服务和插件。

角色基础配置、人格卡状态和角色包的宿主配置解释归 [characters](../companion_v01/characters/README.md)。通用包读取、资料库和资源清单直接导入 `charpack_core`；QQ、桌宠、语音和养成复用 Bot 创建的同一资源服务。当前模型工具只保留角色资料读取，完整调用链和旧人格卡状态路径见角色地图。

## 共享实现与启动入口

| 入口 | 实现所属目录 |
|---|---|
| `companion_v01/app.py` | [host](../companion_v01/host/README.md)：真实应用装配、Bot 登记与统一启停 |
| [companion_v01/bots/](../companion_v01/bots/README.md) | 单个 Bot 的运行状态、工厂、生命周期与业务接线 |
| [companion_v01/instances/](../companion_v01/instances/README.md) | 原实例档案/适配、物理目录绑定与进程锁 |
| [companion_v01/jobs/](../companion_v01/jobs/README.md) | 持久任务库、工具/命令/工作流适配、结果与公共完成通知 |
| [companion_v01/model_runtime/](../companion_v01/model_runtime/README.md) | `runtime.py` 是实际 LLMRuntime 入口；contracts、调用、请求、协议和诊断各有 owner，底层传输继续复用 services |

启动器继续使用 `companion_v01.app:app`，应用装配归 host/application；BotRuntime 与 BotRuntimeFactory 分别直接导入 bots/runtime、assembly。修改或测试内部函数时直接定位实际实现。任务消费者直接导入 jobs 中的 owner，模型真实请求的完成证据检查在 agent/completions/request_receipts。工具直接导入 `tools/` 中实际 owner，发现与冻结选择在 `tools/exposure/`；共享执行实现位于 [execution/](../companion_v01/execution/README.md)，broker 负责派发与幂等，runs/local 管运行事实与真实进程，resources 管声明文件交接，policies 管原部署策略与链路预算。插件宿主直接导入 `plugins/` 中实际 owner，第三方插件使用 `akane_plugin` SDK。
`memcore`、`capcore`、`channelcore_onebot` 是当前 Python 环境中的独立依赖包，修改宿主桥接不等于修改依赖实现。

开发项目的归属、当前选择和源码操作见 [project_workspaces](../companion_v01/project_workspaces/README.md)：service 组合实际实现，scopes 解释原身份，catalog 管目录台账，paths/inspection/writing/patching 管文件。它与 execution 的命令目录、materials 的文件工作台各有 owner；已解析 cwd 的源码工具复用同一文件服务，无需为了读写文件先登记项目。

## 改工具参数或新增插件工具

内置工具的输入结构、风险和确认语义以 `CapabilityToolSpec` 为准。多数定义按领域放在
`companion_v01/tools/definitions/*.py`；少数本地工具（例如商店工具）
把 spec 放在自己的 handler 模块。`companion_v01/tools/definitions/builtins.py` 的
`TOOL_SPEC_BY_TYPE` 汇总内置定义，元信息从 spec 投影；`_BUILTIN_TOOL_CLASSIFICATION`
只保存 family、operation、预算和别名等补充分类。参数默认值或结构变更不要再补一份元信息 schema。

在 handler 的 `normalize_call()` 和执行方法里修改业务校验或行为。模型调用由
`engine_services/tool_protocol.py:_prepare_tool_round_decisions` 解析并保留调用信息；
`tools/execution/preparation.py:prepare_tool_invocation` 绑定当前 handler、剥离宿主调度字段、
准备业务参数一次。校验与 `tools/execution/dispatch.py` 共用该准备结果。
原生适配器的业务值从保留的 wire 参数进入 `arguments` 封套，业务字段 `type`、`arguments`
不能与外层路由字段混淆。`computer_use` 保持参数不改写，仅在准入时给出一次结构化校验诊断。
新增参数至少核对：

```powershell
.\.venv\Scripts\python.exe -B -m unittest tests.test_native_tool_schema tests.test_tool_invocation tests.test_tool_orchestration_contract
```

再运行该工具自己的 handler/service 测试。实际工具调用与失败结果覆盖比只比较 schema 更重要。

普通插件工具从 [最小函数工具示例](../examples/plugins/akane_sdk_math/) 开始，用公开的
`akane_plugin.Plugin` 与 `@plugin.tool`；不要导入 `companion_v01` 私有实现。需要给桌宠 UI
调用的业务能力时，定义 versioned program service；模型工具与 service 可以复用同一业务模块。
程序服务本身不会唤醒模型，UI 要让角色参与时走 `src/pet/chat.js` 的正常 `chat.sendMessage`。
更新插件源码需经过 `stage_source` / review / `install` 并确认 active；只改当前工作目录不会更新
运行中的已安装插件。

## 配置来源与生效范围

逐文件职责和读取/保存/探测入口见 [配置开发地图](../companion_v01/configuration/README.md)；修改目标入口、三个端到端实例及新增配置步骤见 [配置生效链路指南](configuration_effect_v1.md)。`configuration/catalog.py` 管元信息与编辑范围，`overrides.py` 管通用保存与 config view，`runtime.py` 管不可变 BotSettingsView，`models/` 管模型配置。实际装配与重载仍在 Bot runtime，模型请求和会话选择仍由真实消费者执行。

从 `bots/assembly.py:_load_runtime_settings` 看装配顺序。`config.py` 提供默认值并读取环境；
该 Bot 运行目录的 `settings_overrides.json` 覆盖可编辑项。隐式单 Bot 入口为兼容仍把保存值写入进程配置；
显式 `BotConfig` 使用独立 `RuntimeConfigView`，不会改其他 Bot 的进程默认值。`BotSettingsView.from_config()`
捕获当前 Bot 设置。

模型服务配置走另一层：`model_service.json` 读入后覆盖 `BotSettingsView` 中对应的模型服务字段；
工厂传入的显式 `settings_overrides` 再覆盖 view。QQ `/模型` 选择保存在 QQ 会话偏好里，作为当轮
`chat_model_override` 从 inbound context 传到 turn preparation 和模型目标选择；它只影响该会话请求，
不会改后端保存设置。`settings-catalog.current` 是当前 config view 的值，不代表所有专用服务或
QQ 当轮模型选择的最终结果。查看 `current`、`desired`、`pendingRestart`、`managedIn` 和 `scope`
来判断归属与生效动作；不要仅从字段名猜即时生效或重启要求。

## 桌宠交互的实际链路

```text
子窗口操作 → 主窗口功能控制器 → 插件程序服务 → 真实业务状态
                         ↓
                正常 chat.sendMessage
                         ↓
              模型工具 → 同一业务状态 → 子窗口刷新
```

主窗口持有聊天、连接和当前角色；子窗口负责显示与用户操作；插件负责业务状态。
程序服务供代码调用，模型工具供模型调用。需要模型参与时复用正常聊天入口，语音、表情、工具和 MemCore 随原链路处理。
任务执行结束、结果进入模型上下文、回复发送到客户端分别有自己的状态；判断操作是否成功要看实际执行结果。

当前可运行例子是 `plugins/akane_gomoku/src/akane_gomoku/__init__.py`：桌宠经
`src/pet/plugin-service.js` 调 `board.v1.control`，模型经 `@plugin.tool` 调同一棋局管理器；
主窗口用 scope 丢弃切换角色或会话后的旧响应。按此模式接入业务服务，不让前端绕过服务直接改插件状态。

窗口创建可复用 `src-tauri/src/pet_windows/docked.rs`，程序服务可复用 `src/pet/plugin-service.js`。
这两处助手减少重复代码，窗口的 HTML、命令和权限仍在正常配置中显式注册。

## 三种身份各负责什么

| 身份 | 用途 | 从哪里取 |
|---|---|---|
| 客户端业务身份 | 界面请求、工具和棋局等业务状态归属 | 前端当前 state；插件用 `ctx.invocation.session_id`、`profile_user_id`、`character_pack_id` |
| 记忆存储身份 | 决定对话写入与召回 | 后端既有记忆策略 |
| 操作人身份 | 决定谁有权执行 | 宿主解析；插件必要时用 `ctx.invocation.authorization_profile_user_id` |

主人桌宠与 QQ 私聊共用记忆，客户端业务身份仍保留各自的原值。插件业务状态使用客户端身份，记忆存储映射由后端处理；插件通常不需要自己实现主人共享记忆映射。
SDK 上下文示例：`ctx.invocation.session_id`、`ctx.invocation.character_pack_id`；不存在的字段应查真实类型与示例，不用猜。
异步界面操作复用 `src/pet/scope.js` 的 capture/isCurrent，切换会话后丢弃旧响应。

## 新增窗口需要接上的位置

以窗口 label `gomoku` 为例：

1. `gomoku.html` 和页面脚本；已接构建描述的功能在 `src/desktop-features.js` 登记，菜单、面板与 Vite input 消费同一描述。普通未迁移页面仍沿原显式入口，不必为接入统一而搬迁。
2. `src-tauri/src/pet_windows/gomoku.rs` 创建窗口；`mod.rs` 引入实现。
3. `src-tauri/src/main.rs` 的 generate_handler 注册打开命令。
4. `src-tauri/capabilities/*.json` 给这个 label 授予实际需要的窗口与事件权限。
5. `src/pet/gomoku.js` 接程序服务与正常聊天；在 `src/pet/application.js` 组合控制器并注册事件。
6. 已接描述的功能由描述生成菜单/面板入口，不再复制打开命令；Rust 注册和权限仍显式维护。有插件时在设置中源码安装并启用。

下面的命令只读检查接线与版本状态，不会发消息、下棋或重启进程：

```powershell
# 仓库根目录：源码注册与本机构建产物
.\.venv\Scripts\python.exe -B scripts/check_desktop_feature.py gomoku

# 加上目标后端和当前 Windows 桌宠进程
.\.venv\Scripts\python.exe -B scripts/check_desktop_feature.py gomoku --backend-url http://127.0.0.1:12001 --running
# 多 Bot 时追加 --bot-id 实际BotID
```

诊断按常规命名定位页面和命令，并核对 `src/pet/<label>.js` 在 `application.js` 的导入、组合、
桥接注册、主/子窗口请求和响应事件引用、UI/面板打开入口。非约定布局或无法从字面量确认的封装事件
显示 SKIP 并提示手工定位，不据此判定接线损坏。
同名插件位于 `plugins/akane_<label>` 时，`--backend-url` 只确认运行插件 active 与工具/程序服务贡献声明；
它不比较安装源码内容。相同版本号、generation 或工具名不能证明代码相同；安装响应的 digest 与激活结果是已有部署证据。
`--running` 只将当前桌宠 EXE 与本机构建 EXE 做 SHA-256 比较。未提供地址或 `--running` 时对应项为 SKIP，
不能据此宣称已核实运行版本或原生交互。

## 源码、构建与运行版本

按修改对象选择更新步骤、对齐实例环境及核验产物，见 [源码更新到运行实例指南](source_to_runtime_update_v1.md)。仅检查前端资源时，在 `desktop_pet_next/` 运行 `npm run build`；离线构建发布 EXE 用 `npm run tauri -- build --no-bundle`，Tauri 的 `beforeBuildCommand` 已自动运行前端构建，无需先重复构建。
单独 Cargo 编译用于 Rust 检查，不执行该前端钩子。构建成功还需要实例部署和进程更新。

`npm run tauri -- dev` 使用开发页面。`npm run start:release` 会重建过期的本机构建；根目录普通启动器会重启前后端进程并使用已有桌宠构建产物，更新前端源码时使用其显式 `-Rebuild` 操作。收尾、进程更新与核验见[运行更新指南](source_to_runtime_update_v1.md)。
诊断若报告运行 EXE 与发布产物哈希不同，将发布 EXE 部署到桌宠实例使用的目录并重启桌宠；更新后用 `--running` 复核。
插件工具或服务缺失时，检查插件源码声明，重新 stage/install 并确认 active；诊断不会自动安装或重启插件。
Python 后端代码需更新后端进程，桌宠前端/原生代码需更新桌宠构建和实例；重启其中一个不代表另一个已更新。

## 验证范围

小改动运行相关测试、`git diff --check`；前端改动做 build，交互改动实际检查点击、失败、慢请求、重复操作、切换和重新打开。
选定 Python 用例使用 `python scripts/run_tests.py tests.test_module`（也支持类或方法的完整名称及多个目标）。入口逐目标启动隔离子进程，实时显示加载/当前用例/耗时，每 15 秒报告当前阶段，阶段超过 60 秒时输出一次 Python 线程栈；线程栈是诊断证据，不等于判定卡死。`--log <文件>` 同步保存原输出；不要再在外层用 `Out-String` 或整段重定向扣住输出。每个目标默认期限 600 秒，重型验收按范围显式设置 `--timeout 1800` 等预算；超时清理本次进程树并返回 124，测试失败保留非零退出码。空配置和临时数据根沿现有验证隔离边界设置，不使用运行实例的数据。入口验证见 `tests.test_observable_test_runner`。
需要整套验收时用 `scripts/verify_akane.ps1`。具体任务和 AGENTS.md 优先，日常功能改动按相关范围验证。
SDK 文档与示例版本检查：`python scripts/verify_plugin_sdk_docs.py`。
跨模块公用测试夹具见 [tests/support](../tests/support/README.md)：直接导入 support，不从用例模块借对象。support 只声明夹具，资源、worker 与 Store 由测试显式创建和释放。

## 当前实现与历史设计

桌宠主线 `desktop_pet_next/` 的开发与验证见[桌宠地图](../desktop_pet_next/README.md)，聊天从 `src/pet/chat.js` 看起，延续当前角色与 Bot 的会话。设置主页面是 `control-center-lab.html`；`web/assets/` 存放共享图片。单独运行后端使用 `start_akane.bat -Mode Backend`。
另一宿主 Petdesk 的适配行为见[兼容桥专题](../companion_v01/channels/desktop/docs/materials_and_petdesk.md#petdesk)。设计取舍与阶段验收按问题从[历史索引](archive/README.md)选读；当前接口沿模块地图、SDK 类型和可运行示例定位。

记忆入口由 [memcore_integration](../companion_v01/memcore_integration/README.md) 归位：runtime 持有原实例，host 组合实际引擎接线，写入/投影/查询/压缩各有 owner。Agent 控制与持久化决策、工具返回格式、共享主人映射及真实文件/发送服务保持独立。

共享会话入站存储与调度分别归 [conversation/inbox、queues](../companion_v01/conversation/README.md)。Bot 复用一个 Store 和持久队列；QQ 内存回退保持。活跃模型控制归 Agent，任务事实归 jobs，实际发送归渠道；队列整理不改变合批/等待/恢复规则。

宿主能力配置/目录/授权/适配的现行入口在 [capabilities](../companion_v01/capabilities/README.md)，QQ `/能力` 在 `channels/qq/commands/capability_diagnosis.py`。内部消费者直接导入实际 owner；通用 CapCore 类型与 provider adapter 使用原独立依赖。
