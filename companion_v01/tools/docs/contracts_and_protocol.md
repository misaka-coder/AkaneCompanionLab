# 工具契约与调用协议

本专题说明工具如何从权威定义进入真实调用，以及模型短引用如何恢复到领域身份。能力展示与当前执行绑定见[能力展示](exposure.md)，模块入口见[工具地图](../README.md)。

## 装配与上下文

[assembly.py](../assembly.py) 的 `build_builtin_tool_handlers` 由 [engine_services/tool_capabilities.py](../../engine_services/tool_capabilities.py) 调用，接收已有业务服务、执行资源桥和当前 Bot 的真实身份来源，创建内置 handler；Bot 再补齐 QQ 与后台运行接线。包导入不建立运行实例。目标、问题与主动记忆分别复用共享 GoalService、QuestionService、MemcoreManager；问题入口同时绑定真实接收端与委派资格 provider。文件、音乐和表情工具接收原有制作/渠道服务，不自行建立发送台账。

[contracts.py](../contracts.py) 定义 `BaseToolHandler`、`ToolExecutionContext`、`TaskExecutionScope`、`ToolExecutionResult` 和 `ToolFollowupEnvelope`。结果的正常空内容、真实错误、生产者完整性和续读声明是不同事实；详情裁切与分页仍由结果生产者负责，通用消费者不能从空文本推断成功。

`ToolExecutionContext.agent_session` 使用 [AgentSessionScope](../../agent/contracts.py) 表示宿主工作身份，普通 profile/session/character 字段仍承担授权、材料与发送作用域；记忆入口使用自己的规范化读取坐标。目录解析先尊重显式 cwd/managed task scope，否则在调用准入读取当前项目选择；提示中的当轮坐标不能覆盖稍后 select/close。新委派继承准入时的目录，继续已有 Agent 保留自己的绑定，显式 cwd 只覆盖本次操作；已准入任务和分页不随后续选择漂移。真实路径和输出授权归[项目工作区](../../project_workspaces/README.md)与[执行服务](../../execution/README.md)。

## 定义与属性

ToolSpec 是参数、风险、确认策略及执行属性的权威。领域定义位于 [definitions](../definitions/) 或专属 handler；[builtins.py](../definitions/builtins.py) 的 `TOOL_SPEC_BY_TYPE`、schema 别名与元信息是投影，不维护另一套 schema。`BaseToolHandler.tool_metadata` 从实际 handler 的当前 spec 调用 `_project_tool_metadata_from_spec`，保留 family、operation、预算和别名；默认内置表只提供兼容快照，动态 schema/risk/confirm 不能回退成静态默认。没有 ToolSpec 的 handler 保留接口允许的默认元信息，不伪造契约。

[traits.py](../traits.py) 的 `spec_is_read_only` 只认 `idempotency=read_only`；低风险、幂等写、effects 名称和有无文件产物均不能证明只读。`project_tool_metadata` 不允许产品分类把 effectful 或未知契约重新标为 read。内置、adapter、桌面卫星与 ContractBoundHandler 共用这个投影。批调度读取本调用当前绑定的 spec，契约缺失或读取异常保守串行；宿主显式 `parallel_execution` 保留，权限、审批和领域锁不被该属性取代。

定义按业务归属分组，修改时核对实际消费者，不复制简单包装关系：

| 定义入口 | 消费与独有边界 |
| --- | --- |
| [attachment](../definitions/attachment.py)、[workspace](../definitions/workspace.py)、[delivery](../definitions/delivery.py)、[text_cards](../definitions/text_cards.py)、[media](../definitions/media.py) | 附件、材料目录/读写/登记、文件/表情/QQ 音乐交付、图卡、媒体获取与检查的 ToolSpec；handler 与内置查询表共用定义。制作、登记、发送仍由各领域持有。 |
| [desktop](../definitions/desktop.py)、[browser](../definitions/browser.py) | `desktop_satellite_spec` 供桌端适配器构造；浏览器定义与托管/个人后端的公开动作同步，观察与续读见下节。 |
| [execution](../definitions/execution.py)、[project_workspace](../definitions/project_workspace.py) | 命令运行/输入/查询/取消与项目选择/检查/写入/补丁；状态和大小预算分别取原执行/项目服务。 |
| [goals](../definitions/goals.py)、[questions](../definitions/questions.py)、[initiative](../definitions/initiative.py) | 领域状态、大小上限及动作字段；schema 不接受模型自报身份或赋予续跑资格。 |
| [memory](../definitions/memory.py)、[memory_notes](../definitions/memory_notes.py) | 记忆导航和角色上下文、主动经历；宿主呈现字段不替代原读取授权，主动经历无任意 namespace 参数，不要求每轮或固定次数写入。 |
| [discovery](../definitions/discovery.py)、[mcp](../definitions/mcp.py)、[extensions](../definitions/extensions.py)、[skills](../definitions/skills.py) | 发现、展示管理、MCP、插件与 Skill 的公开定义；加载/发布/执行权限分离，管理准入由实际 handler 核验。 |

