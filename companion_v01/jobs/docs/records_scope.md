# 任务记录、作用域与观察

[模块地图](../README.md)说明唯一 Store；本篇涉及 [agent_sessions](../agent_sessions.py)、[subagents](../store/subagents.py)、[agent_views](../store/agent_views.py)、[references](../store/references.py)、[activities](../store/activities.py)及 [observations](../observations.py)。

## 书桌自定义提示

[custom_prompts](../store/custom_prompts.py) 在现有 Bot 的 HostJobStore 中保存小型、有数量/文本上限的有序集合。模板与启用集合在不同键内；启用键含物理父 owner、角色、渠道、Agent ID。一次 `BEGIN IMMEDIATE` 读取并校验集合修订、修改项、提交下一个修订；删除最后一项仍保留空集合与 revision，不能用过期的初始 revision 重放。模板变更不写会话，应用是独立副本，不创建 Job 或模型输入。

`custom_prompt_active` 只投影实际 memory namespace 的 `compaction_generation`：未勾选的项仅在应用/修改时的代际有效，勾选项可跨入后续代际，较新项不倒灌旧代际。读取不拿写锁或追加 Jobs 事件；下一次会话写入顺带清除过期项。此代际不是工具卡压缩、时间戳、运行次数或投影序号。HTTP 从同一角色私人记忆映射或 Agent 自己的 namespace 读已提交代际，不能核验时返回 503 而非猜零。模型侧以 `custom_prompt_scope_used` 点查是否曾启用，已全部结束的会话依然可完成撤销对账。验证：[test_workbench_custom_prompts](../../../tests/test_workbench_custom_prompts.py)。

## 作用域与目标关联

- 工具/命令准入以 session_payload/control_coordinates 保存真实父 owner、角色、渠道、Agent、调用 actor 与原回合 token；完成恢复核对持久 AgentSessionScope，不读取后来 QQ 选择。invocation_key/执行 owner 按稳定 Agent ID 分区，防同父会话同调用 ID串结果。停止须 Agent ID 和原回合 token 同时匹配，其他 Agent 不受影响。
- goal_ref 由注入的 GoalService 和实际 ToolExecutionContext.memory_coordinates 捕获准入时未终态目标 ID/revision/status，relation=current_goal_at_admission 仅是上下文关联，不是新任务意图、权限、模型消费或交付证据；不因目标完成取消独立 Job。工作 Agent 用自身坐标，不借父目标；幂等重放保留首次关联，读取失败记 unavailable，模型 request_context 同名字段不能伪造关联。
- 历史 Agent scope 读取仅丢弃 activity_read_only/activity_duration_seconds/activity_timing_key/initiative_decision_id，保留 activity_kind 供迟到结果归档；原载荷不改写，未知字段或 owner/角色不符仍拒绝。历史活动结果只在原域记事实，不续起模型或冒充消费。

## 会话、项目与删除

