# 模型请求与结果契约

模型选择及状态归属见[模块地图](../README.md)；这里说明最终 wire、原生工具和结果事实的边界。

## 消息归属与冻结

[requests/messages.py](../requests/messages.py) 接收 prompts 已准备的 system/history/当前 user/ephemeral/post-user 工具轮/tail，按此顺序组装。宿主 `_placement=post_user`、`_post_user_index` 可把请求期块插在工具边界，索引必须为合法整数；位置字段只参与组装，不进入 wire。落在同一插入槽位且紧邻的纯文本 `user` 请求期块会以 `\n\n` 合并为单条请求期 `user` 消息，不并入持久当前 user/post-user 轮次，也不跨越工具轮次边界或合并含非纯文本/私有续传载荷的块。压缩后重放的本轮要求仍是请求期块，不升格为持久事实。

`_CompletionPayload` 用非 JSON 属性保留经工具历史隔离映射后的持久消息索引及 provider session ID。[execution](../providers/execution.py) observer 据此取当前用户与工具轮。普通字典回退复用同一位置规则；历史/工具隔离有删改、候选不匹配时返回空持久集合，不从连续后缀猜来源。

新请求对 history/ephemeral/post-user 调用 [continuation.for_route](../../../services/provider_continuation.py)：先验原批次，再按冻结 bundle 投影。相同路线保留状态，合法换模型/视觉升级只去掉不能跨路线复用的签名、加密块和私有 reasoning，语义工具调用/结果及图片保持顺序，原消息不原地修改。最终 `carry` 再核路线，篡改批次仍拒绝。

原生工具批次及最终回复的私有续传由进程内缓存承接，按会话、实际路线、原消息来源与工具配对回放。Chat 保留供应商实际返回的思考字段，Responses 保留加密 reasoning items，Anthropic 保留带签名的 thinking，Gemini 保留 thought/signature parts。闭合前只在当前工具循环续传；一级发布实际覆盖的闭合工具槽不再携带旧载荷，二级移出历史的消息也不参与回放。私有载荷只在同路线使用，经过工具配对和请求容量检查，保留期受进程及缓存上限约束。公开观察、长期历史和独立摘要仅见公开投影；同路线 `chat_prefix` transport 可沿原始请求复用。

一级承接小结是单独的参考消息。组装器依 MemCore 给出的来源边界在固定的历史或开放工具位置插入一次，保持其后新增消息可追加。插入后重新映射持久消息索引，小结没有用户或工具来源，不合并进其他请求期块。找不到安全边界时省略。

## 协议与工具编码

[policy](../requests/policy.py) 依实际 bundle 决定思考/JSON/流用量和缓存参数，[tools](../providers/tools.py) 负责原生 profile、名称映射和参数增量。[services/llm_client](../../../services/llm_client.py) 与 [Gemini client](../../../services/gemini_native_client.py) 执行具体协议；配置探测复用 targets/policy。

- [Responses](../providers/responses.py) 把 system 转 instructions、消息转 input，保留工具 schema 的 properties/required。未声明 strict 的工具显式 `strict=false`，已有 true/false 沿用。无状态且配置了思考时请求 `reasoning.encrypted_content`，回放保留返回的原生 item 顺序。终态正文只补交尚未流出的部分，公开 reasoning summary 与私有续传分开处理。
- Gemini 的思考控制按真实 adapter 映射：2.5 budget、3/4 level，4 的 minimal 使用最低支持档 low。显式 v1/v1beta 与 OpenCode Go 路径按客户端归一，误粘贴的尾部 models/model 去除后生成请求。
- 原生工具是否可用取 provider profile；定义、可见性、权限与执行仍归 [tools](../../tools/README.md)。Responses 只适配正文/函数工具；生图由[图片插件](../../../plugins/akane_image_generation/README.md) 调 Images API，CLIProxyAPI 使用 `multimedia.disable-image-generation=chat` 关闭聊天额外注入而保留插件端点。
- 已选工具经过名称/类型校验与去重后完整进入各协议载荷，不按旧64项上限静默丢弃尾部，也不重复截断描述；供应商拒绝数量时保留真实错误。目录条数、单个名称最长64字符和工具批次执行宽度是不同约束；载荷保留不证明模型选对工具或渠道已交付。对应 [test_provider_tool_catalog](../../../tests/test_provider_tool_catalog.py)。
- [tool_call_ids](../requests/tool_call_ids.py) 在 Chat 私有载体及 Responses saved output 展开后，对超 64 字符的关联 ID 做稳定 SHA-256 别名，先预留合法 ID、碰撞时加确定性盐。调用与结果同步映射；短 ID、opaque item ID、参数、签名和持久回执保持原值，不补造缺失配对。审计公开副本及压缩估算复用同一规则。

