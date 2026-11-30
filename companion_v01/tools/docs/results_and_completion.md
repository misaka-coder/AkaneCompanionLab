# 工具结果与完成消费

工具返回、业务完成、文件登记、渠道交付和模型消费各有独立事实。本目录负责信封、模型反馈与续接决策；持久任务由 [Jobs](../../jobs/README.md) 保存，运行日志与输出视图由[执行服务](../../execution/docs/process_and_output.md)提供。调用准入与前台等待见[执行与调度](execution_and_scheduling.md)。

## 结果信封与业务状态

[results/envelopes.py](../results/envelopes.py) 的 `tool_execution_result_to_envelope` 为一次调用保留 invocation_id、反馈、事件、状态更新，以及 `ToolFollowupEnvelope` 的完整性、continuation 和诊断。通用信封 `ok` 表示收到可识别结果，不替代 capability_result 或事件中的业务结论：

- `result is None` 是 `empty_result` 错误；一个合法结果对象的正文为空则可以保留为中性空内容，两者不同。
- 未声明任何结果事实的外来对象是 `unrecognized_tool_result`，不能据此判成功或失败。server-local 回调已运行但返回该形状时，`server_local_broker_result` 同时给主循环一份 `execution_unknown` 的 Typed 结果，避免只有信封留住未知事实。
- 已声明但形状错误的 `stream_events`、`state_updates` 或 `followup_context` 列入 `result_shape_problem`，相应事实不被采信，不伪造正常空字段或完成结论。
- `_final_exec_envelope` 再处理 capability 错误、资源/策略及结果处理失败，并按命令自己的结构化事件映射状态。运行中可有正常传输回执；输入 pending/written、取消 already_ended 等仍保留各自业务状态，不能被 `ok` 升格为程序完成。

`validation_failure_result` 同时返回配对信封与执行结果，参数/准入拒绝和不可用保留原因。`broker_constraint_result` 对桌面和 server-local 的原资源/策略拒绝共用映射；`server_local_broker_result` 对 Broker 未确认结果保留真实状态及安全诊断，并提醒不要重放可能重复副作用的动作。故障归属与未知执行状态不能被反馈措辞改写。

## 程序消费的结构化结果

编排子调用使用 `result_consumer="program"`，读取正式 `CapabilityResult` 的 `value`（未提供时保留 `content`），不从模型反馈或事件文本猜成功。[编排桥](../orchestration/bridge.py) 对缺少该契约的真实 `ToolExecutionResult` 通常返回 `output_contract_unavailable`；对仍只提供明确 follow-up 正文的 legacy/text-only handler，宿主兼容层可提供成功 `{text: ...}`，但无正文仍不可用，失败事件不会升级为成功。业务 `partial` / `complete` 等非错误状态不等同异步任务生命周期，仍留在结果数据中。

记忆与执行工具的 `output_schema` 描述程序值。记忆 source 导航来自原生证据侧车并签发原作用域短引用；命令、查询、取消、输入以及审批/未知引用错误均保留真实状态。`CapabilityResult.status="ok"` 只表达这次非错误观察，不能把运行中、取消请求或输入写入提升为实际完成。验证见 `tests.test_orchestration_capability_results` 与 `tests.test_orchestration_memory_flow`。

新增内部 handler 优先用 `operation_tool_result` 提供业务对象；外部 Adapter/插件返回正式 `CapabilityResult`，显式 `value`（含 `0`、`false`、`null`）不被展示正文覆盖。未提供 value 的外部纯文本且无 output_schema 时统一包装为 `{text}`，不要求调用方解析展示 JSON。`broker_capability_result` 为桌面 Satellite / open_browser 共用同一结果工厂：仅确认 `succeeded` 才发布成功 value，`execution_unknown` / `unavailable_before_dispatch` 和失败保留错误与原证据。截图在图片登记删除 `imageBase64` 前复制程序业务值；登记结果、模型图片与公开生成句柄仍经独立事件传递，不修改设备输出契约。

program 消费者跳过插件模型预览，不跳过已验证的产物/审批事件。[编排宿主](../orchestration/host.py) 把实际子调用产生的 `file_ready` / `generated_file_ready` / `file_unavailable` / `capability_approval_required` 交回外层正常渠道管线；查询历史证据不重新投递。事件只表达登记或交付意图，QQ 实际发送与送达仍由原渠道处理。跨工具验证见 `tests.test_desktop_program_results`、`tests.test_program_output_contracts`、`tests.test_orchestration_document_delivery`；最后一项安装真实文档插件、并发生成并检查原文件，QQ 验收仅替换网络传输，不向真实用户发送测试文件。

