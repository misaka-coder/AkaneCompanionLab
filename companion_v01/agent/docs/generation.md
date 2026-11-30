# 单次生成：请求、重试与流式终局

返回 [Agent 地图](../README.md)。generation 管一次逻辑模型请求及其有界恢复；不执行工具、不发送渠道消息、不另建 Jobs 队列，也不拥有整个 Agent 回合。角色与工作 Agent 共用本链，普通文字与角色结构输出只在适配/终局判定处分流。

<a id="entry"></a>
## 入口与状态归属

[ModelGenerationMixin](../generation/runtime.py) 组合 request、cache、decision、policy、sync、stream、events、fallback、recovery、failures 与 retry。主循环 [loop/model_round](../loop/model_round.py) 建立一个 `ContextRequest` 传给 `_generate_round`；入口先等待 coordinator 恢复并检查取消，再在共享预算内调用 `_generate_model_response` 或实际消费 `_stream_model_response`。只构造生成器不代表请求已开始，预算必须覆盖消费期间；取消以瞬时失败交回主循环，由原控制边界结算，不制造业务完成。

[contracts](../generation/contracts.py) 区分准备完的 `GenerationRequest`、每次 JSON/stream attempt 事实和本请求可变 `GenerationStreamState`。已展示文本、原生 unit、传输失败、格式反馈和接受终态各自记账；它们不是工具执行、用户收到消息或 TTS 播放回执。`GenerationStreamAttempt.speech_text` 只拼接 events 实际转出的 chunks，用于失败 partial 保留。

<a id="request"></a>
## 共同请求与来源证据

[request](../generation/request.py) 在原准备时点对 `ContextRequest` 做 `dataclasses.replace`：开启原生工具，从 `request_projection_state` 取真实 current source、临时输入、actor relation 与授权身份，交给宿主绑定的 prompts `prepare_context`。浅替换保留共享 state、图像、历史容器引用；输入请求与准备完成的请求是两个阶段，不重组长参数表或重建控制/预算身份。投影失败先返回明确失败，不创建 request observer。

准备完成后，`GenerationRequest` 保持同一 profile/session、输出上下文、模型 override、执行目标和 observer。`agent_config` 只接受 state 内真实 `AgentSessionConfig`，同步、流式与兼容请求使用其冻结的 `model_client`。工作记忆身份不替代父 actor 授权；generation 不从名字或正文构造权限。提供商 `provider_session_scope` 来自 profile/session 的私有稳定组合，仅用于路线，不写入提示正文。

共同 kwargs 同时传历史、临时反馈、post-user 原生工具链、图像、系统额外块、温度、工具定义和 observer。工具预算耗尽时保留本轮 byte-stable schema，只把 `native_tool_choice` 改为 `none`，不因重试撤去 schema 或切换能力面。新工具发布及可见性仍归 tools/prompts。

格式反馈有 observer 时追加 request-scoped `ephemeral_turns` 尾段，不改已冻结的当前 user 记录、追加历史或稳定前缀；无 observer 的兼容路径才将反馈附在 user prompt。临时传输失败重发同一 kwargs，不注入格式反馈，也不把等待中收到的新输入塞入正在恢复的请求。

