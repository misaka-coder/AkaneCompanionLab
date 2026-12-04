# Agent 队列、恢复与到期唤醒

[模块地图](../README.md)给出边界；本篇覆盖 [subagents](../store/subagents.py)、[agent_recovery](../store/agent_recovery.py)、[recovery](../store/recovery.py)和 [due](../due.py)。模型预算/资源释放归 [Agent](../../agent/README.md)，目标资格归 [goals](../../goals/docs/continuation.md)。

## 队头与输入转交

- 协作群发帖采用 `submit(room_post_guard=...)`，不追加邮箱；`create` 在同一 SQLite 写事务核验 Outbox 所有权、投递水位、本作用域队头及最近一次停止/取消，再插入新运行。自然终态的 `control_state` 也可能为 `stopped`，不可据此禁止下一次唤醒。主持人主动请求发言仍走普通单独回合。验证：`tests.test_collaboration_wakes`。

- 同一持久子会话可登记多次运行，各自冻结调用人、授权、模型和回复目标；只调度最早未结束运行，不同 Agent 可并行。claim/claim_next 在 BEGIN IMMEDIATE 内重验 head、control、取消、删除及恢复格式，future/paused head 不能被尾任务越过。pending_job_ids(include_future=True)仅供重挂定时器，不授予执行权。
- pending_subagent_inputs 只返回指定 job 的补充输入；初始输入在子 MemCore 成功落库才标记录。消息 ID 同正文/回复关联幂等，异内容冲突；身份查询无最近50运行窗口，历史按真实任务序号分页。
- 普通答复后 seal_subagent_inputs(defer_pending=True)在一事务内创建普通后继、确认输入并关闭原准入门；核对 attempts/execution_epoch、有效租约、head、停止/撤权。受理水位 admitted_after_sequence 进入 input_queue_sequence，与其他发起者已排队运行统一排序；旧输入沿已保存快照/已知顺序，转交读取当前同会话最新项目绑定。重复封口和事务失败不得产生多份后继。
- 模型服务故障已释放执行的 paused/manual_required 队头收到合规 human 输入时，可在同一受理事务留档旧失败，将所有未消费邮箱交给普通后继；保留真实 next_run 调用人/模型/来源/项目，不继承旧 run 的局部冷却/退避或 Retry-After 下界（新消息立即就绪入队），不复制恢复 episode 或签发目标 grant。用户主动暂停、系统输入、未知格式、仍有 claim、已撤权/取消/删除均不走此路径。handoff_agent_recovery_input 只为已受理同 source_id 做 owner/attempts/revision 精确 CAS 修复，不制造输入。

## 服务恢复事务

- 原 checkpoint_json.agent_model_recovery 保存外层 kind/version1 安全 DTO，引用和固定数值白名单不含 provider client/request、凭据、私有正文或项目路径。validated_agent_recovery 只验证同一 Job 快照，不拼接新行和旧代次；未知格式公开 unsupported，保留查询/停止。
- stage 在 live token/lease/attempts/head/control/scope 事务内保存 staged，Job 仍 running 且持 claim；外层 driver 真实释放资源后才 release，原子写 waiting_service/queued 或 manual_required/paused 并清 claim，不产生完成通知。中间 crash 沿失联规则记 unknown，不能按 retryable=True 重放。
- 恢复 own revision 单调增加，与 checkpoint_version 分开；同事务 merge 输入/进度/交付 siblings。clear 留 cleared tombstone，真实 terminal/control 也递增恢复 revision；cleared 表示无待恢复而非业务成功。execution_epoch 只投影 attempts，recovery_epoch 只计真实失联。
- release 的 artifacts 经原 JSON 校验按 handle 合入 Job.artifacts，不复制到 checkpoint、不表示已发送。用户 pause 使旧 release 失效后，仅外层已确认资源释放、同 live token/attempts/最新 revision 且 manual_reason=user_paused 能释放 staged 为 paused/manual_required，不自动 waiting。
- continue 必须同 owner/attempts/own revision/head/control，稳定 request_id 重放原回执，不新建 run/抢 claim，也不提前 available_at/Retry-After/next_attempt_at。无 claim 人工恢复走此入口；仅 running live claim 的 cooperative pause 在 running_pause=True、精确 CAS、stage waiting_service/cleared 时原地 resume。staged/unknown 不开放；旧接口未带可选 CAS 时保留既有控制语义。
- goal_ref 只保存原 goal_id/revision/generation/actor/coordinates 安全比较值，捕获/验证归目标 owner，不能导出 nonce/grant 或授予执行；goal_authority_changed 只将同 Job 转 paused/manual_required。实际 driver token/run_id/epoch 控制仍由执行方绑定，Store CAS 不替代它。

## 预算、冷却与失联

- recovery_totals 仅累计 [agent_recovery._COUNTERS](../store/agent_recovery.py) 的非负整数：actual_requests、transport_failures、timeout_failures、timeout_followup_requests、format_repairs、compatibility_adjustments。失败 stage 按 logical_request_id 一次计数，成功 probe clear 按独享 budget snapshot/attempts 一次计数，跨 episode 保留，重复/旧代次不增加。actual_requests 是 SDK create 准入数，不是 HTTP 发送证明，零本地准入不补发送/token/cost。
- `_can_defer`复用真实 transient 判定，伪 eligible 的401/quota/unknown不开放。外层 version1 可容纳严格内层 version2 service_cooldown，safe_fields 与 can_defer 独立验证 kind、opaque ref/代次和有限期限，不接受伪 HTTP/partial；due 保留时间下界。零 SDK 准入仍须 closure/资源释放、claim/head/CAS及30分钟门。协议见[共享冷却](../../model_runtime/docs/recovery_and_cancellation.md#共享路线冷却)。
- recover_abandoned_claims 将失联 running 持久记 failed/recovery_state=unknown，仅表示执行结果未知，不证明外部失败。有效 Agent 恢复同事务转 manual_required(host_restart/execution_unknown)，不自动排队；recover 只重调可运行 queued 和 pending 通知。
- 插件 checkpoint 与 Agent 服务恢复各用自己的契约：业务 checkpoint 单调版本，相同版本同内容幂等、异内容冲突；插件显式 adopt_recovery 绑定当前 generation，有活跃 claim 保留轮次，无 claim 的已授权轮次仅一次交接，下一轮须真实失联。

## 到期端口

HostLoopDuePort 绑定原 host asyncio loop，Bot 启动先 bind_loop 再恢复 Jobs。它只用 call_later 唤醒 owner 重查持久状态，不执行模型或占后台执行 lane。每次 fire 复核 wall clock，倒退重挂、最多30秒复查前跳；同 key 替换/取消以 handle identity 隔离，已 pop handle 不构成准入。close 取消自身句柄，callback/锁/TimerHandle 不持久化。

验证重点 `test_agent_job_recovery_store` 的竞争CAS/回滚/真实进程退出窗口、`test_agent_model_recovery_runtime`、`test_subagent_continuation`、`test_host_loop_due`；完整入口见[模块表](../README.md#验证入口)。