## 动作参数与领域契约

[protocol/action_arguments.py](../protocol/action_arguments.py) 用同一必填/可选字段表生成 `action_usage` 并供 `action_argument_error` 检查，复用 CapCore `validate_tool_spec_args`。错误只返回 executed=false、action、field、reason、hint，不回显用户正文或整张 schema；状态冲突、身份和事务仍归领域 owner。调整字段表须同步 normalize_call 和原生描述，不引入 provider 专属条件 schema。

- 目标 `GOAL_TOOL_SPEC` 直接取目标领域状态和大小常量；create 的 changes 只初始化完成标准、进展、下一步与清单。get 省略 ID 读当前目标，list 为索引，变更返回短引用/revision/status 与执行回执。active 与 armed 分离，保存、最终回复、全勾清单均不推导完成或自动执行；blocked 可关联唤醒，pause 禁止，停止或重启不自动恢复资格。未知引用先 get/list，旧修订先 get 后判断，不自动重试。
- 问题 `QUESTION_TOOL_SPEC` 与问题领域共享正文、选项、ID、kind 上限。publish 同步返回 questionN/revision/pending，不等待答案，也不证明已展示、已读或已消费；single/multiple/text 和稳定 option_id 保持领域语义。get 默认 standard 保留完整业务内容、真实回答及必要投递状态，诊断才用 full；detail 只允许 get。关联 goalN 仅关联，不授权。
- 主动规则 `build_initiative_rule_spec` 从实际活动目录生成目标和选项，清空旧 hash 后由 CapCore 重算，不手写第二份枚举。触发词汇与嵌套验证归 [initiative](../../initiative/README.md)。decide 仅记 pending 备注，once 在正常开口或沉默结算后完成；没有浏览不算失败，空通知不请求模型且静默结算，persistent 等待下一触发。wrap_up_after_minutes 默认 5，只提醒收尾、不剥夺工具与交流能力。goal_id 在真实 scope 解析，update 省略保留、空串解除；独立提醒不受目标完成影响，wake_context/actor/ref 不属于模型参数。

## 工具专属呈现与续读

