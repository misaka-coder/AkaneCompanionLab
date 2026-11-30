# 通用系统执行指南

本文是宿主命令能力的使用与排错入口；实际契约以当前 ToolSpec 和[执行模块地图](../companion_v01/execution/README.md)为准。原 Phase 5 指南的319行快照已[完整保留](archive/general_execution_phase5_20260809/akane_general_execution_v1.md)，旧工具名、源码路径、默认安装环境和“Skill尚未实现”等表述不再指导当前操作。

## 当前工具与执行位置

| Native 工具 | 职责与边界 |
|---|---|
| `run_command` | 按宿主声明的 shell 启动命令；参数为 `command`，不是 `cmd`。受真实请求者权限、当前 provider 和具体审批约束 |
| `read_task_output` | 用返回的 `task_ref` 查询原任务、观察输出或续读；不重新启动命令 |
| `cancel_task` | 请求原执行器停止；受理取消或撤销完成通知不证明进程已停 |
| `write_command_input` | 仅对 interactive 命令写 UTF-8 pipe 或关闭 stdin；不是 PTY，输入解释器也可能执行代码，使用专用审批指纹 |

命令运行在后端宿主，而非自动在用户电脑执行。云端 Shell 仍是云主机命令；绑定电脑的桌面能力经[设备执行链](../companion_v01/execution/docs/broker_and_desktop.md)核身份与回执。`TrustedLocalExecutor` 使用宿主用户权限，**不是 OS 安全沙箱**；目录校验、环境筛除和独立暂存不阻断命令访问宿主用户本来有权访问的其他资源。

