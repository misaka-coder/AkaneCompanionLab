# 模型恢复、取消与路线准入

本目录报告一次请求的失败和安全准入；[Agent generation](../../agent/generation/runtime.py)、[MemCore adapter](../../memcore_integration/adapters.py) 决定等待、持久交接及后续执行。请求/结果边界见[请求契约](request_contracts.md)。

## 逻辑请求预算

[retry](../retry.py) 的 RequestBudget 以 ContextVar 绑定一次逻辑请求；scope 必须覆盖流生成器的实际消费。嵌套 helper 复用外层额度，worker 的 `copy_context` 传同一个预算引用。

| owner | 时间与次数 |
| --- | --- |
| generation `_generate_round` | 首次 SDK 准入开始计时，默认最多5次（首次+4次）、120秒追加窗口；首次仍用原单次超时，不硬截120秒。首次 timeout 后至多再准入一次，兼容发送也占此额度。 |
| MemCore `adapters.call` | `independent=True` 建独立600秒总预算，含首次、后续与等待；实际发送上限为核心 `1+max_retries`。单次 `MEMCORE_LLM_TIMEOUT_SECONDS` 仍管读取，不被聊天预算覆盖。 |

[execution._dispatch_provider](../providers/execution.py) 在实际 worker 重核取消后，通过 [ProviderAttempt](../requests/attempt.py) 取得路线许可、最终核未发送代次并调用 budget.admit；SDK create 前再次检查取消/期限，追加发送 timeout 受剩余时间及原更短值限制。生产 targets 显式 `max_retries=0`，SDK 隐式重试不叠加。

`actual_requests` 是 SDK 发送**准入数**，不等于 HTTP 次数：observer/准入前取消/路线与预算拒绝不计；admit 后最终 gate 拒绝仍计1但 HTTP 可为0；本地 SDK TypeError 保守消费额度。格式修复/缓存兼容共用计数，旧结果的局部 request_attempts 不代替预算。snapshot 仅输出计数与相对时长，不含单调绝对时刻、回调、路线或请求内容，也不是可直接恢复的运行对象。

`decide_retry` 是纯策略，不 sleep/调度/发送。它按固定事实给 retry/defer/finish，基准5/10/20/40/60秒、约±20%扰动、本地上限60秒；有效 Retry-After 是下限，超剩余额度结束或交原 owner defer，不能截短提前发。认证、参数、配额、未知事实不盲重试；500须明确 server/internal/overloaded 类型。预算耗尽是本地拒绝，不是服务临时故障。

## 兼容与失败事实

[failures](../failures.py) 的 ModelFailure 从实际 httpx/OpenAI/requests 异常及 response 取真实整数 HTTP 状态，状态优先于异常类型与文字；错误码仅白名单。Retry-After 接受有限秒数或有时区 HTTP 日期，保留接收时刻，无效/超过一年保持未知。普通 RuntimeError 文案里的 status、timeout 或凭据不产生事实；requests 包装的 urllib3.ReadTimeoutError 按真实内嵌类型识别，普通 ConnectionError 不按文案升级。

