# 命令进程与输出

装配和持久任务交接见[模块地图](../README.md)；产物结算见[资源交接](resources.md)。进程结束、输出排空和任务通知是不同事实。

## 运行归属

[runs/models](../runs/models.py) 定义 `ExecutionRunOwner(profile_user_id, session_id, provider_id)` 与 typed provider 快照。[commands](../runs/commands.py) 校验 owner、run ID、provider availability/结果形状；请求 ID 与返回 ID 不同保留原 ID 并报 unknown，查询不重新执行。[mapping](../runs/mapping.py) 核对状态/时间戳并保留 `execution_unknown`，不根据 stdout 推断成功。

[local/executor](../local/executor.py) 持有同一个 [RunStore](../runs/store.py)。启动在 provider 锁内预留私有日志与运行记录；重复 ID/容量拒绝只清理本尝试创建的日志，不关闭其他运行的句柄。登记后环境构建、shell 准备和 spawn 均在统一失败路径内：写 `spawn_failed:<异常类>`、确认失败记录并释放句柄/容量。关闭先停止准入并请求所有本 provider 活跃进程取消；启动/关闭竞争在进程句柄登记后再次检查。

RunStore 在容量不足时先移除旧终态，仍满则拒绝新运行；活跃记录不被容量/保留期裁剪。`mark_terminal` 在锁内提交事实、锁外通知 observer；观察者失败不回滚进程结果，由持久 Jobs 恢复消费。`execution_unknown` 可成为可淘汰的运行记录终态，但不证明底层进程已经停止。

## 等待与查询

[contracts](../contracts.py) 区分三种时间：

- 工具初始等待经 `normalize_initial_wait_seconds`：缺省 8 秒，范围 1–10；非后台、非 interactive 的 provider 等待还受 [foreground_wait_seconds](../../tools/scheduling/wait.py) 当前批次剩余预算限制。
- Python 直接调用 `ExecutionProvider.run` / `TrustedLocalExecutor.run` 省略参数时签名默认 10 秒；改变 MAX 常量需同时核对 [工具 schema](../../tools/definitions/execution.py) 与这两个签名。
- 查询等待缺省 0、范围 0–60 秒。`execute_exec_status` 持续读取同一游标直到真实终态或本次截止；进度行不会提前终止等待。查询异常保留 `execution_unknown`。
- 执行期限缺省/0 为不限时，正整数才由 watcher 到时终止；非法期限报错。前台/查询等待到期只返回已有输出和引用，进程继续。

运行/分页回执给出可用观察或续读入口；等待决策归 tools scheduling。读完一页不等于进程结束，拿到任务编号也不代表产物或通知已经完成。

## 取消与终态

[local/process](../local/process.py) 监视实际进程：POSIX 用新 session/process group，Windows 用新进程组及 `taskkill /T /F`。取消先写意图，由 watcher 终止并通过 `poll/wait` 确认；`cancel()` 的等待只观察该结果，不能将请求受理写成 cancelled。超时同理；最多 kill 次数仍无法确认时写 `execution_unknown/termination_unconfirmed`，后续取消反馈失败。

watcher 等待读取器排空有独立宽限期。父进程退出但子进程持有管道时保留父进程真实 exit code，并报 `output_open_after_exit`；捕获失败和日志持久化失败各有原因，不能统称任务没结束。确认超时/取消仍保留输出不完整事实。

读取线程自己关闭管道；watcher 不跨线程强关正在阻塞读取的 pipe，以免 Windows close 死锁。终态后遗留读取器进入有界 drainer：关闭请求、保留窗口或容量压力使其退休，仍跟踪到实际退出；活跃运行不会因此失去输出。测试：[kill retry](../../../tests/test_execution_kill_retry.py)、[local boundaries](../../../tests/test_execution_local_boundaries.py)。

## 交互输入

[input.py](../input.py) 为 interactive 提供 pipe 而非 PTY，普通进程 stdin 为 DEVNULL。每次 UTF-8 写入有递增 sequence 与包含 close 标志的指纹；相同序号/相同内容重放回执，不重复写，同序号不同内容和跳号拒绝。pending 时拒绝下一次写；阻塞管道写入在独立线程中进行，不持 executor/channel 锁。

`written` 仅确认字节送入管道，`close` 确认 EOF；实际命令效果仍读运行结果。写失败报告 `input_unknown/pipe_write_failed_do_not_resend` 并保留已写字节，不能换序号重放未知副作用。[input 测试](../../../tests/test_execution_input.py) 覆盖顺序、幂等和关闭。

## 日志与模型视图

[local/output](../local/output.py) 将 stdout/stderr 捕获按同一排序锁写 RunStore 和私有日志；配置的凭据值跨块脱敏后入日志。只有日志实际打开可用才返回 `runlog:<run_id>`。读取/过期清理仍按 owner 和原运行校验；持久日志补读用于已裁剪的内存正文，不凭文件路径恢复执行权限。

