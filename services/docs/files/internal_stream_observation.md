# services/internal_stream_observation.py 文件关系

- [文件] [internal_stream_observation.py](../../internal_stream_observation.py)。
- [核对] 2026-11-06。覆盖共享 SDK/原生传输的 opt-in 维护 metadata。
- [覆盖] context、相对阶段/计数、HTTPX 字节活动、解码后 SSE 控制行与真实 close。

## 职责与入口

- [职责] 维护调用的协议响应/正文/思考/心跳分开计时；不保存请求或响应正文、不拥有执行器、不决定重试。
- [细节] 新 SDK send 准入时重置本次相对阶段与 terminal/closed 证据，逻辑计数可保留；不能把低层 cache 兼容之前的 headers 冒充后一次响应。native close 保留创建时 observation 引用，既有异步关闭线程没有 context 时也能记录真实关闭。
- [入口] `InternalStreamObservation`、`internal_stream_scope`、`internal_stream_event`、`observe_httpx_response`。

## 文件内关系

- [无] 本卡范围没有另列关系。

## 跨文件关系

### R01

- [装配] `calls/memory_stream.py:collect_memcore_json` 将 observation 绑定到本文件 context；生效时机：一次内部维护 create、消费及关闭，既有 copy_context worker 继承同一对象。
- [依据] [collector](../../../companion_v01/model_runtime/calls/memory_stream.py)：`collect_memcore_json`；[调用方关系](../../../companion_v01/model_runtime/docs/memory_maintenance.md#完整接收与兼容)。

### R02

- [装配] `llm_client.py:build_llm_client` 将 `observe_httpx_response` 绑定到 OpenAI SDK 同款 `DefaultHttpxClient` 的 response hook；生效时机：建立 Chat/Responses 客户端。
- [细节] 原显式 timeout、SDK retry、默认连接池/env/proxy/TLS 和 OpenAI 的 close ownership 保留。维护时原 stream 记录 headers、传输活动和真实 close，`Response.iter_bytes` 的观察包装在 HTTPX 解码 Content-Encoding 后识别 SSE 控制行。gzip 等压缩格式复用 HTTPX 解码，控制行最多保留 80 字节。无 context 时沿原 response 读取方式执行。
- [依据] [llm_client.py](../../llm_client.py)：`build_llm_client`；[本文件](../../internal_stream_observation.py)：`observe_httpx_response`、`_ObservedHTTPBytes`。

### R03

- [调用] `llm_client.py:_AnthropicStream`、`gemini_native_client.py:_GeminiStream` 和 `providers/responses.py:_ResponsesStreamAdapter` 调用 `internal_stream_event`；用途：暴露被正文适配隐藏的协议活动、思考、心跳、明确终止与意外工具开始。
- [细节] 普通聊天 observer 为 None，event 是 no-op；仅内部维护启用 native `iter_lines(chunk_size=1)`，避免低频小事件被 requests 默认 512 字节缓冲至很晚。Anthropic 工具开始或 input_json_delta 参数fragment立即拒绝，即使没有tool_use start也不能漏过，无需等待参数 JSON 闭合；内部 error 事件拒绝，普通聊天既有raw参数事件及处理保持。
- [依据] [Anthropic](../../llm_client.py)：`_AnthropicStream.__iter__`、`_capture_content`；[Gemini](../../gemini_native_client.py)：`_GeminiStream.__iter__`、`_iter_sse_payloads`；[Responses](../../../companion_v01/model_runtime/providers/responses.py)：`_ResponsesStreamAdapter.__iter__`。

### R04

- [依赖] `requests/attempt.py:ProviderAttempt` 依赖本文件的当前 observation；用途：有真实首协议活动时将读超时记为 protocol_idle、否则 first_response；已有 connect 证据不被覆盖。
- [依据] [attempt.py](../../../companion_v01/model_runtime/requests/attempt.py)：`ProviderAttempt.__init__`、`start`、`failure`；[反向关系](../../../companion_v01/model_runtime/docs/recovery_and_cancellation.md#取消与阶段观察)。

## 修改联动

- [引用] collector 终止条件与取消/预算消费的联动见 [memory_stream](../../../companion_v01/model_runtime/docs/memory_maintenance.md#完整接收与兼容)。

## 约束与验证

- [约束] read idle 是协议读取空闲，不是“必须在180秒内首次出正文”。持续思考/心跳不设置 first_body，600 秒总预算仍不可延长。raw bytes、event、body 指标是不同观测层，不相加冒充 token 数。
- [验证] [真实 loopback 测试](../../../tests/test_memcore_internal_stream.py)：四真实客户端、低频增量、晚正文、心跳总限、协议空闲、native 协议属性、严格末端、明确兼容和实际 close；SDK lazy schema 预热在微缩预算外，测试不把 CPU 冷启动当 socket 超时。
- [验证] [临时 SQLite 测试](../../../tests/test_memcore_stream_atomicity.py)覆盖 gzip 独立摘要与前缀摘要完整接收后提交，以及缺少结束标记、中途断流时原投影保留。