协议适配与远端兼容性分开诊断：最小对话、模型列表或单工具成功不等于不同工具名称的多轮历史、流式续轮或完整 Agent 已验。Gemini adapter 按调用 ID 关联真实函数名称与结果，不能为绕过渠道错误把不同工具统一改名或将正常工具历史改成普通文本。隔离 wire/解析测试不替代具体端点实测；模型 ID 是配置选择，不证明渠道实际底层模型身份。参数拒绝与 TLS/连接中断分别记录，同时换服务和模型的对照不能唯一定位旧上游根因。配置保存/重载与候选探测见[配置地图](../../configuration/README.md)，真实请求、工具执行与渠道交付仍分别判断。

## 图片输入

[images](../requests/images.py) 在图片旁绑定材料句柄、原发送者与屏幕时间/排列标签。当前 user 仅接收最多五项真实 data:image 输入；材料获取/授权由上游负责。GIF 以标注的 PNG 首帧进入模型，最多 8MiB 编码资产/输出、16Mi 像素；损坏或越限变为明确不可用文本，不抓 URL、不修改原图、不暗示看到了动画。

messages 估算正文/schema时排除 base64 图片字节，以每图 8192 token 保守预算替代。JSON Schema 的 type 数组按普通 schema 遍历，不作为图片类型；普通提示守配置软限与模型窗口，内部维护的物理窗口规则见[维护专题](memory_maintenance.md)。

## 请求观察与缓存

聊天流的 `model_end.data.stream_timing` 和 `akane.local_timing` 的 `llm_stream_receive` 只记计数与单调时钟毫秒，不记正文、思考或参数。没有工作台观察时仍写日志。字段不能简单相加：

- `sdk_next_calls/sdk_next_ms/sdk_next_max_ms`：真实 SDK（或协议适配器）迭代器已返回/抛错的 `next()` 次数、累计和最长耗时，包含最后的 EOF/异常；未观测时为 null。含 SDK 解码、线程调度，不是服务器推理或纯网络耗时。
- `owner_next_ms`：消费线程取下一块（含 EOF/异常）的累计时间。可取消传输有独立 reader 和单槽队列，读取可能与 owner 并行，队列轮询也会检查取消/预算。`chunks` 只数实际交给 owner 的块。
- `local_chunk_ms`：取到块后，owner 累计用于解析、归集工具/思考、同步发布及生成展示事件的时间；`consumer_pause_ms` 单列事件 yield 到消费者恢复/关闭的间隔。两者不含开流前准备或流后结果组装。
- `delta_publish_ms`：同步调用 Jobs sink 发布 `model_delta` 的累计耗时，通常包含在 `local_chunk_ms` 中，结束时另有尾批冲刷。不含持久化 `model_end` 自己的时间。

`model_end.status=failed` 时，可选 `failure_kind` 仅描述实际 SDK 异常：读取超时 `read_timeout`，或读响应体时遇到断流/不完整读取 `stream_interrupted`。普通超时、连接/池超时、取消、正常终止或不可判定时不补此字段；不改变重试、冷却或部分工具参数处理。离线真实 SDK、模拟慢读/同步写入和工作台持久化回读验证见 [test_chat_stream_diagnostics](../../../tests/test_chat_stream_diagnostics.py)。

[execution._observe_completion_request](../providers/execution.py) 在发送前交最终系统、工具、持久分组与可选 `CapturedCompletionRequest`；返回的 usage callback 只属于本次捕获。observer 明确拒绝抛 `ModelCallRejected`，观察本身不证明模型已消费。公开 audit 先调用 `continuation.public_message`，真实发送才展开私有参数；压缩捕获隐藏 client/payload repr。

