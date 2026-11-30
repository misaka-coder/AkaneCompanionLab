# 工具编排

本目录承载 JS 编排运行、会话数据和子调用桥，不拥有工具业务实现或额外审批策略。当前实施设计见[草案](../../../docs/plans/tool_orchestration_design_v1.md)，入口接线及完整验收进度见[检查点](../../../docs/plans/tool_orchestration_implementation_checkpoint_20261115.md)。

## 状态和边界

- `workspace.py`：可信 bot/角色/profile/会话/agent/群 actor 作用域的进程内数据。JSON 深拷贝；每次执行事务隔离，正常提交才发布，异常/取消丢弃，冲突明确返回。跨调用与上下文压缩保留；不承诺跨后端重启。群 actor 缺失不可退到共享空桶。
- `runtime.py` / `worker.py`：独立 Python worker 内嵌 mini-racer 0.14.1 V8，JSON-lines RPC；只暴露 JS 计算、工具桥与工作区，不天然暴露文件/进程/网络或宿主环境。Windows Job Object 的资源上限/整树终止归 `windows_job.py`。资源限制可配置，超限错误不冒充完整成功。退出时先停止 worker，再有界等待在飞宿主回调登记，并通过宿主注入的 `on_abort` / `cleanup_callback` 接管子任务；超时仍未结算的调用进入诊断，不能把停止 JS 等同于副作用已取消。
- `bridge.py`：`tools.call` 默认等待子任务终态；`tools.start` 显式句柄；wait/cancel 使用注入的宿主任务操作。取消受理不代表停止，等待超时不代表自动取消。桥不替代真实 handler 准入，也不负责把子调用正文写入模型历史。
- `notices.py`：仅元数据索引，限制索引条目时标明省略数量并允许完整 list，不截断已保存正文。提示接线在 `prompts/context/orchestration.py`，只进临时上下文，不写持久历史或稳定前缀。
- `exposure/projection.py::route_capability_target`：程序子调用复用普通 capability_invoke 的当前契约和 execution_allowlist，无需 capability_invoke 常驻；禁止递归编排入口及发现入口，不以曝光档位代替权限。

## 宿主交接

- `definitions/orchestration.py` / `handlers/orchestration.py` 定义 `capability_exec`；`assembly.py` 注入 engine 与 `engine.orchestration_workspaces`。入口与普通工具并存，非递归执行器；发现和加载仍在程序外进行。
- `host.py` 负责把 JS 桥请求交给既有 Typed dispatch，沿用当前身份、execution_allowlist、审批和绑定契约。`ParentTaskScope` 与 `result_consumer="program"` 将子调用结果交回程序，普通子任务不独立唤醒父模型；外层仍适用既有前台窗口及后台 task_ref。
- worker 的 call_id 仅在单段脚本内递增。host 在派发与同步任务证据登记时统一绑定 `execution_id:call_id`，避免不同脚本碰撞会话级 broker 幂等账本；同一子调用仍使用稳定身份，不通过自动换号重试绕过冲突。自动等待的每次 `read_task_output` 轮询是独立查询，使用 `execution_id:call_id:poll:sequence`，既不复用原工具 ID，也不复用上一页缓存结果；轮询不重新执行原工具。
- `tools.call('read_task_output', ...)` 是查询：查到失败/取消任务仍可成功返回 `.data.status` 与原文 output；查询失败另报错误。`tools.wait` 则解释该任务执行状态，将 failed/timed_out 保持为失败、cancelled 保持为取消，不把成功读取误报成子任务成功。原生项目/目标工具的结构化值由各自 handler 产出，详见[管理与项目](../docs/management_and_projects.md)。
- 结果只接受真实 `CapabilityResult`，不会从展示正文猜值；声明 output_schema 的工具还需校验结构。已发生的调用即使返回契约错误也不自动重试，原始结果须保留可回读任务引用。缺少结构化契约的工具返回明确不可用，不伪造成功。
- 外层的结构化结果保留程序返回值、控制台摘要和子调用台账。`feedback.py` 只改模型展示：脚本状态与各子调用状态分开，按项显示程序选出的正文；保留源码行/列、原日志行号、错误和原任务回读，工作区正常提交及耗时留在结构化结果。未返回的工具正文不会补进模型历史。工作区事务失败不撤销已发生的工具副作用；取消受理、JS 停止和宿主操作实际停止分别判断。
- 子调用的正式文件/产物/审批事件仍须交回外层渠道，不因 program 消费者跳过模型预览而丢弃。host 只中继已知渠道效果事件，按调用/所属任务与完整事件去重；程序异常不撤销已受理效果。`tools.call('read_task_output', ...)` 只回读证据，不重新发送旧文件；`tools.wait` 可中继本段执行所拥有子任务的终态效果，不接管任意历史任务的投递。