`capability_exec` 的模型正文按子调用展示已选内容和状态，不是程序结果 JSON；读取业务字段仍用结构化值。每项的任务回读沿原作用域与分页，整份返回超出展示预算时沿 [编排结果投影](../orchestration/README.md#程序侧结果)提供的完整材料续读。

## 生产者拥有逻辑页

[results/feedback.py](../results/feedback.py) 的 `shape_tool_followup` 在结果进入模型轨迹时保留生产者正文：

- 正文空使用中性占位，不推导执行成功。
- `producer_bounded` 页面保留完整逻辑单元和可执行 continuation，不再进行通用字符截断；其他内部结果同样原样保留，分页由生产者负责。
- 声明 `complete=False` 却没有 continuation 时追加明确的不完整说明；不以预览、空文本或“本页已结束”假装整个来源读完。
- 通用边界不引入新路径；存储边界的凭据/路径清理与分页是各自的契约。

`max_result_bytes` 尚不是通用反馈层的硬保证；`shape_tool_followup` 没有完整结果存储与 spec 绑定，不能凭 `producer_bounded` 推导所有出口都经最终字节核验，也不能在这里盲截 JSON 或记忆证据。Jobs 的持久正文 since 查询会复核最终字节数并无损子分页（见[查询边界](../../jobs/docs/execution_lifecycle.md#前台等待与查询)）；统一即时结果和记忆各视图的硬预算仍需生产者级存储/续读接线。

[ToolTraceMixin](../../engine_services/tool_trace.py) 消费同一反馈边界；`build_multi_tool_followup_context` 区分仍可继续、预算结束与实际不可用，不从日志字样猜业务成功。`append_structured_artifact_receipts` 只根据当前结果的 `generated_file_ready` 事件补充正文尚未包含的生成句柄，按 handle 去重，让下一工具可直接使用；它不是全工作台清单，也不表示文件已发送给用户。交付机制见[材料地图](../../materials/README.md)。

[results/events.py](../results/events.py) 的 `build_tool_working_stream_event` 经 [ToolProtocolMixin](../../engine_services/tool_protocol.py) 构造 `assistant_working`：它是中途工具进度，不是最终用户台词；实际展示或发送由渠道消费链决定。

## 命令输出、资源与终态回读

首次运行、状态查询和后台完成共用执行服务的输出视图。工具侧入口为 [receipts.py](../handlers/execution_runtime/receipts.py) 的 `ExecutionReceiptMixin._mapped_result`、[control.py](../handlers/execution_runtime/control.py) 的 `ExecStatusToolHandler` 及 [completion_reader.py](../handlers/execution_runtime/completion_reader.py) 的 `ExecutionCompletionReader`。

- 默认命令首屏及无 cursor 查询使用 head_tail，带 cursor 查询默认 since；显式 head/tail/range/search 是同一日志上的观察视图。展示范围、是否省略和 next_cursor 分别表达各自事实，进程终态不表示已读完日志。
- 普通 Jobs 结果默认顺读原逻辑页，可显式选择视图并标明来源为 tool_result，不将结构化工具正文擅自改成日志摘要。line_count 约束非 since 的机械视图，since 保留原增量页预算。
- 回执恢复短 task/page 引用后重建模型视图，仍保留启动异常、非空原因、资源登记说明和通知登记失败的 `feedback_notes`。since 也保留 `output_open_after_exit` 警告；退出码 0 不证明输出管道已关闭。
- 模型正文只在可执行续读提示中给出 cursor，不在 JSON 页首重复；完整 DTO、state 与 envelope 仍保存游标。fallback 页首不重复墙钟时间，诊断时间仍由 state 保存；终态、退出码、原因和页完整度保留，供请求消费核证。
- 运行中无待展示省略内容或 since 本页安静时提供可用 `status_query`；已有待读内容时提供真实 `next_call`。continuation 绑定原 task_ref/cursor，不附加强制等待量，等待策略归调度。
- `progress`、`output`、`output_view` 与原执行状态一同进入 `capability_execution`，只报告观测事实。输入 `written` 与实际程序输出、取消请求与确认停止分别处理。
- `ExecutionCompletionReader` 保存同一 run_id、原 owner 和初始增量 cursor；完成观察可更新该 cursor，再以零等待读原任务并应用默认首尾视图，支持原 cursor 回读。unknown/unavailable/execution_unknown 将完成页标为不完整，不假称输出已全部可用。
- `_settle_resources` 只有已知 completed 才 `register_outputs`；已知 failed/timed_out/cancelled 或确认未启动才按原分支清理。查询失败/不可用不证明执行结束，保留绑定以便后续权威结果。部分输出登记失败必须说明未登记部分，已有句柄仍可交接；登记不等于交付。

任务引用恢复、ownership、输出读取权限不因短号或模型呈现变化而放宽。改变视图或产物反馈时应同时核对首次运行、显式查询、短引用重建、since、后台完成这几条入口。

## 完成何时进入模型

[Agent 工具批次](../../agent/loop/tool_batch.py) 记录每个调用及配对结果；[完成收集](../../agent/completions/collection.py) 在安全模型请求边界追加原 Job 的终态证据，不中途改写已发送的模型请求。原始完成身份与每轮 `completion_boundary_source_id` 呈现身份不同，跨轮呈现不创建新的任务完成事实。

- `collect_turn_completions` 通过当前 completion work 收集证据并写入 MemCore；`seed_idle_completion_results` 从可信唤醒携带的 Job ID 恢复原 owner、角色、渠道与 Agent 目的地，并检查终态、撤权、取消、消费和 followup 条件。知道 Job ID 本身不够成为可消费证据。
- 持久受理、完成发布、模型请求中实际呈现、模型消费是不同阶段；消费确认依原请求观察边界，不能把读过索引、已发送通知或前台返回 running 当完成消费。
- 自动通知撤销不清除原结果，后续显式查询仍受原权限/分页约束。前台窗口结束、普通最终回复或预算耗尽不隐式 join 所有未结束任务。

持久完成发布、去重和消费权威见[Jobs 完成交付](../../jobs/docs/completion_delivery.md)，Agent 侧请求观察和证据配对见[工具循环](../../agent/docs/tool_loop.md)。修改完成接线时同时核对主角色与工作 Agent、Native 与既有请求观察的真实入口。

## 共同续接与静默终局

[results/continuation.py](../results/continuation.py) 的 `resolve_followup` 把消费者、显式 followup、失败和撤权合成 `FollowupDecision`；`bind_result_followup` 结合当前工具上下文，`job_followup` 对持久 Job 使用同一决策。

`declared_followup` 只在兼容边界读取旧 `model_followup=optional`／长任务 `completion_mode`，转换为共同的required/auto/none；当前结果可显式要求或释放模型消费者。`finish_turn` 的宿主参数与插件完整业务schema分层：业务自己声明同名字段时仍按业务参数处理，不能把它一律剥除或视作宿主收尾许可。消费者要求、错误、撤权与实际交付管理仍按下列共同决策核验。

- 撤销作用域或 program 消费者不要求模型；普通模型消费者的未处理错误要求续接。显式结果需求（包括任务作用域）优先于普通的无续接声明。
- `none` 可释放模型消费者；`auto` 只有 `allow_end` 与 `delivery_managed` 同时成立才允许直接结束，不能只凭某个工具“成功”静默收尾。
- `can_finish_tool_batch` 要求非空批次中每份结果都具有正式决策且不再需要模型；任一未声明、失败未处理或仍需模型的结果均阻止整批静默结束。已撤权错误按原规则处理。
- [execute_tool_round](../../agent/loop/tool_round.py) 只有工具证据已配对、MemCore 无失败，且收集完完成、Agent 消息及插话/停止控制后没有待处理输入，才生成 deliberate silence 并走既有终局。它不绕过人类插话，也不制造额外模型答复。

Agent 通信 `finish_turn=true` 仅在 send 真实受理后参与此共同策略；默认继续，read 不支持该参数，失败仍需处理；它不等待收件人完成。具体身份与通信约束见[管理与项目](management_and_projects.md#agent-通信与会话管理)。

## 修改与验证

- 可识别/未知结果、宿主失败和信封完整性：`tests.test_tool_call_clarity_review`、`tests.test_tool_result_status_facts`、`tests.test_executor_broker_diagnostics`。
- 长页不截断、空结果、中断链、Unicode/CRLF 无损分页：`tests.test_tool_followup_paging_contract`、`tests.test_long_tool_result_repair`；产物交接追加 `tests.test_workspace_artifact_handoff`。
- 默认/显式/since/短引用/完成输出、管道未关闭和通知失败：`tests.test_execution_output_views`、`tests.test_execution_output_feedback_noise`、`tests.test_execution_progress`。
- 完成隔离、请求边界、取消撤销、整项预算、终态仍能续读：`tests.test_tool_completion_boundary`；实际进程验证在其中 `RealExecutionCompletionTests`。
- 消费者与整批终局、插件静默交付和真实 Agent 汇报：`tests.test_tool_continuation`、`tests.test_plugin_followup`、`tests.test_agent_message_continuation`；中途事件与最终交付区分见 `tests.test_native_web_search_tooling`、`tests.test_turn_mainline_contract`。

静态链接检查不能证明上述运行行为已验收；本轮执行范围由交接记录另行报告。