- 浏览器：个人 Chrome 默认 text，snapshot/elements/read_text 分别提供结构、控件与 AX 文字；screenshot/visual 不要求先有 AX，hybrid 可附图。托管默认 hybrid。个人续读保持返回的 session/epoch/view 和完整 continuation；托管续读同时满足公开 action 必填与冻结快照约束，不重放动作。个人任务标签动作要同步公开契约、私有传输与 Rust 校验，见[个人浏览器](../../browser/docs/personal.md#contract)。
- 命令：run/query 共用 output_view、line_count、start_line、query、context_lines，search 是字面匹配；cursor 与 since 配合。无 cursor 命令默认 head_tail，普通 Jobs 结果默认顺读 producer 原页，显式选择才用机械视图；line_count 限制非 since 视图，since 保持原增量预算。progress 只报告已知时长、捕获字节和静默时长，不推断卡死；行动提示来自 `scheduling/parameters.TOOL_EXECUTION_HINT`。input_resources 使用独立暂存且省略 cwd，output_globs 可登记执行根或授权项目内本次新增/变更文件，包括项目内真实绝对 cwd。
- 项目检查：动作各自接受的字段明确分开，首读无 cursor，续读使用返回凭条；Responses 是否 strict 由模型协议层统一决定，不在工具内添加供应商分支。glob 与领域共用匹配器。补丁跟随 `ProjectPatchSyntaxMixin`：每文件一段、hunk 按原序，首个 @@ 可省略，裸空行作 context，EOF 标记定位尾部；匹配依次放宽空白/常见标点，同级重复取游标后首处，需要后处时增加锚点/上下文。保留纯上下文后插入与字节保留约定，无匹配返回 similar_regions。预检拒绝、提交失败、回滚失败必须分清，不承诺所有失败都恢复全部文件。
- 记忆：`_conversation_read_contract` 只在包契约外补充宿主短引用用法；类型/范围/枚举保持包契约。timeline/browse/open 的 include_diagnostics 可以与 cursor/match_ref 共用，只改变同次呈现、不改变证据、签名或 selector；retrieve 不曝光未接入字段。默认保留来源、范围、不完整警告与续读，来源头由调用专属结构化行生成，不正则清洗用户正文或冻结历史。

## Native 与 Typed 调用

[protocol/schema.py](../protocol/schema.py) 从 ToolSpec 投影 provider 安全工具名与原生 schema；对本次实际曝光的原生声明，从同一 `output_schema` 经 [typescript_view.py](../exposure/typescript_view.py) 派生仅含返回部分的 TS 说明并追加到 `description`，字段说明、必填性、枚举和约束不截断，不要求再调用 `capability_load` 才能读返回契约。附录只改变 provider 展示，不回写 ToolSpec、schema hash 或冻结目录，不额外暴露非 resident 工具；无输出契约时明确 `unknown`，不猜业务字段或默认 `.data.text`。程序 `tools.call` 的业务值在 `.data`、错误在 `.error`、已登记产物在 `.artifacts[].handle`，该信封不冒充直接原生调用的展示格式。长篇流程与操作手册仍由 owner 单独维护，不在生成层复制输入或教学。

[native.py](../protocol/native.py) 的计划只描述本次请求实际交给 provider 的 schema，`native_tool_capability_ids` 从实际声明取得曝光事实，不另维护第二份允许名单。provider 请求编码和同步/流式提取归 model_runtime 与 services；Chat/Responses、Anthropic、Gemini 的现有转换保留这段 `description`，JSON Schema 仍为执行校验权威。展示取已发布的冻结 spec；进程加载新生成代码后重新构建原生声明，不改写已发送请求或历史。

[invocation.py](../protocol/invocation.py) 的 `ToolInvocation` 默认 source 为空，宿主 Typed 调用显式保留调用身份；`invocation_from_call` 要求显式 source。[parsing.py](../protocol/parsing.py) 的 `parse_tool_call` 接收 Typed 对象或真实 provider 分支提取的 Native 映射，后者必须有有效 source 和配对 ID（provider 省略 ID 时由提取边界生成）。source/id 只是 wire 完整性，不是任意 JSON 的认证：模型正文在 runtime 进入内部结果前剥离私有 carrier，只有实际 tool transport 建立载体。正文叙述、URL、重试措辞及嵌套业务 JSON 不合成动作。

规范化和准备重建保留原 ID、source、model_name、原模型参数、调度 sidecar、receipt 与冻结 selection。`BaseToolHandler.call_arguments` 剥离 type 和 `_tool_*` 元数据，业务参数、原 wire 参数与 transport 身份分开。真实 Native 的未知工具或参数错误仍保留调用并产生一份配对拒绝结果，不静默丢掉决策。准备阶段绑定/验证同次调用一次；参数错误、当前无绑定、宿主异常分开记账，不能把 resolver 异常叫成目标不可用。详情与调用当前实现的冻结/执行分离见[绑定与执行复核](exposure.md#绑定与执行复核)。

[protocol/evaluation.py](../protocol/evaluation.py) 是 Native 离线决策评测，不是在线调度。默认且唯一 mode 为 native，请求前拒绝不支持的 mode；只取 runtime Native carrier，夹具使用固定配对 ID，live prompt 配实际 schema。统计保留真实失败、fallback、unsupported、无效载体与 eligibility；CLI 和 acceptance gate 使用同一 Native 指标。`_DryRunMemoryService` 的 renderer 接受 include_diagnostics，但离线替身不证明真实来源、回执或消费。

旧[ToolSpec提示单源迁移](../../../docs/archive/tool_protocol_presentation/legacy_tool_prompt_migration_v1.md)与[Legacy JSON移除实施](../../../docs/archive/tool_protocol_presentation/legacy_json_tool_call_removal_execution_plan_v1.md)保留先后决策、完整契约取代简签名和旧失败／未验事实；其中renderer、正文JSON动作和后续派工不再是运行契约。[旧入口退役记录](../../../docs/archive/tool_protocol_presentation/retired_host_tool_surfaces_v1.md)也不意味着当前持久Agent或后台服务被删除，不能拿阶段工具名代替本次真实目录。

## 持久短引用

[protocol/references.py](../protocol/references.py) 在模型边界映射原身份，复用 HostJobStore 的同库事务引用表，支持并发稳定分配、重启恢复且编号不复用；不改变领域主键、HTTP DTO、执行信封、原生调用 ID 或冻结历史。

- cmd/task/page 按 profile/session/character/channel、群作者、工作 Agent、task_scope 隔离。`resolve_task_call` 在普通 Jobs 路由、命令查询和输入审批指纹前恢复真实任务/输出位置；page 必须匹配同一工具与任务。缺失、跨 scope、不匹配明确失败，旧长 ID 和原 cursor 继续兼容。恢复不授权，Jobs/provider 仍核验原 owner。受理、查询、分页、后台完成使用同一 task_ref，内部保留原 run/job ID。
- goalN/questionN 使用真实领域坐标分区，仅转换明确对象字段；未知短号明确报错，写入仍走领域版本比较。提示目标快照、新答案与工具共用同一对象引用。
- initiative_rule 的 ruleN 额外按真实渠道隔离，持久映射用于规则、决定与历史 DTO 的已知 rule_id 字段；update/remove/decide 在领域读取前解析，未知短号提示 list/status 恢复。领域记录、state_updates 和自由文本保留原值，无引用存储时仍展示原 ID。
- manage_goal 的模型回执只保留 execution.available，不重复 auto_continue_available；程序消费者仍保留兼容别名。available、armed 和目标 status 各有独立语义，不互相推导。
- 工具记忆卡 memN 按原 `memory_scope` 规范化 namespace 后分配，主人共享记忆使用 master namespace，工作 Agent 使用自身坐标，不把执行控制权限变成记忆隔离。新工具记录保存来源引用，渲染器只绑定新记录；原状态、精确预览、回读方式、旧 canonical 和冻结记录不变。

公开任务头与引用解析变化须核对 [request_receipts.py](../../agent/completions/request_receipts.py) 的 `request_completion_jobs`：仅成功模型响应后确认实际请求中的终态消费，running、失败或未发送结果不能提前消费。

## 记忆导航引用

[protocol/memory_references.py](../protocol/memory_references.py) 的 `MemoryModelReferences` 将 memory/source/match/page 短化，target 保存原 ID/签名、工具与 conversation。自动提示可传已经原 owner 规范化的 coordinates；工具入口使用 context/read_policy。主角色 private alias 借原 `MemoryReadPolicy._private_scope` 取得共享坐标，Agent 不归一到父角色，同 namespace 同卡复用编号。

`present` 只遍历原生导航容器和明确字段，消费调用专属原生行侧车生成来源头后移除侧车；无结构化行的包渲染正文不做全局替换。显示副本可省略 receipt、source_descriptor、request_hash、result_hash、raw_result_hash 与重复 logical-unit ID，内部账本与 `content.result` 原文 JSON 不递归修改。旧 memN 工具卡不分配或重解释为导航引用。

入口先恢复来源，再交 `MemoryReadPolicy.prepare` 验证原签名与权限，不回写证据 receipt。跨工具 page、未知号、混合来源返回固定普通错误；恢复凭条不是授权或重新签名。

## 验证入口

按修改范围选用：

| 范围 | 测试模块（tests 下） |
| --- | --- |
| 装配、Typed/Native 与参数准备 | `test_execution_wiring`、`test_tool_invocation`、`test_tool_orchestration_contract`、`test_tool_call_clarity_review`、`test_native_tool_schema`、`test_native_tool_output_descriptions` |
| 正文与 transport 隔离、Native 配对 | `test_native_tool_body_boundary`、`test_native_web_search_tooling`、`test_tool_decision_eval`、`test_native_web_search_acceptance` |
| 当前属性、元信息与调度 | `test_tool_execution_traits`、`test_tool_batch`、`test_tool_foreground_execution`、`test_plugin_managed_artifacts`、`test_initiative_activity_extensions` |
| action、目标/问题/主动规则 | `test_action_tool_contracts`、`test_goal_tool`、`test_question_tool`、`test_question_runtime_integration`、`test_initiative_rule_tool`、`test_initiative_lifecycle` |
| 专属定义、资源与项目 | `test_browser_page_paged_snapshots`、`test_personal_browser`、`test_execution_resources`、`test_project_workspace`、`test_project_tool_feedback`、`test_project_default_cwd`、`test_subagent_engine` |
| 引用与旧名称恢复 | `test_tool_references`、`test_tool_completion_restart`、`test_model_object_references`、`test_goal_question_references`、`test_tool_name_migration` |
| 记忆导航与呈现 | `test_memory_model_references`、`test_memory_conversation_selection`、`test_memcore_sources_batch`、`test_memcore_keyword_catalog`、`test_memory_navigation_mode`、`test_memory_evidence_projection`、`test_memory_workflow_feedback`、`test_memory_feedback_runtime`、`test_experience_memory` |
| 结果完整性与加载 | `test_tool_followup_paging_contract`、`test_tool_exposure_memcore` |

## 兼容名称

[protocol/names.py](../protocol/names.py) 的 `canonical_tool_name/canonical_tool_keys/canonical_legacy_call` 只在输入、保存配置与旧任务恢复边界解释历史业务名称，新目录发布当前名称；只转换业务路由 type，不改原模型名称/参数 sidecar、provider 调用 ID、已冻结 schema、历史正文或已发布前缀。capability_invoke 保留完整外层参数。

审批配置沿名称规则将旧权限作用于当前能力；同一保存对象新旧键并存时明确新键优先，未配置权限继续原审批策略。历史任务与工作台资源恢复仍保留原任务/事件身份，别名不授予权限。改映射时一起核对原生 wire 配对、审批、展示、旧 job 与重启恢复。
