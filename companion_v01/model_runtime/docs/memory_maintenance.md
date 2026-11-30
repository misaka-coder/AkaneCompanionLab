# 冻结请求与内部摘要

[MemCore接线](../../memcore_integration/README.md) 决定何时维护、选哪些来源以及原子替换；模型层提供同路线请求捕获、压力估算和严格完整JSON接收。主调用及恢复边界见[模块地图](../README.md)。

## 冻结前缀与压力

[memory_prefix](../calls/memory_prefix.py) 的 `CapturedCompletionRequest.capture` 深拷贝payload，另建仅保留原client/model的bundle；不另建client或冷却状态。私有payload/client隐藏repr，公开messages去continuation，原registration仍受scope退休约束。

[execution observer](../providers/execution.py) 将最终wire交捕获；[Agent请求owner](../../agent/generation/request.py)和[提示预算](../../prompts/context/budget.py)复用该捕获。估算沿实际Chat/Responses/Anthropic/Gemini转换，计入私有续传、一次工具定义和图片预算；Chat在展开后使用相同ID别名，Responses复用真实encoder。压力由本次capture的usage callback接收输入token，不用全局metrics、缓存或输出重复叠加。

`replacement_input_estimator(runtime)` 绑定冻结route/wire，在消息列表副本上逆序应用替换区间，保留外部续传和工具，再调协议估算；不发请求、不重选模型、不修改捕获。是否升级整体摘要由MemCore决定。

`call_memcore_prefix_json` 按核心给的prefix_end截取原消息并追加维护指令，保留原模型/思考/工具定义/缓存身份/输出配置，禁用此次工具选择。独立 [call_memcore_json](../calls/api.py) 与prefix都只守实际模型物理窗口，不被触发维护的聊天软auto_compact阈值挡住。

## 完整接收与兼容

两入口共同使用 [collect_memcore_json](../calls/memory_stream.py)，沿现有_create_completion、取消和[维护预算](recovery_and_cancellation.md#逻辑请求预算)派发，无独立线程池/聊天增量解析/工具派发/格式补写。每次尝试只有自己的正文缓冲；整份协议完成且完成原因非截断后，严格解出单个非空JSON对象，拒绝fallback、尾随数据、半截、NaN/Infinity和工具调用。

[InternalStreamObservation](../../../services/internal_stream_observation.py) 在维护scope中覆盖create/消费/close，记录真实协议、正文、思考、心跳。真实HTTP Chat须[DONE]，Responses须显式completed（缺response/status不算），Anthropic须message_stop，Gemini须STOP；适配器合成终止块不替代原生证据。HTTPX原始bytes记录活动，SSE控制行在Content-Encoding解码后观察，gzip末端也须完整。native requests仅此scope用chunk_size=1，普通聊天使用默认缓冲。

单次read配置管首次协议响应及协议读取空闲，连续真实思考/心跳不冒正文也不新增首正文期限；共享600秒总预算包含首次/重发/等待且由接收轮询检查，心跳不延长总限。真实异常直接交adapter，预算last_failure属于当前发送；外部MemCore LLMResult保持固定failure_code等公开字段。

只有真实400/404/405/415/422明确stream不支持且未出正文，允许一次同路线非流兼容并消费原共享额度。timeout/5xx/模糊4xx/partial JSON不授权切换或拼接；非流同样校验完成原因及标准JSON，Responses仍须completed。finally协作关闭，主失败优先；异常metadata的closed只描述抓取瞬间，不保证远端推理已停。

## 独立计量与阶段

维护计数写`memcore_internal_requests`、`memcore_prefix_calls`、`memcore_reported_*`、`memcore_cache_read_tokens`及协议阶段指标，和聊天usage/缓存图表/压力callback隔离。维护不进入工作台聊天observer、Responses聊天prompt audit或主请求消费确认；成本仅来自实际报告，缺失不补造。

[diagnostics/maintenance](../diagnostics/maintenance.py) 的ContextVar仅接受原namespace owner的callback。[adapter](../../memcore_integration/adapters.py)交回预算、退避期限和验证阶段，collector首次正文报receiving_summary；回调不存储另一台账、不接收摘要文本、不调度任务。接收完成不代表事务已提交。

来源集合、多段S1..Sn与source row_version/hash CAS仍由MemCore整体校验并一次事务提交；模型层只交完整对象，不选来源或发布第二份投影。失败不拼接尝试，取消/删除namespace/manager关闭和同namespace合并由原owner接线。

## 验证入口

- 请求/估算：[test_memcore_chat_prefix](../../../tests/test_memcore_chat_prefix.py)、[test_memcore_request_pressure](../../../tests/test_memcore_request_pressure.py)、[test_tool_call_id_limits](../../../tests/test_tool_call_id_limits.py)、[test_route_cooldown](../../../tests/test_route_cooldown.py)。
- 完整接收：[test_memcore_internal_stream](../../../tests/test_memcore_internal_stream.py)覆盖真实loopback四协议、低频SSE、首协议/空闲/总预算、晚正文、严格JSON/工具拒绝、一次兼容、取消及成本隔离。
- 原子性/生命周期：[test_memcore_stream_atomicity](../../../tests/test_memcore_stream_atomicity.py)覆盖临时SQLite单/多段、cards_summary/summary_only、gzip和失败原投影不变；[test_memcore_stream_lifecycle](../../../tests/test_memcore_stream_lifecycle.py)、[test_memcore_compaction_observations](../../../tests/test_memcore_compaction_observations.py)、[test_memcore_due_maintenance](../../../tests/test_memcore_due_maintenance.py)覆盖原owner关闭/合并/阶段；[test_model_retry_budget](../../../tests/test_model_retry_budget.py)验证独立预算与实际准入。
