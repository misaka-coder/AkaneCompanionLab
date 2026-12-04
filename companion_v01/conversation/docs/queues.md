# 入站处理、插话租约与停止恢复

返回[共享会话地图](../README.md)。主要实现：[inbox/service](../inbox/service.py)、[admission](../inbox/admission.py)、[settlement](../inbox/settlement.py)、[recovery](../inbox/recovery.py)、[durable](../queues/durable.py)、[workers](../queues/workers.py)、[steering](../queues/steering.py)、[lifecycle](../queues/lifecycle.py)。

<a id="ownership"></a>
## 状态归属与准入

`SessionInboxStore` 独占 inbox 的 SQLite 事实、事务、时钟、schema 升级与行快照。`DurableSessionWorkQueue` 持有来源 handler、批次键/重试让行策略、每会话 worker/wake event、未完成数据库任务与追加输入租约；TurnCoordinator 拥有实际模型回合与安全邮箱。

`enqueue` 以来源事件和指纹幂等登记，冲突返回真实原因。持久化和调度尾段在同一 shield 操作中，由 `_store_tasks` 持有直到完成；取消调用方等待不会遗失成功写入后的唤醒。`schedule=False` 明确保留不调度；关闭 fence 后已落库条目留作下次恢复。`_store_call` 仅对 SQLite 锁错误做有限重试，真实线程退出前一直纳入关闭台账。

群发帖的角色唤醒是可选输入：`enqueue(idle_guard=...)` 在原 inbox 写事务内先处理同事件幂等，再检查协调器中的活跃/等待回合、同队列未完成项和停止水位。实际回合入口 `hold(only_if_idle=True)` 不等待抢先启动的直接回合。主人停止运行或精确取消队列输入会将当前序号记入 `session_auto_wake_stops`，旧帖即使恢复到原队列项也不得越过；有更新的显式输入自然结束后可再次接收新帖。主持通知不是发帖，不走此可选准入。验证：`tests.test_collaboration_wakes`。

<a id="processing"></a>
## 领取、处理与结算

1. 同一会话按 sequence 领取；普通延迟队首仍是顺序屏障，只有来源显式允许的重试工作可以让行。不同会话独立调度。
2. 相邻可合批输入在首次领取冻结 batch_id/成员，重试保留批次，不把新消息吸入旧批次。claim token、claimed_by、attempts 等持久事实用于完整归属核对。
3. worker 将 handler 与续租心跳共同执行；前台保留 claim 在等待回合锁期间也续租。处理模型或外部动作前，真实渠道/Agent 调用 `begin_processing`，成功核验后才产生副作用。
4. 成功结算 committed，普通异常 failed；`RetryableSessionWorkError` 请求按延迟重排并上报错误观察。整批结算先核验全部 claim，已标记处理开始却请求 queued 时转为 `session_turn_outcome_unknown` 失败，防止重做潜在外部动作。
5. worker 退役时清理自身后无 await 地重查 pending，避免“查空—新入队”竞争丢唤醒。直接 claim 提交/回队及精确取消同样唤醒后继。

重启或租约过期只重排尚未开始的 claim；已开始且结果未知者失败，批次身份保持。取消 asyncio 等待不是数据库线程/模型操作未发生的证据。

QQ 没有传入持久队列时使用 [queues/memory.py](../queues/memory.py) 的实际内存 FIFO 消费者，支持相邻同类合批、错误观察和任务调度失败回滚；它不提供数据库恢复。`SessionWorkError` 表达终态原因，`RetryableSessionWorkError` 表达可重试等待，[HostTurnError](../intents.py) 复用该错误层级。

<a id="completions"></a>
## 后台完成事件的有界合批

[job_completions.py](../job_completions.py) 只为具有真实 job/completion/origin 身份的 `host.jobs` 终态计算批次键；比较可信会话引用及其余完整执行／展示上下文，新增授权或路由字段默认形成隔离边界。旧缺 origin 事件不猜测合批，原工具的 accepted/job_id 也不被伪造成迟到的原生调用结果。

`claim_next` 在领取事务内取连续、已就绪且兼容的输入，不增加 debounce 或等待所有任务的轮询；用户输入、其他来源／上下文、未就绪输入均会截断本次收集。队列默认每信封最多32条、65,536字节原始 payload，可由构造参数调整；超大单项完整独占信封，其余尾项留在队列。这不是执行并发、原始任务总量或活跃模型回合结果收集的上限。首次领取即冻结单项或多项的批次身份，重试不按新上限拆分或吸收新事件；已开始处理的未知结果仍遵守上文不重放保护。