命令输出是供人阅读的文本，不是[插件控制帧](../../plugins/docs/process_and_callbacks.md#protocol)。原始 stdout/stderr 各自增量解码为 UTF-8；无效字节可显示为 `�`，不会因此把命令的非零退出变成成功。RunStore 入库时已将文本编码成 UTF-8，分页的严格解码不是对子进程原始字节的假设。Windows 上如需完整保留 GBK 工具的诊断，优先让该工具直接输出 UTF-8（如在该条 PowerShell 命令中为 Python 设 `$env:PYTHONIOENCODING='utf-8'`）；不能改变输出编码时，应在已知源编码的边界转码，不让宿主猜测。

[runs/output](../runs/output.py) 的 cursor 绑定 run 的绝对字节位置，完整行优先分页，超长单行保 UTF-8 边界并向前推进。Store 同步维护累计字节、LF 数及每至少 64 KiB 的稀疏行起点；内存裁剪不改变累计坐标。日志持久化失败显式报告且不返回假可读凭据；日志过期清理不删除活跃句柄。

[runs/views](../runs/views.py) 对固定快照提供 head/tail/head_tail/range/字面 search；since 保留字节游标。`read_output` 在原锁内固定字节终点、真实行计数、索引、状态、exit code、可见原因和 progress；tail 有界回读，range/search 用稀疏起点。预算与扫描不完整、未换行末行/长行片段明确标记，未扫描全部时不能声称全日志无匹配。

首次 [run](../../tools/handlers/execution_runtime/run.py)、[control](../../tools/handlers/execution_runtime/control.py)、[completion_reader](../../tools/handlers/execution_runtime/completion_reader.py) 以及普通 Jobs 结果视图共用 `output_view_feedback`。模型只见任务引用、真实范围/总行数、省略事实、状态/退出码、非空原因与可执行回读；完整 DTO/扫描诊断留在内部 `capability_execution.output_view`。短引用重建保留 spawn 失败、管道警告和通知失败，不把同页 followup/envelope 当成两份正文。

空页区分运行中暂无输出、确认终态无输出、请求范围为空、搜索未匹配；unknown 不宣称已结束。head_tail 的完整行补读只覆盖首个未显示缺口、不跨入已显示尾部；部分行保字节游标。运行中已展示全部时列 `status_query`，仍有未显示页时列 `next_call`，两者不强塞等待量。

[feedback.execution_progress](../runs/feedback.py) 仅投影已知 elapsed/output_bytes/output_idle；只新增字节更新捕获时间，终态冻结时间。缺字段为未知而非零，静默不代表卡死；[桌宠工作台](../../channels/desktop/workbench/resources.py) 使用相同语义。回归：[views](../../../tests/test_execution_output_views.py)、[feedback noise](../../../tests/test_execution_output_feedback_noise.py)、[progress](../../../tests/test_execution_progress.py)。

## 环境与工作目录

[paths](../local/paths.py) 与文件工具共用实际目录解析：空 cwd 用执行根，相对路径留在根内，alias 子路径留在宿主授权挂载内，绝对 cwd 可达宿主用户有权访问的现存目录。本地 provider 是宿主用户权限执行，不是 OS 沙箱；命令风险和审批归 capability/permission 链，输出登记另经项目授权。

[environment](../local/environment.py) 默认继承普通宿主环境并剔除凭据类名称/AKANE 内部变量，显式 credential refs 才注入允许的凭据；也支持配置 allowlist，Windows 补必要 OS 变量。宿主工具链、共享下载缓存与项目依赖解析分开；代理探测有短 TTL 缓存。`prompt_environment` 只给稳定事实和凭据 configured/missing，版本探测仅由诊断 `model_environment` 执行；路径失败交提示层标不可用，内部接口错继续抛出。

受管 `PYTHONUSERBASE/PIP_USER` 只在显式 allowlist 模式启用；普通继承模式保留宿主实际工具链与已有缓存设置，不承诺普通pip默认隔离宿主user-site。切换 cwd 不切换解释器；安装前核实际环境并优先复用兼容依赖，不能按旧指南自动安装。资源运行目录的临时变量与共享下载缓存也不等于项目虚拟环境。

[shell](../local/shell.py) 按平台声明准备真实命令。默认包装的 PowerShell 7.2+ 设置 `$PSStyle.OutputRendering='PlainText'`；经典 PowerShell 跳过，显式 pwsh/powershell argv 直通且用户可覆盖。原生程序 ANSI 不在捕获/日志层过滤。[local 测试](../../../tests/test_execution_local.py) 核对环境、凭据、shell、路径和真实退出结果。
压缩后的失败命令卡优先指向**原任务**，不生成重跑命令。[failure_hint](../runs/failure_hint.py) 只在结构化状态为失败/超时且有实际 `cmdN` 时产生短提示：已知退出码、原运行 `read_task_output` 参数、当前输出页中若可识别则引用一行脱敏错误。没有可靠的错误行就读 tail；原运行过期时仍可按卡片 `source_id` 回读当时已保存的工具回执（不保证回执包含全量进程日志）。不改变命令终态、原始结果或成功回执。端到端验证见 [失败命令回读](../../../tests/test_command_failure_recovery.py)。
