# 请求快照、压缩与有限到期维护

返回[记忆接入地图](../README.md)。选段、卡片/摘要、row_version/hash CAS 和原子发布归独立 MemCore；宿主只提供真实快照、模型接线与同 namespace 的调度。主要实现：[requests](../compaction/requests.py)、[scheduling](../compaction/scheduling.py)、[maintenance](../compaction/maintenance.py)、[observations](../compaction/observations.py)、[model_route](../compaction/model_route.py)、[adapters](../adapters.py)。

<a id="snapshot"></a>
## 完整输入与来源绑定

`capture_compaction_request` 绑定正常聊天请求最终发送的公开消息、实际 provider profile、每条消息的持久来源、待处理任务，以及组装时所用投影的 `compaction_generation` 与 `projection_generation`。来源按编码后仍存在的历史和当前消息槽位映射；没有持久来源的系统、临时或重试内容不冒充证据。宿主私有 transport 留在内存，不写入投影账本或日志。

流式与非流式路径只有在供应商成功结束后才回报该次请求的正整数总输入 tokens，包含命中的缓存输入。usage 闭包绑定精确 namespace/profile/请求：`report_chat_input_usage(snapshot, input_tokens)` 接受才调后台维护。未发送的预览、缺用量、迟到或已失效请求、自用维护请求都不提供压力授权；不以本地估算替代，也不另发测量请求。两种摘要 transport 都走这条采集路径。

宿主独立保护硬窗口：先扣除输出预留，再估算完整待发请求（不只数本轮工具）。[Agent 请求 owner](../../agent/generation/request.py) 在有硬窗口压力时可尝试应用既有正常聊天用量已经授权的维护，并刷新投影；仍放不下则由 [prompts 输入预算](../../prompts/context/budget.py) 按完整可安全裁剪的消息组处理，不凭估算允许压缩。

### MemCore 两级维护契约

- 一级默认 `200000`，比较实报的整份聊天总输入量。有来源和载荷一致、配对完整且有收益的工具批次时，用收卡前的实际请求快照生成一份任务承接小结（已核实进展、下一步、待验证与回读入口），与该批可回读卡片同事务发布。只在原槽替换结果正文；调用、参数、回复与原件不变。小结为空、失败或捕获已过时，不发布卡片，也不对同一捕获反复请求。正常关闭回合不自动收卡。
- 二级线为 `ceil(一级阈值 × history_compaction_ratio)`，默认 `180000`，采用 **fork-and-replace** 机制（`memcore-kernel 0.1.34+`）。一级发布后，等同 profile、用上相关新卡的正常请求实报仍到线则直接尝试二级，线下结束本次衔接。没有可收批次，或承接小结未能发布时，二级可直接执行并保留显式 `tool_card_reason` / `tool_card_failure_code`。若二级结构性 `not_due` 且实报仍达一级线，允许再走安全一级批作为无死锁减压阀。
- 二级直接以实报验收的 `R.messages` 末尾作为安全切点（不再硬保留最近两轮或因开放回合阻断）：仅当末尾为 `<= 6,000` tokens 的纯粹普通用户对话且退 1 槽仍工具配齐时保留该槽热尾，工具循环、超大贴文和运行态上下文均为零留尾。核心同时核验 payload 与条目级 `(turn_id, correlation_id)` 工具配对（含 `canonical_user_assistant`）、来源、顺序与有效投影。后台总结期间前台继续追加工具、正常无注解关闭 `OPEN` 回合或发起新请求**不再**导致旧切点作废；事务 CAS 仍严格重校 `compaction_generation`、切点前连续前缀、切点内行版本与投影哈希。开放回合原刺激归档后，宿主凭 `ContextSurface.current_source_summarized` 保持历史完整、不重放已归档图片、截断超 4,000 字原请求为轻量承接锚点且不将其计入 `persistent_message_indexes`。
- 结果 `compacted` 带 `compaction_stage=tool_cards` 或 `history`。`not_due` 可带等待实报、等待当前／卡片投影实报，或 `tool_card_batch_not_ready`；遇 `history_prefix_no_savings` 施加本地失败冷却以防紧循环空转。同一次维护转入二级时，日志保留一级未发布的原因或二级无法应用的原因，成功回执来自实际提交的阶段。

`ContextSurface.tool_card_handoff` 只报告实际完整应用的最新一级发布组。一级事务保存当次捕获上下文的最后一组公开来源，宿主按 `tool_card_handoff_after_source_ids` 在该边界插入一条模型生成参考，后续工具结果和新轮追加在它后面。旧发布沿已应用卡片组的末尾回读。锚点或完整工具配对不可用时省略小结。小结只有请求用途，只有实际应用的发布组能标记闭合工具槽的 `tool_card_applied`。

