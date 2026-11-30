# 跨回合目标开发地图

这里持有跨回合目标的领域状态。模型工具与 UI 注入同一个 `GoalService(store=store)`；共享 MemoryStore 保存目标及修订，进程内续跑资格由 `GoalContinuationService` 单独持有。

## 修改入口

| 要改什么 | 实现与交接 | 验证入口 |
| --- | --- | --- |
| 字段、状态、作用域、修订 | [service.py](service.py) → [store/goals.py](../store/goals.py) | `test_goals`、`test_store` |
| 原队列续跑、停止、恢复资格 | [continuation.py](continuation.py)，见[续跑与恢复](docs/continuation.md) | `test_goal_continuation`、`test_goal_activation_races`、`test_goal_model_recovery` |
| 工作台查看/修改/恢复 | [desktop.py](desktop.py) → [目标 handler](../tools/handlers/goals.py) | `test_goal_continuation_integration` |
| 模型权限与请求投影 | [工具定义](../tools/definitions/goals.py)、[提示](../prompts/context/goals.py) | `test_goal_tool`、`test_goal_managed_invocation`、`test_goal_prompt_snapshot` |
| 唤醒、Job、问题关联 | [initiative](../initiative/service.py)、[Job 受理](../jobs/agent_sessions.py)、[questions](../questions/README.md) | `test_goal_job_correlation`、`test_goal_reference_outlets`、`test_goal_question_references` |

## 持久状态与修订

- 调用方绑定真实 `profile_user_id/session_id/character_pack_id`；profile/session 保留原值，角色非空非法 ID 拒绝。身份、权限和显式恢复授权在调用边界核验。`get/get_revision/list_goals` 严格隔离 scope；`get_current` 按创建顺序返回最近目标，包括终态，供上下文关闭旧任务。领域分页为 1..100。
- `create` 从 active 开始；同 scope 只能有一个 active/paused/blocked 目标，冲突返回现有目标。complete/cancelled 为不可重开终态，可随后创建新目标，旧目标和修订保留。
- `update(goal_id, expected_revision, changes)` 接受 objective/completion_criteria/progress/next_step/blocker/checklist/status。revision 是非 bool 正整数；预读用于业务错误回执，最终比较在 Store 事务内 CAS，旧版本不能覆盖新写入，快照失败整体回滚。
- 省略字段保留；显式空文本清除（objective 必须非空）。`checklist=None`、`[]` 分别表示无清单、空清单；条目是非空 text 与 bool done。全勾选仍需显式完成；进入终态默认清空未提供的 next_step/blocker，显式提供的值作为历史记录。
- 领域常量统一限制文本各 4000、清单 100 项、项文本 1000、目标 ID 80。工具 schema 复用常量，UI/程序写入走相同验证。读参数非法抛 ValueError；写回执含 ok/status/goal/reason，区分 created/updated/conflict/revision_conflict/not_found/terminal/invalid；数据库故障按真实错误传播。
- Store reset 保留目标和修订；历史读取只读取快照。`active` 表示持久业务状态，`armed` 表示本进程执行资格，重启后须重新明确授权，详见[续跑与恢复](docs/continuation.md)。

## 调用与关联边界

- engine 构造同一服务供模型与 UI 使用。QQ 修改依据当前真实 actor 的主人资格，桌面复用可信入口；工具只访问自身 scope。create 初始 changes 与状态动作附带的结果/清单在一次 CAS 修订中提交。
- 提示从 request 自身坐标读取目标，经 `prompt-context:goal:<compaction_gen>:<scope_key>:<seq>` 代际持久通道按需锚定：跨代际仅对未终结目标重锚「状态 + 完整正文」，终态翻篇不重锚；同代际正文变化追加合并完整快照，仅状态变化（如外层暂停/取消/恢复）或同目标转终态仅追加 1 行状态更新，一级工具卡压缩不重塞；读失败显式提示 `goal_state_unavailable`。机制见[目标代际锚定与一级压缩边界](../prompts/docs/request_lifecycle.md#目标代际锚定与一级压缩边界)。
- blocked 用于等待输入或外部条件，关联 initiative 仍可回访；paused 为主动暂停，禁止关联唤醒。两者均撤销当前自动续跑资格；唤醒是否有效由 `goal_binding_reason` 当时读取最新目标，允许 active/blocked。
- Job 在实际受理时捕获自身目标的最小关联，该关联只记录受理时目标，不代表 Job 已推进或完成目标，也不撤销既有任务。[问题](../questions/README.md)的 goal_id 同样只作关联；真实答案、唤醒关联与任务 ID 都不授予额外执行权限。
- 桌面 `GoalDesktopAdapter` 通过真实 WorkbenchScope 与所选 Agent 解析 `memory_coordinates`；共享私人上下文别名和父权限不替代 Agent 自身目标空间。查看不产生模型回合；成功明确 active 修改后 HTTP await `progress`，忙时保持 pending 并进入原队列。
- UI 非 active 操作只停止预先绑定同 goal 的准确 token。首次 create/resume 不把无关正在运行的回合标为目标专属 token；模型自己 pause 自然收尾，旧结果不能撤掉后来的 UI 明确恢复。

## 验证

- `python -B -m unittest tests.test_goals tests.test_store`：临时库重开、坐标隔离、部分更新、无/空清单、分页、终态、并发创建/CAS、历史失败回滚、reset 保留。
- `python -B -m unittest tests.test_goal_tool tests.test_goal_managed_invocation tests.test_goal_prompt_snapshot tests.test_goal_runtime_integration`：真实 Typed 工具与 Jobs/Broker、当前 actor、父子分域、四协议请求前缀、压缩边界、loopback HTTP 原生修改与下一轮读取。
- 队列推进、恢复资格及关联验证见[专题验证](docs/continuation.md#验证)。这些测试使用临时数据与本地模型替身；真实客户端显示和提供商缓存需分别验收。
