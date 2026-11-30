# 模型调用层开发地图

本目录负责一次模型调用的目标、请求编码、协议派发、响应读取和用量/失败事实。Agent 负责工具循环、恢复执行和最终交付；MemCore 负责摘要来源及事务提交；[services](../../services/llm_client.py) 负责真实 SDK/HTTP/SSE 传输。

## 按修改目标找入口

| 要改什么 | 源码入口 | 机制与交接 |
| --- | --- | --- |
| runtime 构造、配置与冻结模型 | [runtime](runtime.py)、[targets](targets.py)、[contracts](contracts.py) | 下文实例与模型目标；[configuration](../configuration/README.md) |
| 消息位置、图片、工具和协议参数 | [messages](requests/messages.py)、[images](requests/images.py)、[policy](requests/policy.py)、[tools](providers/tools.py)、[responses](providers/responses.py) | [请求契约](docs/request_contracts.md)；[prompts](../prompts/README.md)、[tools](../tools/README.md) |
| 单次 JSON/文字/流与结果解析 | [api](calls/api.py)、[json](calls/json.py)、[streaming](calls/streaming.py)、[parsing](parsing.py) | [调用结果与流式回执](docs/request_contracts.md#调用结果与流式回执)；[replies](../replies/README.md) |
| SDK 发送、重试额度、取消和路线冷却 | [execution](providers/execution.py)、[attempt](requests/attempt.py)、[retry](retry.py)、[cancellation](requests/cancellation.py)、[cooldown](cooldown.py) | [恢复与取消](docs/recovery_and_cancellation.md)；[Agent](../agent/README.md) |
| 正常 SDK 的请求接收观察（不含内部维护流） | [execution](providers/execution.py) 的 `observe_provider_response` | [协作房间请求边界](../agent/docs/tool_loop.md#协作房间请求边界)；不以 payload 组装或 iterator 创建当接收证据 |
| 冻结前缀、压力估算和摘要内部流 | [memory_prefix](calls/memory_prefix.py)、[memory_stream](calls/memory_stream.py) | [内部维护](docs/memory_maintenance.md)；[MemCore](../memcore_integration/README.md) |
| 请求审计、模型增量、缓存用量和失败 | [audit](diagnostics/audit.py)、[metrics](diagnostics/metrics.py)、[observations](diagnostics/observations.py)、[failures](failures.py) | 下文诊断；[Jobs 观察](../jobs/observations.py) |

## 实例与调用入口

[LLMRuntime](runtime.py) 由各职责 mixin 组合；实例持有设置视图、aux/chat/summary/vision bundle、bundle/metrics/last_error 各自的 RLock、`instance_id` 和 `log_dir`。客户端工厂是可覆盖的 `_build_llm_client`。审计文件锁归 [audit](diagnostics/audit.py) 的唯一模块实例；路线协调器是 Host 进程共享对象，每个 runtime 拥有独立 RouteScope。

调用链：调用者提供已准备的提示与工具定义 → `calls/api` 选 JSON、工作文字、NDJSON 或聊天流 → messages/policy 编码 → execution 观察和派发 → services 客户端 → tools/responses 适配 → 调用结果交回原 owner。调用者直接导入实际 owner，如 `model_runtime.runtime.LLMRuntime`、`contracts.ModelExecutionTarget` 和 `requests.cancellation.ModelRequestCancelled`。

## 模型目标与重载

[targets](targets.py) 的 `resolve_turn_execution_target` 按真实图片、视觉开关和声明能力返回不可变 `ModelExecutionTarget` 或结构化不可用：纯文本走聊天；显式会话选模同时用于聊天和图片并复用聊天服务。未指定会话选模时，图片优先配置的视觉 bundle，否则要求聊天声明支持图片；独立视觉默认不被改写，恢复会话默认后继续生效。视觉主开关优先，显式选模不等于已验证模型具备图片能力。工具图片可升级目标。`vision_target_status.source` 与实际选择一起计算，QQ 展示读取此事实。

`_request_bundle` 优先使用冻结目标；工具能力查询也接收同一目标。内部调用异常和真实“不支持工具”分别处理。显式摘要模型固定，省略时摘要跟随会话聊天；专用凭据只填一部分会形成不可用路线。

重载在 bundle 锁内构建并整体发布；失败退休新 scope、保留旧设置/owner。成功通过 `replace_scope` 交接模型、端点、协议、凭据都未变的 registration，保留在途请求、冷却及 probe。共享 chat/vision/summary registration 的全部别名均不变才保留；完整 owner 配置及子代理设置不变时，也交接标准 bundle 外冻结的子代理 registration。改变的路线退休，旧捕获/迟到结果不能重新授权；[engine.request_shutdown](../engine.py) 幂等退休自己的 owner，不影响其他 Bot。共享身份与许可细节见[路线冷却](docs/recovery_and_cancellation.md#共享路线冷却)。

## 诊断与成本

聊天流用 [stream_timing](diagnostics/stream_timing.py) 区分 SDK 读块、owner 等待、本地解析/同步发布与消费者挂起；失败保留已观察的耗时。字段、重叠关系和专项验证见[请求观察](docs/request_contracts.md#请求观察与缓存)。

[ProviderCallObservation](diagnostics/observations.py) 仅在 Jobs observer 存在时启用，以请求 ID 发布 start/delta/end。真实公开正文/思考每约 100ms 或 1000 字合并，结束冲刷；同步返回前没有伪造增量。JSON 解码恢复先关闭旧调用，恢复流另用 ID。只展示供应商实际返回的思考文本/summary，签名、加密内容和私有续传保持内部使用。

`request_usage` 从本次响应读取输入/输出/缓存/思考 token，区分未知与明确零；缓存未报告、缺输入或大于输入时保持未知。[metrics](diagnostics/metrics.py) 的汇总与 `last_error` 用于诊断，不替代请求结果、实际费用账单或 MemCore 压力。只有正常结束的主请求（含成功的工具轮）才向本次捕获的 usage callback 通知一次供应商输入总量；取消、截断、失败、未完成及缺量不通知，也不改变诊断。缓存已归入输入总量，输出不叠加；见[协议用量](docs/request_contracts.md#请求观察与缓存)和[独立维护计量](docs/memory_maintenance.md#独立计量与阶段)。

失败日志额外记录最多 8 层异常模块/类名链（显式 cause 优先，遵守 context 抑制并检测环），不读取下层异常正文。六个调用出口传入本次缓存作用域：仅白名单匿名 `chat:final` scope 可原样输出，其他 key 只输出 SHA-256 短指纹；有工作台模型观察时复用其 request_id，否则记 none。日志使用本次错误快照，避免并发请求覆盖共享 last_error 后串错关联；这些字段仅用于诊断，不改变失败分类或冷却规则。验证：[test_runtime_failure_diagnostics](../../tests/test_runtime_failure_diagnostics.py)。

[audit](diagnostics/audit.py) 按开关记录提示分段、schema、动态尾部的指纹/长度与用量，不保存原始提示正文；公开 observer 使用剥除私有续传的消息副本。可读失败经 [redaction](redaction.py) 调用[共享凭据脱敏](../credential_redaction.py)，保留 `[redacted]` 与 1000 字/省略号边界；恢复只读固定失败事实。定位顺序：本地组装看 messages/audit，远端耗时/失败看 execution/metrics 与 services，工具执行和发送看原 Agent/渠道。

## 验证入口

流反压、重载隔离与图片旁路撤回的先后验证见[阶段记录](../../docs/archive/README.md#流接收模型重载与图片交付阶段记录)；早期落盘成功不能替代工作台最终资源读取，历史授权加载不推定当前实例版本。

| 机制 | 现有测试 |
| --- | --- |
| 装配、目标及配置隔离 | [test_model_runtime_modules](../../tests/test_model_runtime_modules.py)、[test_runtime_settings](../../tests/test_runtime_settings.py)、[test_multimodal_routing](../../tests/test_multimodal_routing.py)、[test_model_reload_isolation](../../tests/test_model_reload_isolation.py)、[test_memcore_model_routing](../../tests/test_memcore_model_routing.py) |
| 协议、请求/工具与图像 | [请求契约验证](docs/request_contracts.md#验证入口) |
| 失败、重试、取消、共享冷却 | [恢复验证](docs/recovery_and_cancellation.md#验证入口) |
| 冻结请求、完整摘要与原子提交 | [维护验证](docs/memory_maintenance.md#验证入口) |
| 用量、审计与工作台观察 | [test_model_provider_input_pressure](../../tests/test_model_provider_input_pressure.py)、[test_cache_usage_reporting](../../tests/test_cache_usage_reporting.py)、[test_prompt_hotpath_efficiency](../../tests/test_prompt_hotpath_efficiency.py)、[test_workbench_feedback](../../tests/test_workbench_feedback.py)、[test_workbench_shared_agent](../../tests/test_workbench_shared_agent.py) |

按改动范围在仓库环境运行 `python -m unittest tests.<名称>`，使用临时数据根/空配置隔离真实服务；[smoke_core_backend](../../scripts/smoke_core_backend.py) 验证回环模型下的启停、HTTP 聊天与记忆连续性。真实外部模型、QQ、桌宠和物理音频另行验收。
