# 插件宿主开发地图

本目录负责插件安装、版本准入、worker 生命周期和宿主端口适配。具体插件源码在 [plugins/](../../plugins/)，公开开发契约在 [akane_plugin](../../akane_plugin/README.md)，可从 [SDK 示例](../../examples/plugins/akane_sdk_math/) 开始。修改宿主时按下面的行为进入机制专题。

## 按问题定位

| 要改什么 | 先读 | 实现与交接 |
| --- | --- | --- |
| 市场、源码构建、stage、批准安装、选择保存及回滚 | [安装与管理](docs/installation_and_management.md) | `installation/`、`management/`；[管理路由](../routes/plugins.py)、[管理工具](../tools/handlers/extensions.py) |
| busy 更新、候选激活、当前实现选择、旧进程退役 | [版本生命周期](docs/generations.md) | 根 `runtime.py`、`generations/`、[Bot 插件装配](../bots/bindings/plugins.py) |
| worker 加载、声明登记、prepare/activate、关闭及失败收尾 | [宿主生命周期](docs/host_lifecycle.md) | `host/` 的 lifecycle/startup/loading/registration/cleanup |
| 实际调用、作用域、取消、后台服务和公共结果结算 | [调用与服务](docs/invocation_and_services.md) | `host/` 的 invocation/scopes/consumer/background/jobs/artifacts |
| 服务依赖、事件、观测、Hook、QQ 命令和技能贡献 | [贡献接入](docs/contributions.md) | `contributions/`、host registrar；[会话](../conversation/README.md)、[技能](../skills/README.md) |
| 父子进程协议、反向回调、制品复制与私有技能根 | [进程与回调](docs/process_and_callbacks.md) | `process/`、`callbacks/`；公开 SDK 协议 |
| 能力、连接、资源、任务、通知和回合请求端口 | [宿主服务](docs/host_services.md) | `host_services/`；复用既有 Broker、材料和任务服务 |
| 公开结果、超长预览、全文回读、来源及交付事件 | [结果投影](docs/results.md) | `results/`、[工具消费者](../tools/handlers/plugins.py)；事件不代替实际发送 |

## 状态归属与主线

- [Bot 插件装配](../bots/bindings/plugins.py) 创建实例选择 `PluginSelectionStore`、唯一制品存储 `ManagedPluginArtifactStore`、候选 builder、`PluginGenerationRuntime` 和工具桥接。安装底层负责制品，管理服务协调选择、运行激活和持久化；两者不是两套安装系统。
- `ActivePluginGeneration` 持有活动集合、实际调用准入、授权和退役状态；每个 `PluginGenerationProcess` 持有父侧请求与进程，每个 worker 的 `PluginHost` 持有登记和运行状态。冻结声明、实际调用、组合服务和完成输出的寿命不同，详见版本与调用专题。
- 候选 prepare 检查加载和贡献，不代表健康检查或后台服务已启动。busy 检查与回调 reservation 后进入 `updating`，再按依赖顺序 activate；失败恢复旧活动状态并清理候选。清理不能撤销已经发生的外部副作用，prepare 也不是操作系统沙箱。
- 普通调用和服务回调复用同一权限投影：有审批记录时启动核对声明权限集合精确一致，无记录的历史插件剔除 `connection.*`、保留其他声明权限。空或不完整会话上下文不能借此获得连接或私有工作目录。进程调用取消等待真实终态和回调排空；Host 整体关闭另有组合超时后继续收尾的分支，不能混为无条件排空保证。
- [Bot 总装配](../bots/assembly.py) 持有共享 `HostTurnRequests` 与 `ConversationReferenceAuthority`。[会话接线](../bots/bindings/conversation.py)、[任务接线](../bots/bindings/jobs.py) 绑定通道、通知与任务；插件回合请求接入既有队列，不自建模型循环。
- 文件全文、制品、任务与配置归已有服务。生产装配的 `host_services` 复用引擎 Broker；能力端口在 Broker 缺失时仍有创建并绑定它的初始化分支，程序调用端只消费注入对象。通知去重归对应 PluginHost，QQ 发送器负责真实发送，结果预览或事件产生不算送达。

## 跨模块契约

- [执行平台](../execution/README.md) 持有 policy/budget 与 Broker；[材料](../materials/README.md) 持有资源解析、生成文件和短凭据；[持久任务](../jobs/README.md) 持有任务、检查点与恢复，插件 Task 保持原静默通知策略。
- [模型回合](../agent/README.md)、[提示贡献](../prompts/contributions.py)、[冻结提示](../prompts/context/tool_context.py) 和 [回复协议](../replies/README.md) 消费插件公开声明和结果；不取得插件生命周期权威。技能根由 `process/skills` 私有导出/父侧重建，交同一 SkillRegistry；MCP 连接另见 [MCP](../mcp/README.md)。
- [QQ 已选回复配音](../voice/tts/service.py) 经内部固定用途入口消费唯一 TTS 服务，保留原租约、Broker、群材料身份、可信 actor、schema/预算/取消和撤销；不是向插件 IPC 或模型开放的通用审批豁免。
- [私人连接存储](../capabilities/configuration/storage.py) 复用同一 profile 文件与写锁；记忆仍归 [MemCore 接入](../memcore_integration/README.md)。`plugin_api.py`、`plugin_subprocess.py` 保留已有旧安装插件的 SDK 导入兼容。
- [默认歌词插件](../../plugins/akane_lyrics_syncedlyrics/README.md) 只提供程序服务；正式分发存在时才补默认选择，实例选择及持久禁用优先，不从源码目录旁路加载。音乐保有缓存/LRC，发布和运行修订仍走原制品流程。

## 验证与生效

按改动选择测试；下表是入口，不代表本次已经执行业务验收。

| 变化范围 | 测试入口 |
| --- | --- |
| 宿主登记、生命周期、调用 | `test_plugin_host`、`test_plugin_host_boundaries`、`test_plugin_host_invocations` |
| 版本、busy、激活与冻结 | `test_plugin_generation_boundaries`、`test_plugin_generation_freeze`、`test_plugin_candidate_activation_gate`、`test_plugin_busy_switch` |
| 安装与管理、默认分发 | `test_extension_management_boundaries`、`test_plugin_installation_lifecycle`、`test_lyrics_plugin_service`、`test_bundled_lyrics_installation` |
| 回调、权限与连接 | `test_plugin_callback_boundaries`、`test_plugin_permission_projection`、`test_plugin_connections` |
| 制品、资源与引擎接线 | `test_plugin_artifact_boundaries`、`test_plugin_engine_bridge`、`test_plugin_resources`、`test_plugin_managed_artifacts` |
| 事件、通知与通道 | `test_plugin_turn_requests`、`test_qq_plugin_runtime_wiring`、`test_plugin_notifications`、`test_bot_runtime_boundaries` |
| 固定回复配音 | `test_qq_reply_tts_admission`、`test_plugin_tts_service` |

SDK 文档检查用 `scripts/verify_plugin_sdk_docs.py`；隔离后端 smoke 用 `scripts/smoke_core_backend.py`，其本地模拟与配置隔离不能代替真实 QQ、桌宠、音频和外部服务验收。其他测试使用空 `AKANE_ENV_FILE` 和临时数据隔离配置。

宿主实现更新需要更新并重启后端，运行 worker 仍持原源码；具体插件需按 stage/install 发布并核运行修订，源码目录改动不等于运行版本更新。历史迁移和验证记录见 [执行单](../../docs/archive/responsibility_reorganization_20261014/plugin_module_responsibility_execution_plan_v1.md)。