压缩提交时，其切点后可能仍有上一代追加的目标快照或输出协议。下一代过滤这些记录时，宿主仍须将其完整来源组交给 `request_background_source_groups`；MemCore 0.1.37 起按受信环境类型验证其合法缺席，不能仅按文本相同或 ID 前缀忽略。缺失普通用户消息或工具证据仍拒绝二级压缩；一级 `compacted/tool_cards` 不代表二级已提交。

<a id="routes"></a>
## 模型选择与配置边界

`model_route` 保持显式会话选择优先，完成回合的模型快照不能覆盖更新的用户选择。工作 Agent 用其绑定模型/窗口。一级承接小结与二级历史摘要共用维护 transport：`chat_prefix` 沿使用实报的真实冻结前缀，失败不偷偷换路线；默认 `independent` 发送公开证据，不携带私有续传。两者不改变实报条件或选段。`MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER`、`MEMCORE_HISTORY_COMPACTION_RATIO`、`MEMCORE_COMPACTION_REQUEST_MODE` 均在后端重启、重建 MemCore 实例后生效。

普通独立摘要由 [model_runtime/targets](../../model_runtime/targets.py) 与 [calls/api](../../model_runtime/calls/api.py) 解析：`MEMCORE_SUMMARY_MODEL_NAME` 留空不建专用 bundle，跟随当前会话聊天模型/客户端；只指定摘要模型则复用当前聊天客户端但固定该模型；模型及专用 key/base 全配才用独立路线，key/base 只配一项时不可用，不混凭据。manager 按真实 namespace 保存显式选择（含恢复默认的空串），无 prefix 的 adapter 在每次调用／重试时读惰性 provider，排队任务不固定旧选择；已经发出的请求保持原目标。这不覆盖冻结前缀维护。

[lifecycle](../lifecycle.py) 把 `MEMCORE_LLM_TIMEOUT_SECONDS` 注入核心 config：默认/缺失/零为 180 秒，正值限定 1–600 秒，显式环境配置优先、后端重启生效。单次预算约束首次协议响应/协议 read idle，不是首正文 deadline，也不是所有重试总限；reasoning/heartbeat 不能冒正文或无限延长总预算。

<a id="adapter"></a>
## 严格完整接收与真实失败

`AkaneLLMClient.call` 为一次维护建立独立 600 秒 RequestBudget，包含所有发送/兼容/修复/等待，实际 SDK 准入最多 `1 + max_retries`；不继承聊天 generation 的 120 秒追加窗口。下层缓存兼容与格式恢复都消费相同额度。

