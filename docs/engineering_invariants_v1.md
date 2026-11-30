# 工程边界与关键接线

这份文档记录当前核心链路中需要一起核对的事实，不增加另一套权限、预算或开发审批。模块入口以[后端开发地图](../companion_v01/README.md)和各模块 README 为准；历史执行单说明当时的设计与验证，旧文件名不代表当前实现位置。

## 回复表现与工具决策

最终表现由 [replies](../companion_v01/replies/README.md) 规范化并投影给客户端，text/say/style、情绪、活动和实际声音等字段沿各自链路消费。改工具协议时要同时验证最终文字、表情和语音仍能交付；纯文字降级不能冒充完整表现已经成功。

工具决策与最终表现分别处理。提供商原生调用先在 [model_runtime](../companion_v01/model_runtime/README.md) 解码，工具解析/准备/执行归 [tools](../companion_v01/tools/README.md)，[engine_services/tool_protocol.py](../companion_v01/engine_services/tool_protocol.py) 只接入当前上下文。模型的一轮调用不要求同时生成完整的最终表现 JSON；可交付的工具前言沿原解析与渠道流事件处理。

生成失败与同轮恢复在 [agent/generation](../companion_v01/agent/README.md)；恢复反馈常量只在 [constants.py](../companion_v01/agent/generation/constants.py)。保留当前用户输入、已有结果与原请求上下文，不能因为一次格式修复重跑已完成的业务。

## 唯一回合、配对与真实结果

[engine.py](../companion_v01/engine.py) 的同步/流式入口绑定同一个 [agent/runtime.py](../companion_v01/agent/runtime.py)。插件、私人作用域、Context 与记忆 guard 的进入/退出仍在公开入口；修改循环应改 Agent 的共享实现，并验证成功、异常、取消和消费者断开。

同一模型决策可以提出多个工具调用。批次准入、并行调度和前台等待见 tools/scheduling，单次参数准备/执行见 tools/execution；后台任务与增量查询见 [jobs](../companion_v01/jobs/README.md)。工具错误、拒绝、未完成和真实终态按现有结果结构交回模型，不能静默丢弃或把 queued/running 当成功。默认无工具轮硬上限；显式配置的上限与警告由 [budget.py](../companion_v01/tools/scheduling/budget.py) 消费，本页不另外规定家族限制或强制交付阶段。

任务登记、进程终态、模型看到结果和用户收到结果是四类事实。jobs 保存真实任务状态；Agent 在成功模型响应边界确认实际请求中的结果消费，渠道保存实际交付回执。原生工具调用/结果的身份与配对必须沿请求、trace、MemCore 和回放保留；不从一段摘要猜测任务已经执行。

## 历史、动态材料与压缩

当前输入布局由 [prompts](../companion_v01/prompts/README.md) 的 builder/context 组织，提供商编码归 model_runtime。稳定提示、记忆 surface、当前动态材料与本轮工具追加各有原位置；不要按旧文档把所有记忆重新拼成每轮变化的 user_prompt。

同一任务的普通时间/播放/养成变化使用 PreparedTurn 中的原材料快照，工具集合与契约有自己的冻结绑定；身份、显式上下文或压缩代际等已有边界按原 key 刷新。[snapshot.py](../companion_v01/prompts/context/snapshot.py)说明如何读取/绑定，本页不增加新的刷新条件。

原始记忆、摘要、工具投影和模型请求证据由 [MemCore 接入](../companion_v01/memcore_integration/README.md) 与 MemCore 管理。普通历史维护和开放工具轮维护各按原机制执行；fork 使用实际提供商请求快照，不能另造一份看似相同的历史。修改阈值、投影或结果替换时，核对触发统计、当前开放回合、提交边界与下一次请求的前缀，避免把完整临时工具结果误计成已结算历史。

工具卡片、分段读取和回读凭据服务于当前任务的继续判断。短小且需要立即消费的状态/产物保留其真实结构；同一内容不同时作为时间线事件和动态材料重复包装注入。历史渲染与实际最终输出协议分别由 prompts/history 和 replies 负责。

## 能力来源与调用授权

[tools/exposure](../companion_v01/tools/README.md) 按实际客户端、身份、会话及已安装来源形成当轮能力选择。配置保存、只读目录、模型可见、服务可用和调用获准是不同阶段。客户端声明能力不等于授予权限，群存储身份也不替代真实发起人。

能力配置/审批见 [capabilities](../companion_v01/capabilities/README.md)，MCP 长连接与发现见 [mcp](../companion_v01/mcp/README.md)，插件代次与宿主接入见 [plugins](../companion_v01/plugins/README.md)。用现有已注入实例和有效配置，不另存一份工具登记表或确认请求库。

媒体/工作流接入分别在 capabilities/adapters/media、comfyui、workflows；时间线专用插件准备在 music/timeline/preparation。jobs 管任务/资产/恢复，adapter 管协议/绑定，实际文件交付归渠道。上游请求/结果和图像规范化直接使用依赖包契约。

## 文件、工作台与开发项目

| 概念 | 实际负责模块 | 核对内容 |
|---|---|---|
| 用户输入附件 | [materials/inbox、ingest](../companion_v01/materials/README.md) | 来源/作者、登记、观察、可见性和清理 |
| 工具/插件生成产物 | materials/generated、references | 句柄、来源/版本、实际文件、交付与回执 |
| 材料工作台 | materials/workspace、reading | Inbox/Outputs 等材料目录、关注/分页和安全读取 |
| 开发项目与源码 | [project_workspaces](../companion_v01/project_workspaces/README.md) | 当前项目选择、路径、搜索/补丁和执行 cwd |

这些作用域各有用途。主人共享与群镜像由 [conversation/private](../companion_v01/conversation/private/README.md) 决定：私人对话文字进入群会话，不自动复制私人文件或授予读取权限。清理/可见性变更要一起核对后端状态过滤、模型材料和前端展示来源。

## 进程、界面与数据边界

Host/多 Bot 登记、单 Bot 装配、引擎服务接线和 HTTP 请求分别见 [host](../companion_v01/host/README.md)、[bots](../companion_v01/bots/README.md)、[engine_services](../companion_v01/engine_services/README.md)、[routes](../companion_v01/routes/README.md)。领域服务持有原状态；通用后台 worker 不替代持久任务，接口 builder 也不创建第二个业务权威。

界面通过既有服务/桥接访问后端，桌面动作通过现有设备/表现端口执行。设置窗口主实现为 control-center-lab.html；断线/不可用显示真实状态。图卡、资源和文件的制作，与发送/播放分别验证。

改路径时保留实例所有权、角色包安全路径校验和原子写入；只暴露完成任务需要的路径/材料信息，凭据不进入公开快照或稳定提示。旧数据迁移与公开 SDK 兼容有实际消费者时保留，内部已迁移的源码路径不再增设转发门面。

## 维护与验证

按 [AGENTS.md](../AGENTS.md) 更新实际变动模块及交接两侧的地图，再选择必要检查。模型输入、业务实际结果、客户端表现和运行版本都需要可核对的证据；行数、目录数量或“接口返回 200”不能代替真实验收。

[隔离后端 smoke](../scripts/smoke_core_backend.py)使用临时数据/配置、loopback 模型和本地命令验证真实启动、两轮聊天、记忆连续性与关闭。真实 QQ、原生桌宠、音频设备、外部模型和 ComfyUI 等服务另做对应验收。源码提交不自动切换运行进程，更新入口见[源码到运行实例](source_to_runtime_update_v1.md)。
