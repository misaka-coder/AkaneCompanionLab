# 项目工作区开发地图

[ProjectWorkspaceService](service.py) 管理项目归属、会话选择和源码操作；各 mixin 共享同一个 Store、执行根、保护目录及 `RLock`。工具、桌宠和工作 Agent 复用此服务。命令运行归 [execution](../execution/README.md)，文件工作台及产物凭据归 [materials](../materials/README.md)。

2026-08的[收口执行单与封板报告](../../docs/archive/project_agent_tooling_20260819/project_workspace_and_agent_tooling_closure_v1_report.md)保留故障、失败和未部署事实；强制登记、旧工具名、8192命令上限、全路径隐藏及旧群选择边界不作为当前契约。

## 按修改目标找入口

| 要改什么 | 入口与交接 |
| --- | --- |
| 项目身份、共享选择、创建/绑定/关闭/归档 | [scopes](scopes.py)、[contracts](contracts.py)、[catalog](catalog.py)；[Store/workspaces](../store/workspaces.py) 保存记录与选择 |
| cwd、执行别名、输出授权和操作根 | [paths](paths.py)；命令 provider 负责解析/挂载与进程生命周期 |
| 列表、UTF-8 读取、搜索和可选 rg 候选 | [inspection](inspection.py)、[search_candidates](search_candidates.py)；[源码操作机制](docs/source_operations.md#search) |
| 写入、版本冲突、补丁及回滚 | [writing](writing.py)、[patching](patching.py)；[提交机制](docs/source_operations.md#mutation) |
| 项目根规则和 Agent 冻结快照 | [instructions](instructions.py)；[Agent 驱动](../agent/subagents/driver.py) |
| 模型分页、revision、失败反馈 | [工具 handler](../tools/handlers/project_workspace.py)、[工具定义](../tools/definitions/project_workspace.py) |
| 桌宠项目动作 | [routes/desktop_pet.py](../routes/desktop_pet.py) 的 `/desktop-pet/project-workspaces/action`；[工作台 projects](../channels/desktop/workbench/projects.py) |
| 产物登记与实际交付 | [file_registration](../tools/handlers/file_registration.py)、材料服务及渠道发送 |

<a id="identity"></a>
## 身份、目录和会话选择

- `ProjectWorkspaceScope` 是不可变归属/选择契约。catalog 按 owner_kind、owner_id、actor_scope 过滤；QQ 群以群 selection_key 共享当前选择，成员可见当前群项目，不因此看到另一成员的私人列表。工具派发仍按真实请求 actor 授权，共享 cwd 不授予命令或文件权限。
- 主角色主人桌宠/私聊通过私人会话映射共享归属。工作 Agent 传 `working_agent=True`，按真实父执行身份解释 catalog；`for_agent` 仅将选择绑定稳定 Agent ID，不改 owner/actor。同一 Agent 群成员共用选择，父会话及其他 Agent 的选择独立。
- 兼容私人 QQ 历史记录时，只将可确定的 `private/<profile>` 归属幂等升级为 `qq_user`；没有原作者的历史群记录不猜归属。
- `create` 在执行根 `Projects/proj_...` 建目录并选择；`bind_existing` 登记绝对宿主目录为 `host_bound`，不复制源码。同 owner 对相同规范路径重复绑定重用记录并恢复 active。默认 `select=True`；工作台可用 `select=False` 只登记，`resolve` 只读取可见项目。
- `close` 只解除当前选择；`archive` 更新登记状态并清理该选择，均保留文件。`current` 遇到不可访问、已归档或不存在的项目清理失效选择。清理在原选择行保留空 workspace_id；无行是历史未知，不据此推断显式关闭。`close` 观察到空选择时使用 `expected_empty` 的 insert-only 记录，不能覆盖读写期间并发选中的项目；已观察非空 ID 时按该 ID 条件更新。普通 `current`/单项 Store 读取仍返回 None/空串，批量元数据可区分缺行与空行，不向模型管理工具增加内部字段。关闭不清除 Agent 原始执行绑定：无当前选择的新工具操作仍按 `default_project_location` 回到 Agent 原始根。公开记录省略持久字段 `host_root_path/root_relpath`；当前可用项目公开 working_directory，绑定/resolve 也按其业务回执返回实际目录。

<a id="paths"></a>
## 路径、执行 cwd 与材料边界

[paths.py](paths.py) 统一项目根与相对目标解释；真正的执行授权仍由 provider/工具入口负责。

模型用法与资源模式速查见[当前工作目录契约](../../docs/current_working_directory_contract_v1.md)。新调用使用当前选择，显式任务作用域、已准入工作和分页保留原位置；提示快照不能覆盖后续选择，准入细节见[工具位置专题](../tools/docs/management_and_projects.md#项目位置与准入冻结)。

- 新绑定目录必须为存在的绝对目录，不能落入执行根及保护根；默认保护根含 Python 环境和 Store 数据根。登记后读取根还核对路径身份、目录可用性和链接状态。
- 保护列表由默认值与装配注入决定，校验候选是否位于这些根内，不因项目包含内部受保护子目录就一律拒绝其父根；这不是任意源码/release树或进程系统调用的安全沙箱。目录选择、具体操作权限与命令执行分别核验。
- 相对路径统一 Windows 分隔符，拒绝绝对路径、`..` 和首段盘符；通过 Path 的真实层级比较而非字符串前缀防止越界。显式读目标检查链接，安全子路径检查父链；递归搜索对 junction 的遍历/回环规则见[搜索机制](docs/source_operations.md#search)。
- `alias:project[/suffix]` 使用当前可见 active 项目；managed 项目返回执行根相对路径，host_bound 项目要求 provider 实现 `bind_authorized_mount`。缺挂载能力返回 `host_bound_execution_unavailable`，后缀必须是存在的安全子目录。
- 源码工具可以直接使用执行 provider 已授权解析的 `operation_root`，不必登记项目，scope 可为空；同时给 workspace_id 则 `workspace_and_cwd_conflict`。handler 统一解释 workspace_id、显式 cwd、绝对文件路径和默认执行范围；缺少群成员身份只在真正使用项目台账时影响 scope 构造。
- `output_directory` 不改选择；允许执行根内目录或本 owner 可见的 active 登记根内目录，其余返回 `output_cwd_not_registered`。别名输出先走 provider 实际 cwd，再核对输出授权，避免同一命令的执行目录与产物根不一致。
- 命令 `input_resources` 使用独立暂存目录并与显式 cwd 互斥；`output_globs` 可绑定已授权执行根/项目目录。素材暂存、变化产物登记归执行资源桥，项目写入本身不生成材料句柄。发送由渠道执行。

<a id="contracts"></a>
## 入口和失败契约

工具 `open`、桌宠 HTTP `bind` 都接服务 `bind_existing`，各入口维持自己的动作名。HTTP 层负责鉴权、请求解析和状态码；`ProjectWorkspaceError` 保留 reason/details，由工具、命令、登记/发送和提示上下文消费，不能将目录失败改写为成功或擅自回落到别的根。

项目台账为 `project_workspaces/project_workspace_selections`；任务台账 `task_workspaces` 和材料关注 `workspace_file_states` 各自管理任务及材料。文件读取/写入/补丁共用此服务，命令进程的等待、取消和输出归 execution。源码变更观察仅发布既有动作事实，见[只读差异](docs/source_operations.md#observations)。

<a id="instructions"></a>
## 项目规则快照

`read_project_instructions` 通过安全子路径读取根 `AGENTS.md`，拒绝链接/越界。UTF-8/BOM 解码、CRLF 归一，最多 64 KiB；缺失返回空快照，编码、预算和读取失败不截取部分规则。快照不带时间戳；工作 Agent 开始运行时读取并持久冻结正文，主角色按需读取。子目录规则在操作该目录前另行读取，稳定提示只说明项目范围及优先级。

[自动子目录发现与操作材料方案](../../docs/plans/project_instruction_discovery_design_20261020.md)仍是未实施／未启用提案；旧[后继修复记录](../../docs/archive/project_tool_usability_202610/tool_contract_followup_execution_plan_20261020.md)的C勾选只核接入边界，不表示首次写入拦截、规则自动注入或压缩恢复已经接通。

## 验证入口

按范围使用 `python scripts/run_tests.py tests.<模块>`，隔离配置和数据根。

| 修改范围 | 测试模块 |
| --- | --- |
| 身份/群共享/归属兼容/创建与目录失效 | test_project_workspace、test_owner_private_session |
| Agent 选择与规则冻结 | test_workbench_projects、test_subagent_engine |
| 路径、绝对操作根及位置一致性 | test_project_workspace_boundaries、test_project_location_consistency |
| 搜索/补丁/差异事实 | [源码操作验证表](docs/source_operations.md#validation) |
| HTTP 和桌宠动作 | test_desktop_project_workspace_bridge |
| cwd、资源暂存和产物交接 | test_execution_wiring、test_execution_handler_boundaries、test_workspace_artifact_handoff、test_generated_file_delivery_boundaries、test_file_delivery_paths |
| 开发工具暴露 | test_tool_exposure_development、test_tool_exposure_wire |

测试使用临时数据库和真实临时文件；Windows 链接依赖权限，原生目录选择和桌宠交互需要实机验收。先区分选择、路径、源码、进程和材料问题，再沿对应入口定位。
