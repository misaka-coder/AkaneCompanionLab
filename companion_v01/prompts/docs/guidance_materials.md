# 指导装配与业务材料

[模块地图](../README.md)负责阶段入口；本篇说明稳定指引、真实身份和材料单源。正文编辑操作见 [Harness 说明](../harness/README.md)，配置值与角色包来源分别见 [configuration](../../configuration/README.md) 和 [characters](../../characters/README.md)。

## 身份与指导

- [environment](../context/environment.py)读取可信客户端/actor、profile、角色资源和宿主 builder；[profiles](../profiles.py)按渠道组装。QQ 群友和非主人私聊保留朋友关系边界，主人私聊按人设互动；昵称/好感不改变真实主人身份或授权，固定离线时长和 care 档位不强制关系台词。
- 工作会话由 `AgentSessionConfig` 提供独立身份/工作/项目片段和 `assistant_output_format=text`，父角色显示名可复用 environment 的身份解析，但不继承主角色完整人设。角色统一按 `<line>` 演出标签契约（`assistant_output_format=character_markup`）输出；历史 domain 由 [domains](../domains.py)保留 default 兼容数据语义，其值不产生工具权限或额外领域提示。
- [blocks](../blocks.py)组织客户端/角色互动，[builder](../builder.py)组织共同来源、任务及工具使用；并行提交归 tools/scheduling/policy，后台回传归 scheduling/parameters。逐工具参数来自 native schema，Skill 说明工作步骤。提示说明是指导，实际授权、结果/发送事实及结束条件由真实服务和工具回执决定。
- QQ 角色和工作 Agent 共用 `QQ_REPLY_GUIDANCE` 的标点分句/简短交付约定，但遵守各自输出协议；普通空文本不等同通信交接成功。`GOAL_WORK_RULES` 等共同指引保持稳定，目标业务文本只经尾部快照和工具结果进入。
- [output_protocol](../context/output_protocol.py)按 `(namespace, compaction_generation)` 在真实发请求且协议变更时于尾部单次持久写入 `[输出协议切换｜...]` 快照，顶部 System Prompt 保持静态 `<line>` 纯文字基线不随语音开关变动以保护前缀缓存；语种/style/caption 策略归 [voice/policy](../../voice/policy.py)，[speech](../context/speech.py)保持顶部 profile 透传。

## Harness 选择

[harness.py](../harness.py)从固定目录读取 preset 和 UTF-8 正文，绝对解析后限制目录内路径，未知版本/非法条件/空正文明确失败。`request_harness_prompt` 在 PreparedTurn 首次捕获版本与正文（含 legacy 缺席），同轮压缩或编辑不替换，新轮重新读取；无共享状态的单次准备直接读取。legacy 路径保留现有独立装配。

`HarnessPrompt.render` 按 IDENTITY & PERSONA → CURRENT REQUEST → REPLY → TOOL EXECUTION 及用途扩展组织。环境捕获对象，composition 传入本轮实际条件，builder 保留场景/声音客户端契约与插件 system_extra_blocks。标题不是运行路由；条件取当前可见选择与 execution_allowlist 交集，resident/on_demand 计入，catalog_only 不触发指导但不因此改变调用权限。

Agent Collaboration 由 preset 在 agent_message 本轮可见且获准执行时接入，角色/工作共用；工作会话结果向实际请求者交付。固定人设参考单份放身份背景，动态角色状态位置不变，稳定插件贡献仍用原接口。修改文本条件需核对角色/工作、QQ/桌面、空/受限能力与最终 provider 编码；结构通过不证明模型效果。

## 业务材料与事实单源

[contributions](../contributions.py)以 stable/turn/event_backed 声明生命周期并支持延迟读取。仅事件时间线权威时省略 event_backed 动态块，否则保留原回退；声明生命周期本身不证明事件已接入。材料由 [materials](../context/materials.py)准备，经 snapshot 冻结，渲染不另建业务状态。

| 材料 | 来源、呈现及约束 |
| --- | --- |
| 角色、人设、压缩人设 | [persona](../context/persona.py)读取角色包/PersonaCardService；运行角色包来源由 characters 管理 |
| 场景/服装/表情、原图和观察 | [visual](../context/visual.py)呈现当前选中状态/场景；后台补齐归 [vision](../../vision/README.md) 及 engine_services 视觉接线 |
| 角色资源清单 | character_resources 贡献存在时单份注入；缺失才使用 manifest 通用清单回退，切换角色/服装/渠道重新核对来源 |
| 桌面窗口/剪贴板/养成 | [desktop](../context/desktop.py)只渲染已取得材料；输入规范化归 channels/desktop/inbound/context，档位/互动锚点归 care/snapshot_context |
| 认识日期与天数 | relationship 贡献读取记忆时间线；care 只提供互动轮次/首次投喂等独有事实 |
| 媒体、音频、共听、歌词/时间线 | [activity](../context/activity.py)与 [music](../context/music.py)消费已准备 MusicTurnContext，不采集设备/触发后台/记录播放；初始触达由 [music](../../music/README.md) 的 MusicFeature.prepare_turn 完成 |
| 附件/工作台/产物 | [materials 模块](../../materials/README.md)提供 context；本目录决定请求中的位置 |
| 养成稳定指引 | [care/prompt](../../care/README.md#提示与快照)按块身份声明；无显式模式且养成关闭时在自由文本边界适配历史 persona 模式，声明式块和工作指令原样传递 |
| 编排工作区索引 | `context/orchestration.py` 从宿主会话 workspace 读取元数据，经 composition 仅注入 ephemeral_turns；校验 capability_exec 当前可用及执行上限，不发布正文，不随压缩清数据，不承诺跨重启。状态归 [tools/orchestration](../../tools/orchestration/README.md) |
| Skill/MCP/插件目录 | [skills](../../skills/README.md)、[mcp](../../mcp/README.md)、[plugins](../../plugins/README.md)持有原状态；tools/exposure 提供版本/发布权威，prompts 仅组织冻结 |

`context/diagnostics.py`只产生安全调试视图。修改贡献需核对事件生产者与读取者，覆盖空态、不可用、重复注入、角色切换与同轮时间变化。

## 验证

`tests.test_harness_prompt`、`tests.test_prompt_builder`、`tests.test_qq_private_identity`、`tests.test_subagent_engine` 核对指导与渠道；`tests.test_speech_units`、`tests.test_speech_format_tail` 核对声音块及格式；`tests.test_care_prompt`、`tests.test_prompt_fact_ownership` 核对单源/回退与历史 persona 兼容；`tests.test_prompt_context_lifecycle`、`tests.test_prompt_hotpath_efficiency` 核对生命周期与准备开销。测试通过不能替代实际提示内容和授权边界审查。