- 空命名会话用 subagent_session 登记，身份/项目/删除查询包含它；运行历史、输入、提问和队头仍只统计 subagent，登记不会制造模型历史。普通列表按父会话/角色/渠道共享，排除 origin=activity/可信 activity_kind 历史活动；具体执行输入仍隔离到 job。
- 消息来源/回复关联/材料保存在原 checkpoint，reply_to 寻址与授权归[AgentMessageService](../../conversation/docs/agent_messages.md)，已结束运行的答复可进入同一 Agent 新运行。初始输入落库、去重、队头与封口转交见[队列专题](agent_recovery.md#队头与输入转交)。
- 公开进度只保留最近40条简单事实；agent_reply_delivery 独立保存，不随进度滚动丢失、不覆盖 inputs 或报告去向。删除先检查全部运行停止，再按实际接收方核验报告：历史主模型消费、渠道交付完成或有意 not_requested 可结算，否则拒绝并保留原因。桌面工作会话进入 `begin_subagent_deletion` 的 `deleting` fence 时，在同写事务内调用 [close_subagent_memberships_in_tx](../../collaboration/lifecycle.py) 关闭该会话全部活跃协作房间区间、写入 `member_left`、取消未完成 wakes（级联串行后继）并在房主离开时优先移交 `human` 或归档空群；归档（`agent_view_preferences`）不移除房间成员。验证 `test_collaboration_artifacts_and_lifecycle`。
- 当次项目规则快照和 next_project_binding 在原 checkpoint。忙碌切换只保存后续绑定，新运行再应用；普通重绑定检查所有未结束运行，取消较新后继不能隐藏活跃前继。恢复读取当次已存目录/规则，普通输入转交保留最新项目选择。书桌状态与 diff 按已核对的父会话/角色/渠道用已有索引读取最新绑定的一行，不加载运行历史；同一投影规则用于侧栏头记录。验证 `test_workbench_projects`、`test_jobs_store_lookup_indexes`。
- [agent_models](../store/agent_models.py) 在同库保存独立工作会话模型偏好：完整父 owner/角色/渠道/Agent 复合键，`model_override` 只保存显式ID，清除保留空row和递增revision。读取缺失为默认继承/修订0；BEGIN IMMEDIATE + expected_revision拒绝旧表单覆盖。调用方必须先核实Agent身份，不由表创建Agent；运行准入把有效路线冻结到原任务，偏好不是当前运行事实，也不是供应商密钥存储。

## 展示与观察

- 书桌工作会话的高频 `model_delta` 不逐片加载完整 Job。Store 在写展示事件的同一事务以 Job ID、父 owner 与 `attempts` 核对当前执行代；过期或跨 owner 增量不写入。角色会话没有子 Job，不使用此检查。验证 `test_workbench_sessions.AgentViewStoreTests`。

- observations 用 ContextVar 隔离真实执行事实接收方，sink失败记录日志而不改变动作；它不控制取消、重试或执行状态。模型短退避/请求增量/用量、源码成功差异由真实生产方发布，不从当前表单猜旧运行模型，不混写子任务到父任务。
- agent_views 保存显示名/归档、来源去重观察及独立正文；名称投影覆盖只读会话快照，不重写旧 payload。相同事件键异正文冲突，列表不加载全文，按 owner/角色/渠道/Agent过滤。
- `list_subagents` 默认隐藏已归档，SQL 在 LIMIT/cursor 选页前按同 scope 的归档偏好过滤，包含归档需 `include_archived=True`。工作台全集（归档分组）与名称解析（含重名判定）显式包含归档。执行节律用 Jobs 的 `has_running_subagent` 检查同父会话、角色、渠道的排队/运行会话头，包含归档、排除自身、活动及删除中/已删除会话，不读取展示分页。归档只是展示状态，不停止运行、不消费报告、不影响稳定 ID 读取或后续输入。工具 archive/restore 与工作台使用同一 `agent_view_preferences`，恢复不创建新 Agent 或调用模型。工作台首次查看写入查看登记；已登记且无偏好变更的轮询只读，不获取 SQLite 写锁。验证 `test_subagent_archiving`、`test_workbench_sessions`、`test_execution_rhythm`、`test_jobs_store_lookup_indexes`。
- latest/before 向早页选择但返回升序，after 向新页；through 为包含上界，has_more仅当前方向剩余，观察游标不混入 Store历史序号。input.data.initial_input 只读派生：角色依据 inbox，工作 Agent 批查同页同scope原Job、比较冻结payload/message_id，缺证据false，不猜首个人类追加、不回写旧数据。
- 用量按已保存的实际请求汇总，与显示分页无关，不从全局指标相减，不把独立压缩 fork 当聊天，缓存未知不作0。

## 持久短名与活动来源

- references 通过 `(scope,kind,target)` 只读查询不变的已有编号；仅 miss 才在同库 `BEGIN IMMEDIATE` 内重新核对并分配单调编号。映射不删除/复用，非法或跨 scope 查不到返回 None。cmd/task/page、goal/question 及 memory/source/match 只是定位，原对象身份/权限/修订/读取凭条仍由其 owner 核验。验证 `test_tool_references` 的真实 WAL 竞争与并发分配。
- copy_memory_references 仅在 MemCore 原生继承保留source ID时复制mem/memory/source映射；幂等、冲突整体回滚，不复制分页签名/执行任务或扩大权限。
- activities 同库保存主人/角色/平台唯一绑定、通知游标和decision_id。新绑定agent_id为空，历史ID/轨迹/任务仍可查询停止；配置保存read_only/wrap_up_after_minutes，旧max_duration_minutes按原值读为软提醒。
- 通知正文归插件，程序来源可靠保存再交原会话；来源与决定ID同事务结合平台unread、来源ID和账号绑定去重。pending/成功决定不重复，failed/superseded/lost可重交，旧成功Jobs来源保持消费；旧job_id仅代表历史交接，不将队列item_id冒充Job。成功交接不等于公开回复，空/失败/取消据实结算。机制见[活动地图](../../activities/README.md#通知来源与结算)。

验证重点 `test_agent_session_scope`、`test_goal_job_correlation`、`test_agent_messages`、`test_subagent_shared_conversation`、`test_qq_agent_text_stream`、`test_workbench_sessions/resources/feedback`、`test_tool_references` 和 `test_initiative_activities`；完整模块名见[验证表](../README.md#验证入口)。
