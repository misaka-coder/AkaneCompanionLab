# 工具系统开发地图

本目录负责模型工具契约、能力展示、调用准备、批次调度与领域适配。实际进程、任务、材料、记忆和渠道状态由各自服务持有；按下表进入机制说明，再看实际实现与验证入口。

跨域入口与[工具退役评估](../../docs/tool_interface.md#工具退役评估)保留在中央导航；不能仅因Shell可实现便删除独有授权、句柄或交付边界，也不沿早期静态目录恢复旧handler。

## 按任务定位

| 要改什么 | 机制说明 | 实现入口 |
| --- | --- | --- |
| ToolSpec、Native/Typed 调用、短引用与兼容名称 | [契约与协议](docs/contracts_and_protocol.md) | [assembly.py](assembly.py)、[contracts.py](contracts.py)、[definitions](definitions/)、[protocol](protocol/)、[traits.py](traits.py) |
| 工具目录、加载、冻结、会话展示与动态 provider | [能力展示](docs/exposure.md) | [exposure](exposure/)、[提示接线](../prompts/context/tool_context.py) |
| 准备、审批、并行、前台等待、后台任务与命令 | [执行与调度](docs/execution_and_scheduling.md) | [execution](execution/)、[scheduling](scheduling/)、[命令适配](handlers/execution_runtime/) |
| JS 控制流、会话工作区与程序子调用 | [编排模块](orchestration/README.md) | [orchestration](orchestration/)、[实施状态](../../docs/plans/tool_orchestration_implementation_checkpoint_20261115.md) |
| 结果信封、反馈、分页、完成消费与静默终局 | [结果与完成](docs/results_and_completion.md) | [results](results/)、[Agent 工具批次](../agent/loop/tool_batch.py)、[完成收集](../agent/completions/collection.py) |
| 管理权限、Agent 沟通、协作房间、目标/问题与项目操作 | [管理与项目](docs/management_and_projects.md) | [handlers](handlers/)、[协作房间](../collaboration/README.md)、[项目工作区](../project_workspaces/README.md)、[Agent](../agent/README.md) |
| 浏览器动作、冻结观察、搜索提供方与证据回读 | [浏览器与搜索](docs/browser_and_search.md) | [浏览器工具组合](handlers/web_browser.py)、[工具适配](handlers/web_browser_runtime/)、[浏览器服务](../browser/README.md) |
| 附件、生成文件、文件登记、图卡与渠道交付 | [材料与交付](docs/materials_and_delivery.md) | [材料服务](../materials/README.md)、[QQ 通道](../channels/qq/README.md) |
| 记忆导航、经历、角色材料、音乐与 Skill | [记忆与内容](docs/memory_and_content.md) | [记忆服务](../memcore_integration/README.md)、[音乐](../music/README.md)、[Skill](../skills/README.md) |

## 状态与交接

- ToolSpec 是参数和属性的权威来源；内置元信息与原生 schema 是投影。`assembly` 接收已有依赖，Bot 随后补齐 QQ 与后台服务，不在包导入时创建运行实例。
- `CapabilitySelection` 保存当轮选择；展示、加载或保留 handler 引用均不授予执行权限。当前可用性、provider grant、MCP epoch、桌端租约与领域权限仍在各自准入边界核验。
- `PreparedToolInvocation` 保留同次绑定、规范化参数与 spec。模型参数错误、目标不可用、宿主实现异常分别报告；解析失败不能推成目标不可用，执行信封 `ok` 也不能替代业务结果。
- 条件参数错误优先由执行该规则的 handler 指明字段和最小修正，不回显路径、消息正文或整份 schema。若平面 schema 合法而 handler 未指出具体规则，只报告字段组合被拒，不猜测错误字段。回归入口：`test_conditional_argument_receipts`。
- 批调度安排本批调用与共同前台等待窗口；[执行服务](../execution/README.md)和[持久任务服务](../jobs/README.md)持有真实执行与完成事实。前台返回 running 不结束后台任务，发出取消不证明已停止。
- Agent 在模型请求边界消费完成结果，不中途改写已发送的请求。结果生产者保留完整正文、来源与续读凭据，通用反馈不以空文本、预览或日志字样猜测业务成功。
- 项目默认目录在调用准入读取当前选择，显式绑定优先；已准入工作和分页保持原位置。提示里的工作坐标只是当轮展示，不能覆盖后续 select/close；实际授权仍由项目与执行服务负责。
- `ToolExecutionContext.agent_session` 是宿主工作身份；授权、材料与交付仍使用各自真实作用域。记忆导航按原读取策略解析来源，管理资格使用受信 actor，不借旧发送上下文提权。
- `send_file` 等入口准备交付事件，实际发送和送达回执归渠道。插件源码目录、已安装制品、宿主已创建 handler 是不同更新对象；具体发布与生效见[插件地图](../plugins/README.md)。

## 验证入口

按修改范围选择测试，具体边界断言见各专题：

| 范围 | 测试模块 |
| --- | --- |
| 参数、协议与宿主失败归属 | `test_tool_invocation`、`test_tool_orchestration_contract`、`test_native_tool_schema`、`test_tool_call_clarity_review` |
| 能力展示、当前绑定与发布 | `test_capability_discovery`、`test_capability_exposure`、`test_tool_exposure_provider_wire` |
| 调度、等待与完成 | `test_tool_batch`、`test_tool_foreground_execution`、`test_tool_completion_boundary`、`test_agent_message_batch` |
| 结果、分页与输出事实 | `test_tool_followup_paging_contract`、`test_long_tool_result_repair`、`test_tool_result_status_facts`、`test_execution_progress`、`test_execution_output_feedback_noise` |
| 项目位置与搜索预算 | `test_project_default_cwd`、`test_project_search_context_noise`、`test_execution_output_handoff` |
| 真实 actor 与设备权限 | `test_agent_message_authority`、`test_collaboration_agent_room_tool`、`test_extension_management_eligibility`、`test_execution_satellite_volume_access` |
| 记忆与目标/问题引用 | `test_memory_model_references`、`test_goal_question_references`、`test_model_object_references`、`test_question_runtime_integration` |

隔离测试使用临时数据与空 `AKANE_ENV_FILE`，不改生产配置。模型反馈约定见[模型反馈说明](../../docs/reference/tool_model_feedback_v1.md)，耗时诊断见[分析脚本](../../docs/tool_timing_analyzer.md)；后者只汇总批次既有计时，不代表后台后续运行或模型等待时间。实际验收范围与基线失败记录在对应执行单，静态文档检查不替代行为测试。
