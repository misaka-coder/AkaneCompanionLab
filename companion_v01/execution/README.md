# 共享执行层开发地图

本目录管理本地进程事实、执行资源交接、目标派发及部署策略。[tools](../tools/README.md) 管工具参数与权限接线，[jobs](../jobs/README.md) 管持久任务和恢复，[materials](../materials/README.md) 管材料凭据，渠道管实际传输/显示；这些状态分别核验。

当前操作与排错从[通用执行指南](../../docs/akane_general_execution_v1.md)进入；原Phase 5混合指南已在其历史链接中完整保留，旧公开名称、平铺源码路径、默认pip隔离及“Skill未实现”不作为当前契约。

## 按任务找机制

| 要改什么 | 权威说明 | 关键实现 |
|---|---|---|
| 等待、取消、stdin、输出页及环境 | [进程与输出](docs/process_and_output.md) | [local/executor](local/executor.py)、[runs/commands](runs/commands.py)、[runs/views](runs/views.py) |
| 输入暂存、项目输出、登记失败和清理 | [资源交接](docs/resources.md) | [resources/bridge](resources/bridge.py)、[staging](resources/staging.py)、[registration](resources/registration.py) |
| Broker 幂等、设备租约、审批、策略重试 | [派发与设备](docs/broker_and_desktop.md) | [broker/service](broker/service.py)、[desktop/dispatch](desktop/dispatch.py)、[policies/pipeline](policies/pipeline.py) |

## 装配与交接

[engine 服务工厂](../engine_services/service_factories.py) 构造本地 provider；[Bot 装配](../bots/assembly.py) 和[插件绑定](../bots/bindings/plugins.py) 注入 Broker、部署资源限制与策略服务。[工具装配](../tools/assembly.py) 在 provider、生成文件服务和工作目录具备时创建资源桥。

本地命令路径：[工具 dispatch](../tools/execution/dispatch.py) 准备身份、审批及前后台交接 → Broker 执行 server-local 回调 → [run handler](../tools/handlers/execution_runtime/run.py) 核对声明与 cwd → provider 登记/启动真实进程。工具单次派发直接传 `PreparedToolInvocation.spec` 给 `policy_spec`；spec 只是本次契约，授权仍经过 grant、审批、保留/释放及撤销检查。持久任务恢复由 Jobs 读取实际 handler。

程序消费的命令查询由 `handlers/execution_runtime/receipts.py` 区分查询与执行：`read_task_output` 对已知 completed/failed/timed_out/cancelled 返回查询成功和原始执行状态；unknown/unavailable 等查询错误仍失败。`run_command` 的非零退出仍失败，`tools.wait` 再按执行状态解释，不因查询成功而报执行成功。回归见 `tests.test_orchestration_invocation_identity`。

终态路径：provider 写 RunStore → [jobs/processes](../jobs/processes.py) 接终态观察 → [completion_reader](../tools/handlers/execution_runtime/completion_reader.py) 查询原运行 → [receipts](../tools/handlers/execution_runtime/receipts.py) 结算产物并投影结果。通知/登记失败不能改写已确认的退出码；后台完成后的聊天、QQ、桌宠交付由 Agent 与渠道负责。

设备路径：[tools/execution/desktop](../tools/execution/desktop.py) 或[个人浏览器后端](../browser/personal/backend.py) 建立可信作用域 → prepare/具体审批/execute → Broker → [satellite offers](../channels/desktop/satellite/offers.py) 核对实例与 Bot → [invocations](../channels/desktop/satellite/invocations.py) 派发/取消并接实际客户端结果。HTTP/WebSocket、窗口会话、浏览器标签和冻结观察由各自渠道与设备持有。

## 状态与凭据

| owner | 标识与边界 |
|---|---|
| [ExecutionRunStore](runs/store.py) | `run_id`、owner、内存输出/行索引和确认终态；字节 cursor 绑定原 run |
| [TrustedLocalExecutor](local/executor.py) | 进程、stdin、读取器、私有日志及配置；`runlog:` 只在日志真实可读时公开 |
| [ExecutionResourceBridge](resources/bridge.py) | run 的输入/输出绑定、暂存准入和幂等登记；材料账本仍归材料服务 |
| [ExecutorBroker](broker/service.py) | `invocation_id`、请求指纹和可信执行凭据；实例内缓存不是 Jobs 跨重启账本 |
| [Jobs](../jobs/README.md) | `job_id`、完成消费和重启恢复；任务已登记不等于进程已完成 |
| [项目工作区](../project_workspaces/README.md) | 项目归属、选择和输出目录授权；执行 provider 统一解析真实 cwd |
| [策略上下文](policies/context.py) | 单一链路 ContextVar，在 set/reset 范围交接结果；不复制会话/任务状态 |

`gen_*` 登记、日志 `output_ref`、执行 receipt、宿主任务引用各有自己的作用域，不能互相代替授权或完成证明。媒体回环与工作流接入归 [capabilities](../capabilities/README.md)，语音会话和播放回执归 [voice](../voice/README.md)；它们复用执行基础设施但保有各自生命周期。

## 验证入口

| 改动 | 检查 |
|---|---|
| provider 契约与实际接线 | [kernel](../../tests/test_execution_kernel.py)、[run boundaries](../../tests/test_execution_run_boundaries.py)、[wiring](../../tests/test_execution_wiring.py)、[provider config](../../tests/test_execution_provider_config.py) |
| 本地启动、环境失败、并发准入和取消 | [local](../../tests/test_execution_local.py)、[local boundaries](../../tests/test_execution_local_boundaries.py)、[kill retry](../../tests/test_execution_kill_retry.py)、[input](../../tests/test_execution_input.py) |
| 输出快照、UTF-8、模型空页与进度 | [output views](../../tests/test_execution_output_views.py)、[feedback noise](../../tests/test_execution_output_feedback_noise.py)、[progress](../../tests/test_execution_progress.py) |
| 输入/产物预算、项目目录和并发清理 | [resources](../../tests/test_execution_resources.py)、[resource boundaries](../../tests/test_execution_resource_boundaries.py)、[output handoff](../../tests/test_execution_output_handoff.py)、[workspace handoff](../../tests/test_workspace_artifact_handoff.py) |
| Broker/策略/预算 | [retention](../../tests/test_executor_broker_retention.py)、[diagnostics](../../tests/test_executor_broker_diagnostics.py)、[retry safety](../../tests/test_execution_retry_safety.py)、[policies](../../tests/test_execution_policies.py)、[resource policy](../../tests/test_execution_resource_policy.py) |
| 后台完成/恢复和输出投影 | [host execution jobs](../../tests/test_host_execution_jobs.py)、[tool completion](../../tests/test_tool_completion_boundary.py)、[completion restart](../../tests/test_tool_completion_restart.py)、[host tool jobs](../../tests/test_host_tool_jobs.py) |
| 真实设备回执与审批续跑 | [PCUse transport](../../tests/test_computer_use_transport.py)、[permissions](../../tests/test_computer_use_permissions.py)、[workflow](../../tests/test_computer_use_workflow.py)、[personal tabs](../../tests/test_personal_browser_tabs.py) |

[后端 smoke](../../scripts/smoke_core_backend.py) 使用临时数据、loopback 模型和真实 HTTP/本地命令接线。真实桌面、QQ、外部执行端与部署策略需对应环境验收；符号链接检查受系统权限限制时明确记录跳过。
