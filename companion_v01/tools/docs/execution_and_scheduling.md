# 工具执行与调度

本专题说明调用从准备、授权到真实派发的边界，以及一批工具怎样共享前台等待。工具契约和能力绑定见[工具地图](../README.md)；真实进程、Broker 和持久任务分别归[执行服务](../../execution/README.md)与[Jobs](../../jobs/README.md)。

## 一次准备与真实派发

[preparation.py](../execution/preparation.py) 的 `prepare_tool_invocation` 生成 `PreparedToolInvocation`，保存当前 handler 绑定、同次读取的 spec、原调用、清洁业务参数及验证/故障事实；`validate_tool_invocation` 和 [dispatch.py](../execution/dispatch.py) 的 `execute_tool_invocation` 消费同一对象。

- 内部 Typed 调用与实际 provider 的 Native wire 经协议边界进入；来源、配对 ID 或参数解析失败时不执行业务。正常 Native 提取可为 provider 省略的 ID 补发配对号，业务 normalizer 重建调用时保留原 source/id。
- 准备先核验本次选择，再从 `ContractBoundHandler` 绑定当前实现。spec getter、绑定或 normalizer 抛错属于宿主实现故障；参数不符合契约属于模型参数错误；当前无绑定属于目标不可用。这三类事实分别报告，不能用重试参数掩盖宿主故障。
- 宿主调度字段在业务规范化前剥离；`_tool_*` 协议信息保留于原调用和 `ToolInvocation`，handler 收到清洁业务参数。Native adapter 的 `type`、`arguments` 可以是业务字段，准备层通过原 wire 参数建立业务信封，不将它们误作宿主路由。
- `computer_use` 保留原参数，在准入中执行一次详细动作校验；校验器异常报告 `validator_internal_error`，不归咎于模型参数。

普通 server-local 工具在运行器可用且不属于 `DIRECT_TASK_TOOLS` 时交给 `HostToolJobRuntime.invoke`。受管回调以 `admitted=True` 回到 `_execute_server_local`，复用 prepared spec，不重复准备或登记。直接生命周期入口（命令运行/查询/输入/取消、Agent 创建/管理/通信等）由各自服务持有任务，不套第二层普通任务；无 invoke 路径仍按既有 `accepts(..., spec=prepared.spec)` 判断长任务。

`_execute_server_local` 在原 Broker 调用外成对保留/释放 handler 引用。保留绑定使同次操作继续使用既定实现，但派发 wrapper 仍核验当前可用性和权限；它不是可绕过撤权的授权缓存。`_dispatch_admitted_call` 在实际业务前再次检查取消，已取消调用产生可配对的未执行结果，`cancel_task` 本身仍可派发。持久准入、租约和完成事实见[Jobs 生命周期](../../jobs/docs/execution_lifecycle.md)。

## 调度字段与批次顺序

[scheduling/parameters.py](../scheduling/parameters.py) 的 `scheduled_tool_spec` 和 `extract_scheduling` 共用 `scheduling_parameter`：普通工具默认使用 `background`，业务 schema 已占用时逐次增加 `host_` 前缀；宿主值必须为布尔值，目标业务字段保持原样。直接生命周期工具保留自己的原参数。

修改命名时还须核对 [exposure/projection.py](../exposure/projection.py) 的 `_route_target`、`route_mcp_invocation`：`capability_invoke` / `invoke_mcp` carrier 外层目前单独读取 `background`，内层 `arguments` 仍是目标业务参数，不能仅修改 schema 投影或放宽 handler 校验。

[scheduling/batch.py](../scheduling/batch.py) 的 `execute_tool_batch` 只安排回调，不解析业务参数或拥有后台任务：

1. 从当前执行绑定取得 `parallel_execution` 或 ToolSpec `read_only` 声明，重叠执行相邻的可并行调用。绑定/元信息失败只使该调用退回串行，正常准入仍须执行。
2. 遇到顺序动作先冲刷前段，再运行该动作。这个屏障等到工具回调返回；回调返回后台受理号不等于后台副作用已经结束，真实依赖仍由调用者依据结果处理。
3. worker 数量由 [policy.py](../scheduling/policy.py) 的 `tool_parallel_limit` 提供；`TOOL_MAX_PARALLEL` 默认 10、范围 1–64，由部署配置加载，设置目录标为重启生效。每批读取一次上限，每个 worker 复制批次 Context。超额调用排队而非丢弃；它不是全 Host、后台 Job 或子代理数量上限。futures 按提交次序收集，完成先后不改变工具调用与结果配对。
4. 取消或宿主回调异常也各返回一份结果，不丢掉同批其他调用。异常反馈只带异常类型，不泄露可能含命令或凭据的异常正文。

主角色与工作 Agent 都从 [Agent 工具批次](../../agent/loop/tool_batch.py) 接入相同调度回调并记录证据。模型收到的 `tool_parallel_prompt` 要求把已知参数、互不依赖且无资源冲突的必要调用同轮提交（包括同工具的多次调用）；提示不展示宿主并发上限，也不构成执行许可。

## 一个共享前台窗口

[wait.py](../scheduling/wait.py) 的 `batch_wait_budget` 维护 ContextVar 截止时间，退出恢复外层值，嵌套取更早截止。默认 `AKANE_TOOL_BATCH_WAIT_SECONDS` 为 8 秒，环境值裁到 0–10 秒，解析失败回退 8 秒；显式传给窗口的秒数只限制非负。

`foreground_wait_seconds` 将请求等待量裁到本批剩余时间，没有活动批次时原样返回请求量。并行排队和已耗时间都计入同一窗口，不为每个工具重新给一份默认等待。受管工具与命令 provider 各自消费该预算；窗口到期只结束前台等待，不强杀 Python handler，不替代命令运行期限。显式后台跳过前台等待，任务仍由原运行器继续执行。