普通新调用省略 cwd 时采用当前项目，否则使用执行根；显式目录仅覆盖该调用。已准入任务、运行命令和分页绑定原位置，后续 select/close 不将它们迁往新项目。`input_resources` 独立暂存且不能带 cwd；`output_globs` 的项目/临时目录分支、路径授权、新变文件登记及清理见[工作目录契约](current_working_directory_contract_v1.md)与[资源交接](../companion_v01/execution/docs/resources.md)。登记 `gen_*` 不等实际交付，需按真实[材料发送链](../companion_v01/materials/docs/generated_and_delivery.md#prepare)另行判断。

## 等待、观察与确认终态

- 初始等待、查询等待和命令运行期限是三种时间。工具初始等待1–10秒，缺省8秒，并受本批剩余前台窗口限制；`background=true` 跳过前台等待。查询等待0–60秒，缺省0秒；进度行不会单独结束等待。`timeout_seconds` 省略/0为不限运行时间，正数才设置期限；等待窗口到期不终止原命令。
- 返回 running 或任务编号是仍在进行的事实；推进独立工作，依赖结果时按原引用有界等待或交还已确认的完成唤醒，不反复重启同一命令。普通 final 不隐式等待所有后台任务，也不自动转发给其他 Agent。
- 命令默认首尾视图；带 cursor 默认 since。可显式选 head/tail/range/search 等视图，按原 next_call 和不透明 cursor 续读；进程终态不表示日志已经全部读取。普通后台工具结果的默认原逻辑页与命令日志视图不同。完整行、UTF-8、长行及搜索扫描预算见[进程与输出](../companion_v01/execution/docs/process_and_output.md)。
- `output_ref` 仅在日志真实可读时返回，是 owner-scoped 的不透明引用，不是可猜测的磁盘路径或独立授权。短 task/page 引用、内部 run_id、材料句柄和交付回执也不能互相替代。
- 取消/超时须由执行器确认停止，才分别报告 cancelled/timed_out；有界 kill 仍无法确认时保留 `execution_unknown/termination_unconfirmed`。父进程退出但后代仍持输出管道时，保留真实退出码及 `output_open_after_exit`，不把输出未排空改写成成功完整日志。
- interactive 输入以递增 sequence 去重；pending先查原操作，written只表示进入管道，结果另查输出。未知写入不换序号重发。

具体实现、等待预算和输入去重分别见[执行调度](../companion_v01/tools/docs/execution_and_scheduling.md)、[进程生命周期](../companion_v01/execution/docs/process_and_output.md)；不要把低层 Python 默认参数与 Native 工具缺省值混为一谈。

## 宿主配置、环境与权限

`EXECUTION_ENABLED` 等执行配置属于启动边界，不是模型可改写的 provider 或 control-center 热设置。缺省执行根由宿主创建；显式配置的不存在目录不自动创建。配置允许的工具声明与运行 readiness 分开：已配置 provider 暂不可用时，保留结构化 unavailable，不以 schema 存在证明可执行。QQ 还须通过宿主 `EXECUTION_QQ_ENABLED`、可信发起人及其操作策略，不能借群共享状态、昵称、管理员身份或 conversation_ref 获得主人权限；见[权限分组指南](access_permission_families_v1.md)。

默认子进程继承筛除凭据类名称和 AKANE 内部变量后的宿主环境及工具链；显式 allowlist 模式才启用受管 `PYTHONUSERBASE/PIP_USER`。普通模式**不保证**pip默认隔离安装、不污染宿主user-site；共享下载缓存不等于项目虚拟环境，改变 cwd 也不切换解释器。安装前核实际解释器、依赖和版本，优先复用兼容环境，不依据旧指南自动安装。

工具参数不接受临时 env/凭据值。宿主可按允许的变量名称配置凭据引用，提示只给 configured/missing；已配置真实值跨输出块遮蔽后入日志。名称筛除和精确值遮蔽不是任意秘密发现或恶意命令沙箱保证，不能把密钥主动读出写入参数或稳定记录。合法 UTF-8、必要路径及周围诊断证据保留，与真实凭据脱敏分开。细节以[环境与目录实现](../companion_v01/execution/docs/process_and_output.md#环境与工作目录)及[本地环境代码](../companion_v01/execution/local/environment.py)为准。

## 失败排查与完成证据

| 事实 | 下一步 |
|---|---|
| provider 未配置、工作目录缺失或 readiness 异常 | 查当前启用与真实目录；失败不证明任何命令启动，不能虚构进度 |
| 容量拒绝 | 等既有运行按真实终态释放容量；不改旧运行或冒认其输出 |
| 原任务不存在/已过期 | 核原引用、owner和保留范围；丢引用不证明未执行，不自动重跑有副作用命令 |
| `execution_unknown`、取消未确认或通知登记失败 | 保留原身份及原因，按已有日志/任务回读；未知副作用不盲重放 |
| 已完成但输出/产物登记不完整 | 分别报告真实退出码、未排空/未登记部分及已存在句柄；不概括成已交付 |

运行 owner 按真实 profile/session/provider及工作Agent身份隔离；知道任务ID不授予查询、输入或取消权限。审批绑定当前动作、资源、provider和请求指纹，不同命令或输入不能借同一批准。

工具调用/结果、MemCore写入或投影、任务完成发布、真实模型请求消费与用户送达独立。记忆复用共同[事实写入](../companion_v01/memcore_integration/docs/writes.md)和[投影机制](../companion_v01/memcore_integration/docs/projection.md)，不复制一套“仅final之后结算”的通用保证；记忆失败不倒写真实工具执行成功。分页、通知和消费见[结果与完成](../companion_v01/tools/docs/results_and_completion.md)。

[Skill](../companion_v01/skills/README.md)已是独立手册系统：加载只读内容，脚本仍通过当前执行工具及原权限运行，不自动安装、不授予额外执行权。历史“未来Skill”不是当前待施工清单。

## 维护与验证

实现入口、状态归属和精确测试从[执行地图](../companion_v01/execution/README.md#验证入口)选择。涉及声明/配置看 provider config，等待/取消看 local与kill retry，输出看 views/progress，交互看input，完成消费看tool completion；使用临时数据、受控子进程或替身并记录真实范围。文档检查、退出码0或隔离测试通过均不等于真实QQ、用户项目、音频、云端或全部设备验收。