- `ModelCallRejected` 表达宿主 observer/工具不支持拒绝；真实 `ProviderContinuationError` 映射 `provider_continuation_invalid`，无 HTTP 状态，不进入传输重试，批次/路线完整性仍严格。
- cache 兼容只在真实400/404/422或明确本地 TypeError，并有具体 cache 参数及不支持证据时删除 cache hint重发；503/未知500回显参数不构成依据。明确原生工具不支持报告 `native_tools_unsupported`，不以静默删除 tools 规避契约。
- 明确400/404/405/415/422 stream不支持产生固定 `compatibility=stream_unsupported`。维护兼容还须未出正文且只一次，见[完整接收](memory_maintenance.md#完整接收与兼容)。
- [同步 JSON](../calls/json.py) 的既有解码失败转流恢复标记 format_repair，保留第二次失败事实及局部 attempts=2；取消和 GeneratorExit 继续传播。Agent 的恢复决定与传输参数兼容各在原层执行，共享同一额度。

可读 `error` 经 [redaction](../redaction.py) 与[共享凭据规则](../../credential_redaction.py) 脱敏、限1000字；`failure=None` 表成功，未知异常为 unknown。Agent 不解析 error 或汇总 last_error 反推本次失败；测试替身也使用真实结果类型与显式 failure。

## 取消与阶段观察

[cancellation](../requests/cancellation.py) 在有取消或 active检查时使用单槽队列及 daemon worker，`copy_context` 保留请求上下文。流内持久取消检查按50ms轮询，headers/done/error与SDK发送前立即复核；预算/路线检查随接收轮询运行，即便下一块迟迟不来仍能退出宿主等待。撤销抛唯一 `ModelRequestCancelled`，关闭持有响应和迟到流；close 是协作式，可能另线程执行，不保证不可合作SDK线程或远端推理已停，也不承诺硬实时门禁。

[attempt](../requests/attempt.py) 仅正文或原生工具参数更新 first_output/last_progress，思考、usage、心跳不算正文。response_elapsed 是 SDK create 返回载体的时刻，非精确首headers时间。timeout 有真实连接异常才标connect；读错误依观测区分 first_response/first_output/stream_idle；维护协议活动另区分 first_response/protocol_idle，不增加首次正文期限。无证据保持未知。ObservedProviderStream 委派私有载体及close，异常只记一次，关闭失败不覆盖主失败。

## 共享路线冷却

[cooldown](../cooldown.py) 的 Host协调器以有效端点/协议/模型/凭据配置共享临时健康状态；实际 Anthropic endpoint、Gemini API版本和 models前缀参与归一。身份只在私有内存比较，不散列/持久化/输出作诊断；client/角色/Bot ID不是服务键。registration 与 owner scope 的重载交接见[模型目标](../README.md#模型目标与重载)。

`pending` 只读不占probe；`acquire` 仅在真实待办到期时给唯一半开许可，`validate_unsent` 在预算前核代次。3次明确 transient 开30秒，probe失败倍增至300秒并保留更长Retry-After；完整协议成功才关闭 episode，随后5秒错峰。取消/预算拒绝/退休/无终止证据只归还probe。已发送流不被新冷却抢断；旧代迟到结果不能重置新状态。这里不产生健康检查或到期付费请求，不持有任务队列。

`service_cooldown` 是 `valid_cooldown_snapshot` 严格校验的固定本地事实，无HTTP/传输阶段证据，不进入 transient分类。generation用 version2 model recovery handoff承载它，outer checkpoint仍version1；partial、真实turn closure、claim/CAS、30分钟门及原权限由[Agent恢复](../../agent/generation/retry.py)与[Jobs Store](../../jobs/store/agent_recovery.py)维持。预算私有route_admission/local_gate_failure只帮助原owner释放资源，不进入snapshot，也不授予续跑权限。

## 验证入口

- 事实/兼容：[test_model_failure_facts](../../../tests/test_model_failure_facts.py)、[test_credential_redaction](../../../tests/test_credential_redaction.py)、[test_generation_retry_policy](../../../tests/test_generation_retry_policy.py)、[test_stream_final_nonstream_fallback](../../../tests/test_stream_final_nonstream_fallback.py)。
- 实际准入/截止：[test_model_retry_budget](../../../tests/test_model_retry_budget.py)覆盖真实SDK loopback+MockTransport、临时SQLite维护、最终gate零HTTP和阶段；[test_completion_model_cancellation](../../../tests/test_completion_model_cancellation.py)、[test_stream_receive_throughput](../../../tests/test_stream_receive_throughput.py)、[test_tool_completion_request_guards](../../../tests/test_tool_completion_request_guards.py)、[test_tool_completion_restart](../../../tests/test_tool_completion_restart.py)。
- 路线与owner：[test_route_cooldown](../../../tests/test_route_cooldown.py)、[test_agent_cooldown_recovery](../../../tests/test_agent_cooldown_recovery.py)、[test_queue_cooldown_admission](../../../tests/test_queue_cooldown_admission.py)、[test_memcore_due_maintenance](../../../tests/test_memcore_due_maintenance.py)、[test_subagent_engine](../../../tests/test_subagent_engine.py)、[test_subagent_continuation](../../../tests/test_subagent_continuation.py)、[test_desktop_chat_waits](../../../tests/test_desktop_chat_waits.py)。