宿主入口及取消边界仍须以联合验收和[实施检查点](../../../docs/plans/tool_orchestration_implementation_checkpoint_20261115.md)的最新结果为准，独立运行测试不能替代该闭环验收。

## 程序侧结果

`await tools.call(name, args)` / `await tools.wait(handle)` 返回桥接信封，先检查 `status` / `error`，工具业务值在 `.data`，不是直接展开到顶层。`tools.start` 返回显式任务句柄。业务拒绝或失败可能作为错误信封返回，不应仅依赖 JS `catch`。例如：

```js
const result = await tools.call("list_memory_conversations", {});
if (result.status !== "succeeded") return result;
return result.data;
```

具体工具参数和 `.data` 形状仍以该工具加载后的权威接口为准，不猜测 `items`、`conversations` 等业务字段。先在外层加载需要的接口，再编写程序；脚本内不递归调用编排器或能力发现/加载工具。无结构化声明的旧式纯文本使用 `.data.text`，显式结构化值与失败状态不会被展示文字替换；适配入口见[结果契约](../docs/results_and_completion.md#程序消费的结构化结果)。登记后的产物引用在统一信封 `.artifacts[].handle`，不强塞进或覆盖业务 `.data`。并发文档可用 `Promise.all` 生成，检查每份结果的精确登记句柄后再调用 `send_file`，不能把生成成功当作已发送。

只为读几份源码或日志时，可以直接返回这些调用的结果信封，或返回未改写的 `.data` 页。模型展示可将它们与真实子调用对应起来；手工筛选的其他返回也保留换行，不猜它属于哪条回执。预览省略的部分用该项的 `read_task_output` 回读，原工具页有后续时另列真实续读调用；整份程序返回仍可从一次性 JSON 回读材料取回。两种回读都不用重跑脚本。

## 验证

`tests.test_orchestration_workspace`、`tests.test_orchestration_runtime`、`tests.test_orchestration_bridge`、`tests.test_orchestration_routing`、`tests.test_orchestration_notices`。运行时测试创建真实 V8 worker，覆盖异步并行、超时取消、内存/输出错误、事务与异常隔离；不是仅模拟引擎。管线另测 `tests.test_orchestration_capability_results`、`tests.test_orchestration_memory_flow`，最终入口以 `tests.test_orchestration_host` / `tests.test_orchestration_parent_jobs` 及真实任务链为准；程序内分页扩窗成功不等同于最终请求投影已经验证。

线上缺口回归另见 `test_orchestration_invocation_identity`（真实日志、查询与失败分开）、`test_orchestration_task_read_contract`（失败任务与 Unicode 大正文分页）、`test_orchestration_native_results`（并行源码预览与逐项回读、项目和目标业务值）、`test_orchestration_projection_boundary`（实发模型请求只见程序所选结果与台账）。

通用 Broker 结果和截图原值隔离见 `test_desktop_program_results`；外部/文本/显式空值见 `test_program_output_contracts`；真实插件并发生成、精确句柄交付、查询不重发及跨会话拒绝见 `test_orchestration_document_delivery`。QQ 的序列化使用真实渠道代码、仅网络传输替身，不等同在线客户端已收到。