缓存提示由 policy 归一命名空间和 retention；OpenAI Chat 受启用/官方地址或 force 控制，Responses 按开关发送。当前 PinAI Responses 将 24h 映射 in-memory，并省略其不支持的 JSON wire hint；这是已实现的提供商兼容，不承诺缓存命中。命中只由本次 usage 证明。OpenCode Go 请求头经 `opencode_go_session_headers` 从私有会话范围稳定派生，不暴露原会话标识；底层适配器转发。缓存参数不支持的重发准入见[恢复专题](recovery_and_cancellation.md#兼容与失败事实)。

官方 OpenAI Chat（`api.openai.com`）与已有的 DeepSeek 路线在流式 wire 发送 `stream_options.include_usage`；不对任意兼容网关强发。Responses、Anthropic 和 Gemini 按各自协议收量，不发送该选项。普通聊天流读完且正常终止才报告压力：Anthropic 需实际 `message_stop`，Responses 需 `response.completed` 且状态不矛盾，Gemini/Chat 使用真实正常 finish reason；失败或早关保留已观测的诊断值，但不更新压力。Anthropic 适配层把未缓存输入、缓存读取、缓存创建相加一次；Gemini `promptTokenCount`、Chat/Responses 输入已含相应缓存，不再相加。独立的维护流不向主请求回传压力。

## 正文与原生工具边界

[parsing](../parsing.py) 只提取文档与显示事实。JSON 结果构造附加 `external_text`，完整文档共享一次解码，损坏文档只作结构边界判断。sync/stream 在正文 dict（含 fenced/repair）进入结果前剥离顶层 Native、reasoning/continuation、宿主 selection/receipt 字段，schema 有无均应用；嵌套业务值和通用 JSON 提取语义保持。真实 provider 工具分支另建原生载体，普通文字只作 speech。

[聊天流](../calls/streaming.py) 完整读取供应商末端与失败，动作只由实际原生增量提取；正文 `tool_call` 不授权执行。参数碎片遇失败/fallback以 `partial_tool_arguments=true` 报告不完整，清空不可执行批次，并由 [Agent 恢复](../../agent/generation/retry.py) 禁止从头重放。

JSON 与聊天流入口使用 [providers/tools](../providers/tools.py) 的 plural 提取链，保留同轮全部合法调用及其配对 ID，不按调度宽度截取前几项。singular helper 仅提供单项兼容返回，不能据其首项行为推断实际批次丢失；无效名称／参数的处置仍沿解析与准入边界。实际执行宽度、顺序屏障及超宽排队归[工具调度](../../tools/docs/execution_and_scheduling.md#调度字段与批次顺序)，并非 provider 解析的接收数量上限。

## 调用结果与流式回执

[calls/api](../calls/api.py) 的内部 JSON、纯文本、NDJSON、聊天流以及普通工作文字入口共用编码、取消和失败事实；[contracts](../contracts.py) 提供 raw_text/error/failure、finish reason、metadata 来源等请求局部结果。角色主对话路径通过 `markup_output=True` 使用 [replies/streaming/markup](../../replies/streaming/markup.py) 解析 `<line>` 演出标记，不再强制 `json_mode`；`call_chat_agent_result` 保留工具选择、原生调用和续传，不强制 JSON 或补写格式；最终纯文本恢复则保留原上下文/schema，仅禁用此次工具选择。Agent 依据本次结果选择恢复，跨请求指标不替代结果。

`markup_output=True` 使用 `LineMarkupStream` 发出 `speech_units_v1` 事件（`speech_mode`、`ui`、`speech_chunk`、`speech_segment`、`speech_unit_text`、`voice_segment`、`voice_unit_end`）；`plain_output=True` 使用 MemCore `StreamingSpeechParser(mode=plain)` 随增量发 `speech_chunk`/`speech_segment`。正常结束才冲刷尾句；失败/截断不补未完成缓冲，取消直接传播，末尾不重发整段。parser final/metadata 不是 Agent 终局；原文在结果中保留。NDJSON 的 `stopped_early` 表示调用方独立事件停止。模型输出、解析句段、工具请求和最终用户交付各有原 owner，彼此不冒充成功回执。

## 验证入口

- 协议/原生调用：[test_llm_client](../../../tests/test_llm_client.py)、[test_gemini_native_client](../../../tests/test_gemini_native_client.py)、[test_provider_tool_catalog](../../../tests/test_provider_tool_catalog.py)、[test_provider_continuation](../../../tests/test_provider_continuation.py)、[test_tool_history_isolation](../../../tests/test_tool_history_isolation.py)、[test_tool_call_id_limits](../../../tests/test_tool_call_id_limits.py)。
- 位置/冻结/原图：[test_goal_prompt_snapshot](../../../tests/test_goal_prompt_snapshot.py)、[test_tool_turn_prompt_snapshot](../../../tests/test_tool_turn_prompt_snapshot.py)、[test_model_image_inputs](../../../tests/test_model_image_inputs.py)、[test_native_web_search_tooling](../../../tests/test_native_web_search_tooling.py)。
- 输出与权限：[test_native_tool_body_boundary](../../../tests/test_native_tool_body_boundary.py)、[test_agent_model_adapter](../../../tests/test_agent_model_adapter.py)、[test_plain_agent_stream](../../../tests/test_plain_agent_stream.py)、[test_llm_runtime_stream](../../../tests/test_llm_runtime_stream.py)、[test_llm_stream_recovery](../../../tests/test_llm_stream_recovery.py)、[test_plain_text_recovery_schema](../../../tests/test_plain_text_recovery_schema.py)、[test_provider_raw_result](../../../tests/test_provider_raw_result.py)、[test_speech_units](../../../tests/test_speech_units.py)。
