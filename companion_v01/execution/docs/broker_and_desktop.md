# Broker、设备与部署策略

本专题说明派发准入与结果处理；[本地进程](process_and_output.md) 的退出事实及 [资源登记](resources.md) 各自核验。Broker 外层 succeeded 只说明回调返回，不能替代内部命令退出码或实际设备动作。

## 派发幂等与租约

[broker/contracts](../broker/contracts.py) 定义 `ExecutionReceipt`、Broker 结果及 `CapabilityOfferSource`。[service](../broker/service.py) 的两份实例 ledger 用 `(ledger_scope, invocation_id)` 查重：server-local 绑定 tool ID 与请求指纹，设备指纹包含 capability/schema、instance 和参数；两执行器间同键冲突也拒绝。

占位在锁内建立，实际回调在锁外；重复 pending 返回 running，完成重放原结果/诊断。两 ledger 超过 512 条时只清理较旧终态、保留最新 384 终态和全部 pending；512 是缓存裁剪阈值而非活跃准入上限。它不是 [Jobs](../../jobs/README.md) 的跨重启幂等账本。

设备派发读取真实 receipt，过期可经 source 刷新，仍过期或 source/实例验证失败返回 `unavailable_before_dispatch`。offer/lease/schema 的存在不授予用户动作权限；[satellite offers](../../channels/desktop/satellite/offers.py) 校验当前实例、Bot 和租约，[invocations](../../channels/desktop/satellite/invocations.py) 管输运及取消。实际结果未收到时不能推断动作没发生。

未分类派发异常保留 `execution_unknown`；安全诊断只有随机 `diagnostic_id`、执行器、`policy_or_dispatch` 阶段和受限内建异常类别，写 `akane.execution.broker` 同一 ID。参数、身份、异常正文及 traceback 不入该日志；[工具结果信封](../../tools/results/envelopes.py) 与设备反馈传递此 ID，诊断本身不是重试授权。重放不重复派发/记日志。

设备截图缓存有额外限制：私有顶层图片只保有限重放，PCUse/个人 Chrome retained result 的截图字节剥离；历史回执不重新取得像素。测试：[retention](../../../tests/test_executor_broker_retention.py)、[diagnostics](../../../tests/test_executor_broker_diagnostics.py)。

## 具体动作授权

[desktop/context](../desktop/context.py) 提供当前用户/会话 scope hash 和派发控制 ContextVar，调用方建立可信上下文。[dispatch](../desktop/dispatch.py) 对只读查询直接 execute；副作用动作每次从可信 principal 查询权限策略（含 resume），先 prepare 取得设备当前具体动作的绑定字符串（本层校验长度为 64 字符）和 required 标记，再核对批准。模型业务参数不能自认权限模式。

审批绑定设备/会话/具体指纹，执行时再验证策略没有变化。坐标动作要求当前模型确有视觉上下文；设备 prepare 成功不是动作已完成。PCUse 多步运行到未来审批节点才请求该步骤，保留已完成步骤与最后图像，获批用 resume_steps；重放整批会重复此前副作用。

个人 Chrome 每阶段 30 秒，覆盖原生 24 秒预算与传输余量；PCUse workflow/带等待 observe 按现行条件使用长预算，其余动作保持自身规则。操作、输运和观察结果分开：图像坏了或观察失败不推断输入未执行，实际动作证据由 [computer_use/outcome](../../computer_use/outcome.py) 整理。测试：[permissions](../../../tests/test_computer_use_permissions.py)、[workflow](../../../tests/test_computer_use_workflow.py)、[transport](../../../tests/test_computer_use_transport.py)。

## 设备结果与像素

[desktop/media](../desktop/media.py) 在真实 satellite 回执上执行专用白名单裁剪，而非普通摘要清洗。保留授权绑定、PCUse 流程字段及个人浏览器的 owned/request_key/receipt_only、closed_tab_id、discovered_tabs、view/next_cursor/input_ready/connection_recovery；未知顶层字段拒绝，嵌套敏感 token/cookie/secret 剔除。

临时像素只接受第一张有界 PNG：base64≤12 MiB、解码≤8 MiB、像素≤16,777,216，校验格式及声明宽高。`extract_images` 先从所有截图中移除字节再验证，失败也不将像素写历史；结果是当前模型 continuation 的 ephemeral observation，不创建 gen 文件或截图台账。原窗口/标签 owned 与冻结观察状态归设备；未知动作只读查询原回执，不在此重发。

[TestClient WebSocket → satellite → broker → personal backend 测试](../../../tests/test_personal_browser_tabs.py) 核对标签回执、冻结观察续读与恢复字段；仅直接 backend 测试不足以证明输运白名单正确。

## 部署策略与预算

[selection](../policies/selection.py) 解析部署配置、核验服务声明；[contracts](../policies/contracts.py) 的 JSON 复制约束输入，[pipeline](../policies/pipeline.py) 在 source 的 service_scope 中解析当前有效代际，按 before/wrap → dispatch → transform/present → observe 组织接线。未选策略或策略递归评估直接 dispatch。

策略回调是无用户/会话授权的全局纯服务；[context](../policies/context.py) 为宿主结果转换/呈现提供唯一 ContextVar，策略内部调用不继承结果处理，finally 恢复旧值。调用方应传准备好的本次 spec，避免重读 handler getter 改变契约；策略契约不替代原审批/撤销。

wrap 重试同时要求：明确 `idempotency=read_only/idempotent`、effects 为空、实际 outcome 可重试、所有 wrapper 同意、次数预算及代际存活检查通过。缺契约或 effectful（即使 effects 为空）拒绝自动重试；execution_unknown 也只有上述安全契约才可重试，成功 outcome 不因 wrapper 请求而重复执行。

transform 校验结果 schema，只保留原宿主 managed_artifacts，不能凭策略数据铸造制品；后处理失败报告 result_processing_failed 并保留原执行 receipt。present/observe 失败只记录有界诊断，不能改写已经发生的动作；wrap-after 失败同样携带已知 execution_status/receipt。[results](../policies/results.py) 将策略失败适配为工具事实，Jobs 与前台共用。

[limits](../policies/limits.py) 的 `ExecutionResourceBudget` 通过单一 ContextVar 共享链路输入字节、依赖深度与调用次数，退出恢复旧值；默认深度32、依赖调用256，输入字节默认无限，配置与模型参数分开。限制失败在 dispatch 前标 `resource_exhausted/not_started`，带目标和预算原因，不新增第二套任务状态。测试：[retry safety](../../../tests/test_execution_retry_safety.py)、[policies](../../../tests/test_execution_policies.py)、[resource policy](../../../tests/test_execution_resource_policy.py)。