`execute_tool_batch` 支持可选 `wait_for_background(deadline)`；共同 Agent 入口没有传入该回调，不能将其理解为每批结束后又隐式等待一次。命令的初始等待、查询等待与运行期限见[执行日志与视图](../../execution/docs/process_and_output.md)。

`TOOL_EXECUTION_HINT` 只在受管运行器可用时接入提示：运行期间推进独立工作；依赖结果时对原 task_ref 有界等待，或交还给已确认的完成唤醒。已有分页按需读取，continuation 表示可用操作，不强制轮询。长命令应输出刷新后的阶段日志；连续静默后依据实际日志/进程证据决定下一步，安静本身不构成取消或重启理由。

## 命令、输入与产物交接

[ExecRunToolHandler](../handlers/execution_runtime/run.py) 在自身直接调用边界解析目录，再进行审批、资源暂存、执行 Job 登记和 provider 调用。项目选择、显式覆盖及已准入冻结的共同规则见[管理与项目](management_and_projects.md#项目位置与准入冻结)。

- [命令审批](../handlers/execution_runtime/approvals.py) 将一次授权绑定 capability/action、cwd resource、provider device、真实授权人和请求 fingerprint；输入到解释器同样可能执行代码，`ExecInputToolHandler` 使用输入动作、run_id、sequence、text、close 的专用指纹。目录或输入变化不能借用另一动作的批准。
- `input_resources` 与显式 cwd 互斥，材料走独立运行目录。仅有输出声明且没有当前项目时也走原临时目录语义；已有 cwd 的输出先经 provider 解析别名，再由项目 `output_directory` 校验授权，资源桥只接收真实目录或执行根相对路径，不自行解释别名。
- 需要追踪时先 `execution_job_runtime.begin`，登记失败则不启动命令并清理已暂存绑定。启动后通知登记失败不抹去运行事实，而是保留 `feedback_notes`，提示继续查原任务。`interactive=True` 以后台模式运行。
- [base.py](../handlers/execution_runtime/base.py) 的 `_owner` 在真实 QQ actor 分区外增加 Agent ID；运行控制身份与材料 `ExecutionResourceScope` 分开，后者仍在原会话可见性内。知道其他身份的 run_id 不授予控制权。
- [control.py](../handlers/execution_runtime/control.py) 先恢复短任务引用再交原 owner/provider。输入 `written` 只证明写入管道，pending 查询原 sequence，不换序号重发；实际程序结果另查输出。取消先撤销匹配 Job 的自动完成通知，再请求执行器停止；只有原 provider 确认停止才报告 cancelled。
- [receipts.py](../handlers/execution_runtime/receipts.py) 仅在已知完成时登记声明输出；失败、超时、取消按真实终态收尾。查询 unknown/unavailable 不证明进程已结束，须保留资源绑定以便后续核验。生成句柄、部分登记失败和用户交付是不同事实，实际输出/完成消费见[结果与完成](results_and_completion.md)。

## 桌面准入与结果

[permissions.py](../execution/permissions.py) 的 `_satellite_channel_rejection` 在普通/后台受理前核验当前受信 QQ actor，只让已配置数字主人通过 QQ 设备门；缺 actor 或旧 reply sender 均不能继承主人资格。正常桌面无 QQ 标记不加 QQ 门，冲突标记保守拒绝。高风险动作另经 `_satellite_permission_gate`，批准绑定具体动作、参数 fingerprint、设备与授权人，渠道资格不是动作批准。

[desktop.py](../execution/desktop.py) 将操作交原 `ExecutorBroker`，并恢复 dispatch scope；`ComputerUseToolHandler` 复用 [adapter](../handlers/adapters.py) 入口、动作指南与契约，指南版本参与契约修订，`cu_` 引用编码完整 digest。Broker 幂等、租约与电脑结果授权分别见[执行与桌面](../../execution/docs/broker_and_desktop.md)、[computer_use 地图](../../computer_use/README.md)。派发后结果未知或截图/观察失败不能改述为“没有执行”；open_browser 真实打开网页也不代表读取页面内容。安全诊断保留于模型反馈与结果信封。

## 修改与验证

- 准备、单次 spec、Native/Typed 配对、真实故障：`tests.test_tool_call_clarity_review`、`tests.test_tool_invocation`、`tests.test_tool_orchestration_contract`。
- 并行、屏障、取消、顺序、共享窗口、业务 background 冲突：`tests.test_tool_batch`、`tests.test_tool_foreground_execution`、`tests.test_agent_message_batch`；等待联动追加 `tests.test_execution_kernel`、`tests.test_tool_completion_boundary.RealExecutionCompletionTests`。
- 命令目录/资源与实际 Shell：`tests.test_project_default_cwd`、`tests.test_execution_output_handoff`、`tests.test_agent_session_scope`、`tests.test_host_execution_jobs`；输出回执核对 `tests.test_execution_output_feedback_noise`。
- 设备真实 actor、精确审批及未知结果：`tests.test_agent_message_authority`、`tests.test_execution_satellite_volume_access`、`tests.test_execution_satellite_terminate`、`tests.test_computer_use_permissions`、`tests.test_computer_use_outcome`、`tests.test_executor_broker_diagnostics`。
- [budget.py](../scheduling/budget.py) 只提供工具轮硬限制与提醒，计数归 Agent 循环；默认不限，提醒一次，最后一批实际执行后才关闭后续工具。检查 `tests.test_turn_mainline_contract`、`tests.test_vn_extensions`；轮内记忆可能已压缩，具体证据按来源回读，续作记录按实际需要保存。