独立摘要与 chat_prefix 通过[模型维护 collector](../../model_runtime/docs/memory_maintenance.md#完整接收与兼容)收流；gzip 在 HTTPX 解码后判协议终止。只对明确 4xx stream 不支持兼容一次；半截输出不拼接、不靠补 JSON 成功、不写主聊天、不调工具或确认主请求消费。完整协议终止和标准 JSON 只是输入条件，核心仍校验有效摘要、收益、来源、行版本和实报双代，再原子发布。截断、未完成 JSON、空摘要或来源漂移均保留原历史。

adapter 根据真实异常类型/精确本地契约产固定 failure_code，未知为 llm_call_failed；不解析外部错误文案猜失败事实。临时故障复用 typed retry 决策、5/10/20/40 秒扰动和真实 Retry-After 下界，等待可取消；未知、拒绝、取消、预算终止不自动重试，格式恢复有界。共享路线 gate 阻止准入时返回 typed cooldown，不占 executor 长 sleep，零 SDK 准入保持零。

LLMResult 保留兼容 error，但日志/统计只用核心白名单 code、尝试数和耗时；不输出模型正文、wire、凭据或原异常。actual attempts 在真实 runtime 取 budget SDK 准入；替代 runtime 未接边界时是 adapter 调用数，不称网络到达证明。维护独立成本计量不混聊天 usage/压力回调。

日志区分实报／覆盖等待、无收益、失败与实际提交；达到二级线仍返回 `history_prefix_not_in_request` 等结构性 `not_due` 阻断（含 `history_fallback_reason`）时提升为 `WARNING`，常规等待保持 `DEBUG`。不能用一次模型成功或取得完整 JSON 来代替核心提交回执。

<a id="scheduling"></a>
## Future、冷却与到期维护

`compact_due_background` 每 namespace 一条在途 Future，已有 Future 时只合并最新 pending。完成、无需维护或捕获过期时，续接已有的合并项，由内核重新读取当前实报和来源；过期结果只在已有合并项或新触发时继续处理。提供商等失败仍走原冷却。普通聊天由后台执行摘要。`compact_due_sync` 是显式预算路径，已有 Future 时周期检查取消和关闭；无 Future 时先查同 namespace、同路线的冷却期限，未到期返回 `deferred` 与等待秒数。

`_finish_compaction` 只为 `blocked_by_open_turn` 或 typed transient/service_cooldown 保留有限待办；未知/auth/参数/格式故障不无限循环。Agent 装配将原 `engine.host_due_port` 绑定 manager：callback 到期只提交原 MemCoreRuntime executor，不在 Host loop 请求模型或等 Future。未绑定 Host 的独立/legacy manager 不私建 timer，进程内 pending 不承诺重启恢复。

callback 与实际 worker 分别重判 pending 对象、MemorySystem、epoch、路线 scope/模型选择、时限与删除/关闭；core 再判阈值/open turn/source CAS。worker 排队后配置变化、删除或关闭都不能沿旧 system 发送。成功/不再到期、关闭或遗忘撤销 handle，完成回调不复活 namespace。

`_compaction_retry_after` 的 `_CompactionCooldown(due, route_stamp)` 保存服务端 received_at+Retry-After/共享路线到期下界与本地间隔的最大值。同步、后台和 due worker 读同一状态；同一选择保持期限，新选择丢旧冷却，迟到旧失败不能给新路线加冷却。维护 episode 最多 30 分钟，超窗只停自动唤醒、不裁短服务端期限；即使未注册 handle，新触发也守该下界。

<a id="observations"></a>
## 只读维护观察

`compaction_recovery_snapshot` 沿 memory_scope/原 profile-session-character 返回当前 manager namespace 的安全状态，不构造系统、不读历史、不发请求。revision/operation_id 属于原维护 episode/同步运行，到期重试保留 operation 与累计准入，新 epoch/route/operation 不接受迟到结果。

adapter 只报告 requesting/retrying/完整 JSON 等阶段，collector 报首正文；只有原 core/Future 报告提交才显示提交。半截、缺段或 CAS 失败为 committed=False/history_preserved=True，完整 JSON 不冒充成功。actual_attempts 是 SDK 准入数，next_attempt_at 是原 budget/due 注册的 Unix 秒；未知 due 不造自动恢复承诺。

工作台重开读取该权威快照，不从事件/本地倒计时重建，也不从展示状态反向调度。它不是第二任务表、持久恢复库或会话成本账；响应不含端点、凭据、provider 文本/usage 或摘要正文。

## 验证入口

- `test_memcore_request_pressure`、`test_memcore_chat_prefix`、`test_model_provider_input_pressure`：正常聊天请求来源映射、实际用量回执、迟到回执、一级发布后等待新投影及二级 transport。硬窗口入口见 prompts 的预算检查。
- `test_memcore_timeout_budget`、`test_model_retry_budget`、`test_memcore_llm_adapter`、`test_memcore_working_failure_diagnostics`：独立预算、SDK MockTransport 准入、超时透传、固定代码/数值和失败不发布。
- [test_memcore_model_routing](../../../tests/test_memcore_model_routing.py)、[test_runtime_settings](../../../tests/test_runtime_settings.py)：显式选择不被旧轮覆盖、namespace 隔离、排队／重试重选、摘要配置四分支与聊天客户端重载；使用临时数据和替代 runtime，不证明某个真实模型或历史维护已成功。
- `test_memcore_stream_atomicity`：完整摘要原子提交；截断、缺终止、意外工具调用、未完成 JSON 不发布；两种 transport 均以本地 HTTP SSE 验证。
- [test_tool_card_handoff_runtime](../../../tests/test_tool_card_handoff_runtime.py) 用临时 SQLite 与 SDK 替身验证一级小结位置、工具追加、失败不收卡，以及闭合工具批次和最终回复的私有续传。
- `test_memcore_due_maintenance`、`test_memcore_compaction_observations`：原 executor/Host due、长 Retry-After、切换/迟到结果、慢 loopback、只读重开、两账隔离、旧 worker/epoch 失效。
- `test_memcore_shutdown`、`test_memcore_watchdog`、`test_memcore_stream_lifecycle`：Future/callback 排空、取消、删除及失败合并；本机受控服务不代表生产远端故障已恢复。