归一化保留真实工具执行回执与非致命 MemCore 恢复事实。`GenerationEvidenceMixin` 仅在真实 Native 单/批工具载体存在时附原生 reasoning/continuation；这些私有提供商证据不能由普通正文补造。实际 wire 观察与来源结算见 [MemCore 请求投影](../../memcore_integration/docs/projection.md#requests)。

<a id="cache"></a>
## 缓存路线不是能力状态

[cache](../generation/cache.py) 按布局版本、当前助手状态标记之前的稳定 system 前缀、会话 scope hash、persona active、prompt/domain profile 与稳定 system context hash 生成 `chat:final:<digest>`。可变角色素材、工具 readiness/schema 披露、普通/主动 prompt_scope 不另拆 cache family；同会话共用 MemCore 时间线，实际前缀匹配仍由提供商决定。

[constants](../generation/constants.py) 管布局版本、温度、恢复反馈与格式模式；布局版本读取保留 engine 公开覆盖入口。usage scope 登记可选能力不证明命中缓存。改稳定布局需联查 [prompts](../../prompts/README.md) 与冻结工具轮测试，不能把每轮临时状态加入键来绕开不一致。

缓存用量由 [model_runtime metrics](../../model_runtime/diagnostics/metrics.py) 读取真实响应并交审计／会话统计：未报告或 null 与明确零命中分开，Anthropic 总输入含未缓存、读取及创建部分。相同路由键、稳定 system hash 或本地前缀长度都不能代替供应商 usage，也不足以单独确定低命中根因；普通与插件事件共用布局不等于每次 wire 全前缀相同。对应 [test_cache_usage_reporting](../../../tests/test_cache_usage_reporting.py)、`test_prompt_builder` 的普通／插件事件布局测试及 `test_memcore_integration` 的缓存键测试；历史百分比与专项 scope 分析见[阶段备忘录](../../../docs/archive/model_provider_cache_202609/llm_prompt_cache_optimization_notes.md)，不作为当前性能门槛。

<a id="budget-maintenance"></a>
## 预算维护的捕获次序

`maintain_context_budget` 由 prompts 输入预算层调用：先在 `chat_prefix` 且捕获端口可用时惰性求值最终布局，沿 `capture_memcore_generation_request` 捕获真实请求；随后调用原 manager `compact_due_sync`，再 `projection.read/adopt(update_authority=True)` 接纳刷新投影。缓存身份、温度、工具定义、模型目标和整份 input token limit 保持冻结；没有 compact 端口返回不可维护，布局/裁剪/失败仍归 prompts。

维护 capture 不确认 Jobs 已被主模型消费。压缩的独立预算、CAS 与不可快照降级见 [MemCore 维护](../../memcore_integration/docs/maintenance.md)，这里不另开压缩算法或用概要猜 wire。

<a id="decision"></a>
## 终局判定与格式反馈

[decision](../generation/decision.py) 与 [policy](../generation/policy.py) 为同步/流式/兼容共用分类。动作只能来自 model runtime 的 Native 载体；正文中的 DSML/XML、`tool_call`/`tool_calls` 字样及技术示例不创建动作、不触发截流或关键词重答。Native 工具决策回到普通工具循环，不作为损坏最终答复；工具准入由显式策略与真实 handler 检查，不由恢复次数改变。

结构事实取本次 parse layer 的 `external_text`（合法 `<line>` 演出标记含末尾 `<meta>{...}</meta>` 不算 JSON 外正文）。无工具的复制历史读物（包括支持的旧版历史标题）、缺失/非字符串/不可用 speech 各有明确反馈。完整普通文本可按原文包装；parse fallback 只有原 wire 能证明完整 speech 才接受，宿主 fallback 不算模型回答。未闭合/损坏输出不足以证明 deliberate silence，显式 `<silent/>` 仍可正常终局。

格式尝试次数由 `CHAT_MODEL_DECISION_MAX_ATTEMPTS`（默认 3，至少 1）控制，仍受下层实际请求预算约束。不可用 attempt 日志保存安全原因、有限键名、字符数、hash 和 finish reason，不直接打印原始回复全文。

<a id="sync"></a>
## 同步路径

[sync](../generation/sync.py) 先检查冻结多模态目标与准备失败，再登记缓存并循环格式尝试。每个格式尝试内，临时失败按纯策略做同模式、同 payload 退避；只有完整传输但不可交付内容才推进格式反馈次数。真实 failure、原始文本、归一化、回执/投影恢复事实按顺序进入共同终局判断。

合法 Native 决策继续工具轮；可交付正文直接返回。角色结构尝试耗尽后只在适用分支尝试同上下文纯文本恢复；工作文字走自身完成判断，不进入角色 JSON 修补。服务不可用、内容不完整、取消均保留真实原因，不把宿主句子当有效模型产出。

<a id="text"></a>
## 工作 Agent 普通文字适配

[text](../generation/text.py) 的 `call_text_result` 调用冻结工作模型的 `call_chat_agent_result`，保留普通文字、实际 Native calls、其 reasoning/continuation、finish reason、failure 与 request attempts，转换为共同结果契约；去掉角色 fallback 参数，不执行工具、不另管重试。同步与 nonstream 兼容共同调用它，stream 使用同一模型入口的 `plain_output=True`。

`TEXT_RETRY_NOTE` 只针对空或不完整输出，允许原生工具或完整普通答案。工作输出必须有被接受的完整终态；流中曾出现文字不能把截断响应标为成功，也不改用角色 JSON 协议救场。

<a id="stream"></a>
## 流式尝试、公开 partial 与协议保留

[stream](../generation/stream.py) 准备成功后先发真实 speaker 的 `turn_start`，再推进尝试；[events](../generation/events.py) 立即转发模型事件，在 finally 关闭 iterator，取消向上传播，其他关闭错误仅记录类型。

每次尝试先收集本次真实返回值和已公开事实，再决定终局：

1. 可接受完整终态进入 `terminal_accepted`，清除本次失败状态；已流出的 Native 前言标记已展示，供后续避免再发。
2. 有错误或不可交付格式，且已公开 chunk、闭合句段、真实语音 unit 或工具参数碎片：保留 partial 并结束。缺可靠续传账时不再请求第二答案、尾文或从头复述；参数碎片不能成为新工具调用。
3. 没有上述 partial 才允许同模式传输重试、明确 stream 不支持的兼容或有界格式恢复。传输重试保持同 kwargs；格式重试才重新生成反馈尾段。

`_preserve_failed_stream_partial` 保留 canonical speech（latest_speech、实际 chunk 拼接、已闭合句段的顺序回退），清工具动作、输出 unavailable/瞬时失败与 `presented=true,resumable=false`。它不追加终态 delta，不声称完整回答或已送达。

legacy `speech_segment` 仅记 `delivered_segments`；只有实际 `speech_unit_text/voice_segment` 才形成 `delivered_utterances`。不能给 legacy 句子伪造 `say=null` unit，否则会绕过客户端缺片账重复显示/配音。legacy 未闭尾巴保留在最终 speech，由既有客户端核对只补缺片；首次 TTS 入队不证明原 chunk 已合成/播放。原生 `say` 只沿其 unit 账，text-only 不猜配音。历史前置句去重只匹配开头连续相同句，发生分歧后的重复措辞不是一律删掉。

<a id="compatibility"></a>
## 明确协议兼容

[fallback](../generation/fallback.py) 只承接真实 4xx 且明确 `stream_unsupported` 的一次等价 nonstream 切换，首个切换发送标记 `compatibility`。后续临时失败保持 nonstream、同 payload/cache，与之前尝试共用预算；不再扩大降级。

普通 503、未知 500、401 或错误文字里提及 cache 均不能据此改模式/缓存。明确 cache 参数拒绝由 model_runtime 自己处理，同样计入原预算。兼容返回也经过共同归一化、工具回执和终局分类，不因为 fallback 被调用就算恢复成功。

<a id="format-recovery"></a>
## 格式恢复只补模型内容

[recovery](../generation/recovery.py) 对完整普通文本按原文包装，拒绝损坏 JSON 片段和复制历史记录。结构失败后的纯文本请求复用同上下文、执行目标、缓存和 schema，但禁止工具调用；模型只写正文，宿主补显示默认值并标 `_emotion_model_authored=false`，不能把默认表情当模型语义发布。

首次恢复发送计 `format_repair`；临时失败继续同 payload、同模式可取消退避，仍共用原预算。缺文本接口、不可用或仍无可用文字不伪造成功；取消与预算结束继续上传。已有公开 partial 的主路径在 stream 前面终止，不因存在文本恢复辅助函数就允许续写/重播。

<a id="retry"></a>
## 共享短期预算与可取消等待

[retry](../generation/retry.py) 执行 [model_runtime 纯策略](../../model_runtime/docs/recovery_and_cancellation.md#逻辑请求预算)，不解析提供商文案或新建 executor。`generation_scope/scoped_generation` 复用外层 `RequestBudget`，建立逻辑请求 ID，并从同一输入 state 取 control_id；正常、异常、生成器 close 都恢复 ContextVar。外层显式单 probe 预算不被默认值覆盖。

普通生成预算为 120 秒追加窗口、最多 5 次 SDK create 准入；窗口从首次准入开始，但第一次保留原配置 timeout，不裁短为 120 秒。后续请求受剩余窗口限制；首次 timeout 后最多再准入一次，即使后一次失败换成 503。兼容和格式修复都消费同一账。SDK 准入计数不保证 HTTP 已发送，观察/取消可在实际网络前拒绝；工具耗时与整轮生命期不算本次请求重试额度。

策略保留真实状态码、安全错误码和 Retry-After：临时连接/超时、临时限流与确认过载可重试，额度不足、鉴权、未知服务错误不猜；Retry-After 是下界，超窗口直接安全结束，不截短等待。退避等待通过原 coordinator Condition 或有界 Event 等待，约 0.2 秒重核取消/停止/暂停/预算，无忙等。暂停不停止预算走时，新输入留到下一请求，不消费控制邮箱；醒来预算耗尽保留原真实 failure，不用本地拒绝覆盖它。

每次等待经 Jobs 观察端口配对发布 `retrying` / `retry_wait_ended`，同 logical_request_id、wait_source_id、wait_id、wait_order；source 按 Host 代次区分，序号只在本 source 内比较。finally 只结束当前 wait，不能宣布 owner 已运行/成功；`next_retry_at=null` 表示暂停和调度下实际准入时间未知。维护 adapter 复用此等待，但持独立 600 秒与 `1 + max_retries` 预算，不使用聊天输出/格式修复。

<a id="failures"></a>
## 真实失败与安全展示

[failures](../generation/failures.py) 读取现有 `ModelFailure`：observer 拒绝是上下文记录失败，`provider_continuation_invalid` 是本地续传/路线完整性失败，均停止生成恢复，不改称 provider unreachable；Native 工具不支持有专门原因。冻结图片目标不可用在请求前短路，明确不能识图，不让文本模型猜图。

宿主失败通知带 `_transient_final_failure`、安全原因和 `_emotion_model_authored=false`，无假工具或记忆 metadata；投影细节经过安全码过滤。partial 保存真实文字，但不能据此转成功、提交有效模型消费或污染正常助手记忆。指标是事实观察，不授予重试或发送权限。

<a id="handoff"></a>
## 从局部失败到持久恢复的交接

`_generation_failure_handoff` 输出固定安全 failure/budget snapshot、逻辑请求 ID 与 partial 状态。真实 transient 的安全耗尽用 `_model_recovery.version=1`；共享 route gate 冷却用经白名单核验的 version2 `service_cooldown`，立即停止局部 sleep。零 SDK 本地冷却拒绝不是 HTTP 失败或预算耗尽。DTO 的 action 契约为 `retry|finish`，当前终态发 `finish`，过程重试另发 progress。

`eligible_for_defer` 只说明“无公开 partial、未取消且属于可交接临时耗尽/有效冷却”，不证明已安排 waiting_service。generation 不写持久恢复。真正次序在 [turns/finalization](../turns/finalization.py) 与 [subagents/jobs](../subagents/jobs.py)：先 stage 原 Job 恢复，再结算原 MemCore turn 并核验 abort 回执；实际持有的 guard/coordinator/execution 作用域释放、续租线程退出后，沿原 live token/lease/attempts/head/revision/control 事务核验授权再提交 queued/waiting 或人工态。工作 Agent 的插件作用域只属于具体执行，不另持整轮插件租约。中途失联仍按 unknown，不重跑整任务。

恢复沿原 Job 与已存在输入/工具事实开启 hidden turn，不重投原 task、不重开 closed turn；30 分钟 episode、实际路线/当前授权与单 send probe 归 subagents/Jobs。模型成功才由主循环提交本次 Jobs 请求消费，维护 capture、等待或局部失败不替代这项证明。

<a id="recovery-boundary"></a>
## 修改边界与验证入口

改生成恢复须一起核对 request 的冻结来源、decision/policy 的可交付分类、events/stream 的已发事实及 failures/retry 的安全交接。外部副作用归原工具/渠道 owner：模型重试不重执行工具、不再发送已确认产物，也不取消普通最终回复后仍运行的后台任务。

| 边界 | 实际测试入口与断言范围 |
| --- | --- |
| 真实 SDK/TCP 同 payload 与副作用 | [test_generation_retry_policy](../../../tests/test_generation_retry_policy.py)：503 前后 payload 相同；共同工作 Agent 工具/交付仅一次，后续模型请求保留真实工具 ID/结果；单 probe、首次 timeout 后一次、超窗 Retry-After 不截短 |
| 请求额度与维护独立性 | [test_model_retry_budget](../../../tests/test_model_retry_budget.py)：兼容/格式修复同账、取消/observer 拒绝不发 HTTP；临时 SQLite 的真实 capture/commit 与 SDK cache 兼容计数；维护独立 600 秒 |
| partial 协议与不可续播 | [test_generation_stream_attempt_stages](../../../tests/test_generation_stream_attempt_stages.py)：已展示后仅一次 stream、无 nonstream、无第二答案；retry_policy 的真实 TCP cutoff 经 [实际桌宠控制器回放](../../../tests/generation_partial_controller.mjs) 核对 legacy 尾巴、native say/text-only、不重复排显示/音频 |
| 等待控制与配对观察 | retry_policy 的 RetryWaitControlTests 与 [test_workbench_recovery](../../../tests/test_workbench_recovery.py)：暂停、撤权、追加保留、预算耗尽；等待异常仍配对关闭，不伪造 succeeded |
| Native/格式与历史兼容 | [test_reply_normalization_stages](../../../tests/test_reply_normalization_stages.py)、[test_document_structure_review](../../../tests/test_document_structure_review.py)、[test_final_json_repair](../../../tests/test_final_json_repair.py)、[test_history_record_response_recovery](../../../tests/test_history_record_response_recovery.py)：正文不能变动作，完整 speech 原文证据、历史读物与语音单元 |
| 冻结输入与共同路径 | [test_turn_mainline_contract](../../../tests/test_turn_mainline_contract.py)、[test_tool_turn_prompt_snapshot](../../../tests/test_tool_turn_prompt_snapshot.py)、[test_final_response_contract](../../../tests/test_final_response_contract.py)、[test_agent_session_runtime](../../../tests/test_agent_session_runtime.py) |
| 失败/兼容与持久门 | [test_model_failure_facts](../../../tests/test_model_failure_facts.py)、[test_llm_stream_recovery](../../../tests/test_llm_stream_recovery.py)、[test_stream_final_nonstream_fallback](../../../tests/test_stream_final_nonstream_fallback.py)、[test_agent_cooldown_recovery](../../../tests/test_agent_cooldown_recovery.py) |

受控本机 HTTP/SQLite 和控制器回放不代表生产模型、真实 QQ/桌宠送达或 TTS 合成播放验收。改动按实际边界选测；Python 实现变更需重建后端运行实例才生效。
