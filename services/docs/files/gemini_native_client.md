# services/gemini_native_client.py 文件关系

- [文件] [gemini_native_client.py](../../gemini_native_client.py)。
- [核对] 2026-10-29；本卡覆盖 B 维护流 metadata、读取和关闭。
- [覆盖] `_GeminiCompletions.create`、`_GeminiStream`、`_iter_sse_payloads`。

## 职责与入口

- [职责] Gemini 原生 generateContent/streamGenerateContent 编码、HTTP 传输与宿主结果适配；保留思考签名与 functionCall 私有载体。
- [入口] `GeminiNativeCompatClient`。

## 文件内关系

### R01

- [调用] `_GeminiCompletions.create` 调用 `_request_with_retries`；用途：沿配置模型/版本发送原生请求，stream 返回同一可 close 流。
- [依据] [源码](../../gemini_native_client.py)：`_GeminiCompletions.create`、`_GeminiStream.close`。

## 跨文件关系

- [引用] 本文件向共享 observer 交接被隐藏的 protocol/thought/heartbeat/terminal/tool 活动，见 [internal_stream_observation R03](internal_stream_observation.md#r03)。
- [引用] 内部维护调用方与协议完成门禁见 [memory_stream](../../../companion_v01/model_runtime/docs/memory_maintenance.md#完整接收与兼容)。

## 修改联动

- [联动] 修改 `_iter_sse_payloads` 时核对普通聊天与维护上下文；原因：仅维护启用 chunk_size=1 与严格事件 JSON，普通聊天沿旧默认读取路径。
- [依据] [源码](../../gemini_native_client.py)：`_iter_sse_payloads`。

## 约束与验证

- [验证] `tests.test_gemini_native_client`、`tests.test_provider_continuation` 保留原模型/签名/工具协议；`tests.test_memcore_internal_stream` 经真实本地原生 HTTP SSE 验证晚正文、STOP、读取空闲、预算、工具开始与关闭。