每个任务的身份、状态、错误和制品句柄分别保留；未列出的任务状态未知。完成投影经原渠道及 Agent 链处理，生成、通知受理、模型消费与文件发送分别判断，详见[完成与交付](../../jobs/docs/completion_delivery.md)。`test_session_completion_batches`、`test_host_completion_batch` 分别验证持久边界和渠道替身链，不能作为真实 QQ 收件证明；旧测试成绩与部署限制见[2026-09-08 实施记录](../../../docs/archive/tool_latency_202609/host_completion_aggregation_20260908.md)。

<a id="steering"></a>
## 活跃回合追加输入

`offer_steer` 核对输入 claimed、token 与 physical profile/session；协调器按当前 actor/权限和邮箱判定。仅 accepted 后无 await 地登记 keeper，唯一键为 item/claim，绑定精确 coordinator turn token；拒绝走渠道回队，不创建租约 owner。

keeper 读取并续租同一个 claim；已结算或替换的尝试停止续租。turn 退役触发 after-turn listener，未处理输入结算回队，开始后中断的输入沿 settlement 标未知结果；续租异常停止精确 owning token 并失败结算，不能停止后继回合。

[Agent input_recording](../../agent/controls/input_recording.py) 在追加记忆前先以原 claim 调 `begin_processing`；过期 owner 不得先进入记忆/模型再提交失败。[HostTurnRequests](../requests.py) 的 release 回调在回合结束后解除入站关联并交还未消费消息；处理线程退出和交还完成后才传播重复取消。停止准入不取消仍活跃回合的追加租约，关闭/重启空闲判断包含 keeper。

<a id="desktop-inputs"></a>
## 桌宠查询与精确取消

- 查询使用 physical profile/session、`payload.turn_payload.character_pack_id` 和 `desktop_workbench`/`desktop_pet` 来源；共享私人记忆 alias 不扩大到其他物理会话或 QQ 输入。list 只返回 queued/claimed，get 可核对单条终态。
- attempts 是领取次数；`queued && last_error == service_cooldown && processing_started_at == 0` 表示持久冷却。available_at 到期不等于已放行，查询不执行工作。
- `SessionInboxItem.revision` 是包含状态、attempts、updated_at、时间、claim/batch 与处理字段的 opaque CAS 值，既不暴露 token 也不是单调版本。
- `cancel_queued_desktop_input` 在与领取相同的 `BEGIN IMMEDIATE` 内比较 item/scope/status/attempts/revision，仅取消尚未处理且不属于冻结批次的 queued 条目。claimed、终态、旧快照和越界均冲突。
- `active_turn` 在实际 hold 内临时绑定 item/attempt/claim 到私有 coordinator token，退出即清理。claimed 但未绑定或旧 claim 不退回“最新活跃回合”；渠道先核对 inbox，再用精确 token 请求停止并隐藏内部令牌。
- 编辑重发的 `cancel_queued_workbench_inputs` 是独立整 scope 操作，只取消同主人/会话/角色的 queued 工作台旧输入，返回 cancelled 列表与 claimed 数量；不修改执行中结果或 QQ 输入。

<a id="shutdown"></a>
## 关闭与目标续跑观察

`request_shutdown` 停止新准入并唤醒延迟 worker；`close` 等待真实 handler、数据库线程、直接保留 claim 与 `_steer_leases`。超时保留 degraded/未完成事实，Bot 在写入者排空后再释放 Store/MemCore 等依赖。启动恢复在单 owner 阶段执行。

idle 只在 worker 真实退役、直接 claim 结算且原待处理工作为空时通知；error 同时包含重排等待与终态异常。[目标执行服务](../../goals/continuation.py) 按错误类型区分，冷却重排保留 grant/nonce，终态执行/交付/租约失败才撤权。观察端口不运行第二个模型循环。

## 验证入口

- `tests.test_session_inbox`、`tests.test_session_completion_batches`：幂等、领取、顺序、冻结批次、完整结算和恢复。
- `tests.test_session_queue_shutdown`：入队等待取消、重复/失败、停机竞争、真实数据库线程和 claim 排空。
- `tests.test_session_steer_leases`、`tests.test_turn_mainline_contract`：多次租期、陈旧 claim、拒绝、续租异常、append 失败、未消费交还和开始后未知结果。
- `tests.test_desktop_inbox_control`：physical scope、固定时钟 revision、queued→claimed 竞争、冻结批次、旧 token 不停后继及取消后唤醒。
- `tests.test_workbench_branches.WorkbenchBranchTests.test_edit_stops_active_original_route_before_replacement`、`tests.test_turn_coordination`：编辑停止与替换路线、内存队列/模型控制。
