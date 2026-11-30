# Harness Prompt 实验文本

组织看用途，装配看条件。正文是普通 UTF-8 Markdown，`preset.toml` 只选择版本及功能指导条件，不执行模板代码。

## 试用与回退

- `variant = "legacy"` 保持原有共同提示；`"v0.2"` 让新回合沿真实 `prepare_context` 使用实验提示，不需要重写历史、工具定义或更换模型。当前检出已于 2026-11-01 经主人确认切到 `"v0.2"` 试用。
- 一次 PreparedTurn 首次选择时捕获版本和正文；进行中的工具轮（包括同轮压缩）继续使用这份文本。新回合读取编辑后的文件。无 request_projection_state 的单次准备直接读取。
- 改回 `"legacy"` 后新回合恢复旧版，不重放已经执行的操作，也不撤销外部副作用。
- 本文件选择是检出级实验开关，不是按用户/Bot/会话保存的设置；启用会影响使用此检出的新回合。不要在共享生产实例中把它误当成仅当前会话的开关。后端已加载对应 Python 装配时，正文/开关可在新回合热读；本次 Python 装配改动仍需后端重启加载。已开始的回合保持原选择。

## 正文与扩展

| 内容 | 编辑入口 | 作用 |
|---|---|---|
| 身份与人设 | 工作身份、角色包 persona_form / persona.md 的原输入 | 独立背景，不是行为分支，不继承父角色人设 |
| 核心判断 | current_request.md | 下一步选择 |
| 上下文理解 | context_interpretation.md | 消息来源、材料状态与可信身份 |
| 回复指导 | reply.md | 所有面向用户的文字，包括工具旁的沟通 |
| 工具执行 | tool_execution.md | 任务推进、拆解、合批 |
| 目标、问题、异步 | goals.md / questions.md / async.md | 按实际能力条件接入 |
| Agent 协作 | agents.md | 根据当前职责执行、协调或共同推进；agent_message 在本轮可见且获准执行时接入 |
| 信息检索 | retrieval.md | 判断当前信息是否足够；任一类检索能力在本轮可见且获准执行时接入 |
| 自定义功能指导 | preset.toml 的 guidance 条目及相应文本文件 | 按用途挂接 |

每项 guidance 的 `path` 使用 `CURRENT REQUEST / ...`、`REPLY / ...` 或 `TOOL EXECUTION / ...`；只是呈现标题，不是模型运行路由。`file` 必须在本目录内。`requires` 按「每个子列表任一存在，且所有子列表都满足」判定：只写一个子列表就是多入口任一可用即可，写多个子列表则要求每一组都各有其一，例如两个搜索工具存其一且记忆与浏览器同时可用；省略即无条件接入，显式写空列表会被拒绝，以免把误写的 `requires = []` 读成无条件接入。

条件能力集合取当前选择与 `execution_allowlist` 执行上限之交，再排除 `catalog_only`。`resident` 与 `on_demand` 都计入：后者虽不驻留 native schema，仍在短目录可见；`catalog_only` 不驻留也不列入短目录，因此不触发对应功能指导。这只是指导装配条件，不改变能力的调用权限。`modes` 是当前渠道模式白名单，空列表不限；`async_required` 要求实际受管工具后台入口。所有条件取交集。

例如只在当前 QQ 渠道出现的回复扩展：

```toml
[[guidance]]
path = "REPLY / QQ CUSTOM"
file = "qq-custom.md"
modes = ["qq_text"]
```

自行创建对应文件后使用；没有文件、空文本、未知版本或非法路径会明确失败，不悄悄叠回旧版。

## 实际装配与边界

- 顶层为 IDENTITY & PERSONA、CURRENT REQUEST、REPLY、TOOL EXECUTION：身份提供背景，当前上下文驱动决策，行为指导按用途组织，具体能力按条件装配；不是执行流程图，两个行为分支可同时生效。
- 工作身份及主角色固定人设参考独立放入 IDENTITY & PERSONA，各只出现一次；角色包当前状态仍沿原动态材料位置。原客户端协议（含语音协议）、QQ 群/私聊关系规则归 REPLY / CLIENT CONTRACT；普通文字协议归 REPLY / OUTPUT FORMAT。QQ 工作助手仅在当前 QQ 渠道加入 QQ 表达规则。
- 工作 Agent 驱动显式提供身份与项目片段，实验不对旧大字符串做关键词删改。手工构造的 AgentSessionConfig 未提供分离身份时，原显式 system_prompt 被视为其自定义身份输入。
- 精简来源理解归 CURRENT REQUEST / CONTEXT INTERPRETATION；保密说明仍为回复指导。旧整包工具/目标/并发指导不叠入实验；Goal、Questions、Async 正文不因结构调整改写。内部 chat_prefix 压缩指令保持原独立条件。
- 项目约定保持原样。执行环境只提供宿主事实与凭据保密提醒，不再固定要求地图、依赖阅读或浏览器验收流程。
- Agent Collaboration V0.2 通过 preset 的 agents.md 接入，替换 builder 原有 AGENT COMMUNICATION 块，不叠加旧说明。角色与工作会话共用同一指导，根据当前任务判断执行、协调或兼任；人类直接在工作会话交谈时在当前会话回答，不默认转发父角色；工作会话发起协作优先使用其他工作 Agent，仅在父角色是任务请求者、人类要求或实际需要其参与时引入。Agent 委派的结果向实际请求者汇报；不默认委派，不固定递归层级或审查步骤。具体接口、回执与普通回复去向仍见工具契约。legacy 保持原通信说明。
- 实验版不注入固定历史回读步骤；摘要卡片及其来源/回读引用不变。原有 stable_system_context 贡献仍沿 system_extra_blocks 保留，不再包成通用 RUNTIME GUIDANCE。固定人设参考移出表达侧面包装，其余动态状态、摘要、原始对话和工具结果保持原位置。
- 插件既有稳定块保留原 system_extra_blocks 贡献接口与发布边界；本片不猜测第三方文本用途，不声称所有旧插件已迁移为路径化指导。新实验扩展可先用上述条目接入，不增加能力注册表。
- `prompt_audit_sections` 的 system.full 可查看本次最终指导，provider 编码仍由 model_runtime 完成。这里没有新增预览界面或调用外部模型；结构接线通过不代表模型效果优于旧版。

验证：`tests.test_harness_prompt`。装配入口见[模块地图](../README.md)，选择与边界见[指导装配](../docs/guidance_materials.md#harness-选择)。
