# 持久任务与完成通知开发地图

这里持有任务登记、领取、控制、恢复、持久结果和完成通知。[execution](../execution/README.md)执行命令进程，[Agent](../agent/README.md)推进模型与工作会话，[conversation](../conversation/README.md)承接原渠道队列，QQ/桌宠执行实际发送。受理、真实执行终态、模型消费和用户交付分别记录。

## 按问题找入口

| 要改什么 | 实现与机制 |
| --- | --- |
| 登记幂等、作用域、claim/取消、工具等待与命令关闭 | [执行与租约](docs/execution_lifecycle.md)；store/admission、lifecycle、leases、tools/managed、processes |
| Agent 队头、输入转交、恢复 CAS 与 due | [队列与恢复](docs/agent_recovery.md)；store/subagents、agent_recovery、recovery、due |
| 通知重复/丢失、模型消费、文件回执、结果还原 | [完成与交付](docs/completion_delivery.md)；completions、store/completion、results |
| 名称/归档、历史/观察分页、消息/项目绑定、持久短名、活动来源与书桌提示 | [记录与作用域](docs/records_scope.md)；agent_sessions、store/agent_views、subagents、references、activities、custom_prompts |
| 工作流资产与后台执行 | [工作流](docs/execution_lifecycle.md#工作流与资产)；workflows/runtime、assets |

## 装配与状态归属

[Bot jobs 装配](../bots/bindings/jobs.py)在实例数据库创建一个 [HostJobStore](store/service.py)，工具、命令、工作流、子代理及插件 Task 适配共用它。Store 正常退出提交、异常回滚并关闭连接，与 MemoryStore 共用文件而各自维护表；请求完成证据批量点查（`request_completion_jobs`）通过 `read_connection_scope()` 在单线程内懒复用一条 `PRAGMA query_only = ON`、autocommit 短只读连接并在退出最外层时关闭，不影响写事务或 WAL checkpoint。[contracts](contracts.py)提供 owner、不可变 Job 快照、状态/模式与 JSON/指纹契约。

[HostToolJobRuntime](tools/runtime.py)组合准入、执行、受管调用和完成发布，持有同一锁/条件变量、scheduled/completion 集合、handler 引用、ManagedCall 和 Agent 完成登记表；使用 engine 的 BackgroundTaskRunner。命令与子代理接收同一完成发布函数及登记表。[Bot 生命周期](../bots/lifecycle.py)负责绑定回调、启动恢复与关闭顺序。`__init__.py` 只说明包。

`tools/managed.py` 的 program 任务查询生成 `read_task_output` 自己的 status/task_ref/output/next_cursor 信封，不透传原工具 CapabilityResult，也不把 job_id、summary 或视图内部字节位置混入公开契约。since 的 output 直接取持久正文当前切片，不能含展示页头；视图查询使用实际选定 output。查询成功与目标 failed/cancelled 分开，真实目标状态保留在值内；编排 tools.wait 再按目标状态解释。验证 `test_orchestration_task_read_contract` 与 `test_orchestration_parent_jobs`；普通模型查询仍走原展示和完成消费路径。

| 身份或事实 | 权威 |
| --- | --- |
| job_id、claim token、checkpoint、attempts/recovery_epoch | HostJobStore：持久任务身份、执行/恢复事实 |
| run_id、日志游标、实际进程状态 | execution provider/RunStore；processes 关联 Job |
| Agent 身份、输入/记忆域 | Agent 与同库子会话记录；不同运行保存各自调用人和授权 |
| completion_event_id/status | 完成通知身份和受理状态 |
| model_consumed_by | 成功模型请求证据提交；显式 legacy 终态观察入口另见完成专题 |
| delivery_receipt | 通知准入、模型参与、渠道发送的分阶段回执 |
| 产物句柄 | 原材料/工作流资产服务；Jobs 保存与还原引用 |

`store/subagents.list_subagents(include_project_binding=True)` 仅供工作台 opt-in 从已读最新头记录投影最小项目绑定（下次默认优先），不展开历史或 checkpoint；默认工具/QQ 列表不增加路径字段。名称、catalog 选择与分组属于[工作台契约](../channels/desktop/workbench/CONTRACT.md)，不改 Jobs 执行坐标。验证 `test_workbench_projects`。

角色每次新轮在请求边界调用 `store/subagents.pending_subagent_questions`。部分索引按 owner、角色、渠道只保留未删除且可能含 `agent_questions` 的候选；`json_each` 仍判断问题状态与顺序，已结束的 Job 也能投递未读消息。历史坏 JSON 保留为候选：索引创建不因此失败，读取所属作用域仍报告原 JSON 错误。验证 `test_host_subagent_question_index`。

## 验证入口

按改动选相关测试，使用临时 SQLite、真实本地进程/后台队列及模型/渠道 fixture：

| 范围 | 测试 |
| --- | --- |
| Store/事务/claim/租约/恢复 | `test_host_jobs`、`test_host_job_boundaries`、`test_job_claim_leases`、`test_plugin_task_recovery` |
| 工具等待/取消/进程/工作流 | `test_host_tool_jobs`、`test_host_tool_job_boundaries`、`test_host_execution_jobs`、`test_tool_foreground_execution`、`test_execution_wiring`、`test_host_workflow_jobs`、`test_workspace_artifact_handoff` |
| Agent 队列/服务恢复/共享冷却 | `test_agent_job_recovery_store`、`test_agent_model_recovery_runtime`、`test_host_loop_due`、`test_agent_cooldown_recovery`、`test_route_cooldown`、`test_subagent_shared_conversation` |
| 完成请求证据/重启/撤权/渠道 | `test_tool_completion_boundary`、`test_tool_completion_request_guards`、`test_tool_completion_restart`、`test_completion_model_cancellation`、`test_idle_completion_consumption`、`test_host_completion_batch`、`test_session_completion_batches`、`test_plugin_completion_revocation`、`test_completion_satellite_cancellation`、`test_desktop_completion_file_scope` |
| 工作会话/观察/引用/目标关联 | `test_host_subagent_jobs`、`test_subagent_management`、`test_subagent_dispatch_snapshot`（先导入、后登记，运行前核验注册收据）、`test_agent_messages`、`test_agent_message_continuation`、`test_subagent_continuation`、`test_workbench_sessions`、`test_workbench_resources`、`test_workbench_feedback`、`test_workbench_observations`、`test_tool_references`、`test_goal_job_correlation` |
| 装配与活动来源 | `test_bot_runtime_boundaries`、`test_backend_route_modules`、`test_role_activities`、`test_initiative_activities` |

[后端 smoke](../../scripts/smoke_core_backend.py)用临时数据及 loopback 模型验证装配、HTTP 聊天/记忆和本地命令。真实 QQ/桌宠界面、外部服务、物理交付仍由对应环境验收。
