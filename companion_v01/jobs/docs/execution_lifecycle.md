# 执行登记、等待与租约

[模块地图](../README.md)说明装配；本篇对应 [admission](../store/admission.py)、[lifecycle](../store/lifecycle.py)、[leases](../leases.py)、[工具运行器](../tools/runtime.py)及[命令桥](../processes.py)。

## 准入与受管交接

- 跨回合任务的 `accepted + job_id` 是启动调用的完整配对结果，不是执行成功；后续终态由原 Job、会话完成队列及消费／交付回执承接，不伪造几轮以后返回原调用的迟到工具结果。它不以 Provider 原生异步工具协议为正确性前提；具体模型协议仍归 [model_runtime](../../model_runtime/README.md)。早期方案与阶段取舍见[会话串行和后台任务历史](../../../docs/archive/session_jobs_202609/session_serialization_background_jobs_v1.md)。
- [工具 admission](../tools/admission.py)保留实际 handler，调用可选 admit_execution，以 invocation_id/参数指纹幂等登记并调度。安全载荷由 [requests](../tools/requests.py)筛选，原始客户端上下文/凭据不复制；Agent 归属和冻结授权见[记录](records_scope.md#作用域与目标关联)。登记后调度失败的 [receipt](../tools/receipts.py)保留 job_id/已知状态，调用者据原任务处理。
- [ManagedCall](../tools/managed.py)只在进程内持有真实 context、dispatch、捕获的 Context、结果和 completed/released。普通 server-local dispatch 在具备 invoke 且非 DIRECT_TASK_TOOLS 时走此路径；命令、子代理生命周期及卫星分支按各自任务管理。`accepts.long_task` 用于未受管分支，不是 invoke 的前置条件。
- [worker](../tools/execution.py)领取任务并恢复可信 scope，经原 broker/dispatch 执行业务，保存真实结果和释放 handler；managed_invocation 必须找到原进程绑定，否则明确失败而非重放未知副作用。工具名称历史迁移沿 [tools 协议](../../tools/protocol/names.py)。
- Store 的 create/claim/claim_next 在原事务中比较幂等字段、控制状态、token 和队头；普通调度预检不能取代最终 claim CAS。运行器共用锁、condition、引用 map 与完成表，不另持执行权威。

## 前台等待与查询

- 非 background 调用从同批 [foreground_wait_seconds](../../tools/scheduling/wait.py)取得剩余窗口；窗口内取得终态返回真实完整结果，否则沿同一 job_id 返回受理回执。background 受理后零等待。前台窗口和查询 wait_seconds 仅限制本次等待，不是任务期限或停止请求。
- worker 收尾设置 completed；前台标记 released 后才安排相应通知。直接结果先经 completion_work.query 进入原消费边界，后台回执不等于模型消费；两者不会启动第二次执行。主角色/工作 Agent 使用同一机制。
- task_control 继续校验 owner/角色/渠道/task scope/真实 actor，工具 Job 还核对 Agent ID。查询使用持久结果并保留生产者分页，普通默认 since 顺读完整行预算；非 since 支持首尾/范围/字面搜索并标记 output_source=tool_result。命令默认首尾和日志权威见 [execution](../../execution/docs/process_and_output.md#等待与查询)。line_count 不缩短 since 预算，反馈不推断测试结论。
- 查询页 continuation、已消费/重复 offered 和撤权结果按原逻辑去重流事件/图片/材料；查询正文仍可续读。实际消费见[完成专题](completion_delivery.md#模型消费证据)。
- `producer_bounded` 仅在最终正文（含身份页首）符合 `read_task_output` 的 UTF-8 字节预算时保留整页。超限时以已持久保存的完整正文无损子分页，预算预留并核验页首/短引用开销；最后一个子页仍保留生产者原有 complete/continuation，存储正文读完不冒充来源读完。此保证限于 task_control 的 since 查询，不代表通用反馈、即时结果或 MemCore 的所有视图都有统一硬上限。

## 编排父子任务

- `ToolExecutionContext.parent_task_scope` 单独持有编排父任务及其 `pending_work`，不替换原 `execution_scope`、项目位置或短引用作用域。编排 worker 用 `detach_wait_budget` 脱离外层前台等待窗口；外层八秒返回受理后，内部子调用仍可等待真实终态。
- `program` 子 Job 使用 `silent + current_turn`，不建立独立模型完成唤醒；`silent + timeline` 的普通历史语义保持不变。子命令登记到父 `pending_work` 并禁用独立完成通知，停止父任务级联请求取消，但真实终态仍由执行器确认。
- 受管子调用若在前台窗口内直返（`direct=True`），`ManagedToolMixin.invoke` 将既有 `job_id` 与原作用域 `task_ref` 写入 `state_updates["capability_execution"]`（不改动业务 `CapabilityResult` 载荷结构，仅当 worker 异常无 `execution.result` 时为 `program` 补结构化错误回执），避免宿主二次登记或幂等冲突。
- 同步子调用经 `HostToolJobRuntime.record_completed_child` 保存 `stored_tool_result` 和原始反馈，由 Store 单事务直接插入终态，不经过 queued，后台 claim 不会重复执行。回执给出原作用域 `task_ref`，沿既有 `read_task_output`、owner/actor/Agent/task scope 隔离与分页回读；保存结果不意味着模型已消费。
- 验证 `tests.test_orchestration_parent_jobs` 覆盖真实超过八秒的等待、静默完成、级联取消本地子进程、前台直返身份传播、终态记录防抢占/隔离/回读，以及程序结果重分页。

## 取消与租约

- request_cancel 在 owner/CAS 事务中设置 cancel_requested，并把后续自动发布收束为 silent/current_turn；queued/paused 可立即 cancelled，running 必须等待执行器结算。迟到结果保存真实成功/失败/取消，可显式查询；取消不冒充消费、失败或停止证明。
- 普通工具 task_control 先撤销通知/清活跃引用，再最多等待三秒确认 worker；真实 cancelled 才报已取消，未确认返回 cancel_failed/termination_not_confirmed，completion_suppressed 独立表达通知已抑制。Python 线程不被强杀；命令终止由 provider 确认。
- JobClaimLease 仅续租现有 token；取消/撤权进入 stopping 仍续租到真实执行排空。guard 生命周期绑定命令、工具、工作流和 Agent 的执行/结算，不因前台返回结束。
- 续租 Store 异常是观察失败：安全记录异常类型、下一心跳重试，不丢弃实际结果。只有 CAS 明确拒绝才失权；Store 同事务将本 token 的过期 claim 写 unknown，失败回滚再观察。失权不重新 claim/重放业务，旧 token 不覆盖新 owner/终态。
- 续租等待只持弱引用，owner 消失可自然到期；close 等在途 Store I/O 与线程真实退出，线程启动失败也能清理。任务期限、等待、取消请求和 lease 活性各自独立。

## 命令关闭与工作流

- 命令在进程启动前登记 job_id/run_id；短命令保持 silent，观察到 running 才 arm 通知，快速终态竞争由 Store 原子处理。已有取消/撤权不能重新 arm。
- processes.close 关闭新准入；只有观察 provider 真终态并完成/明确 stale 结算才能释放 tracking/guard。未排空返回 False，Bot 保留 shutdown_pending 供重试；engine stopped 或持久 unknown 都不是进程退出证明。
- 已观察终态存在 `_TrackedRun.terminal`；Store 暂态写入失败保留 guard，后续 close 只重试该终态落盘，不重启/重取消命令，不要求 RunStore 重发一次性事件。准入末端与 close 共锁，关闭后不能挂新 guard。

## 工作流与资产

[workflows/runtime](../workflows/runtime.py)登记 silent/current_turn 任务，经注入的通用 workflow runner/broker 执行、恢复、回读和真实结算；Bot 注入 ComfyUI runner，数据类型直接复用 `capcore_adapter_comfyui.execution`。[assets](../workflows/assets.py)按 job/kind 校验 opaque handle，临时写后 replace，输入与输出按各自生命周期清理；结果必须取得真实终态/产物。插件 Task 使用共同 Store，其公开权限/代次适配归[插件](../../plugins/README.md)。

验证入口见[模块表](../README.md#验证入口)，重点 `test_job_claim_leases`、`test_tool_foreground_execution`、`test_host_execution_jobs` 和 `test_host_workflow_jobs`。
