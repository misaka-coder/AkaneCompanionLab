# services/llm_client.py 文件关系

- [文件] [llm_client.py](../../llm_client.py)。
- [核对] 2026-10-29；本卡覆盖 B 维护流改动，其他路由入口见模型调用层地图。
- [覆盖] SDK 工厂 hook、Anthropic 流 metadata 与关闭。

## 职责与入口

- [职责] 创建 Chat/Responses/Anthropic/Gemini 客户端；Anthropic Messages 编码并归一成原宿主接口。
- [入口] `build_llm_client`、`AnthropicCompatClient`、`_AnthropicStream`。

## 文件内关系

### R01

- [调用] `_AnthropicCompletions.create` 调用 requests.post；用途：保留实际消息协议、缓存及推理配置并发送本次 timeout。stream 返回可 close 的 `_AnthropicStream`。
- [依据] [源码](../../llm_client.py)：`_AnthropicCompletions.create`、`_AnthropicStream.close`。

## 跨文件关系

- [引用] SDK 同款 HTTP 客户端 hook 装配与 metadata 的方向由本文件到共享 observer，见 [internal_stream_observation R02/R03](internal_stream_observation.md#r02)。
- [引用] 请求执行/协议选择由 [model_runtime 地图](../../../companion_v01/model_runtime/README.md) 管理，源归属不迁入业务 MemCore。

## 修改联动

- [引用] 内部维护末端/工具拒绝由 [memory_stream](../../../companion_v01/model_runtime/docs/memory_maintenance.md#完整接收与兼容) 维护；普通聊天不启用小 chunk 和内部 error 拒绝。

## 约束与验证

- [验证] `tests.test_llm_client` 保留原请求、工具、cache/reasoning 与普通聊天行为；`tests.test_memcore_internal_stream` 用真实 SDK/Anthropic 本地 HTTP SSE 验证内部增量、tool start、缺start的input_json_delta、空 message_stop 拒绝和关闭，并验证普通聊天raw参数事件/正文未被维护门禁误拒。
