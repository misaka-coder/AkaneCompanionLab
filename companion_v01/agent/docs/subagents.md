# 工作 Agent：身份、持久运行与恢复

[模块地图](../README.md)给出共同回合入口；这里说明工作会话如何接入，而非另建模型循环。[assembly.py](../assembly.py) 将 `EngineSubagentDriver` 注册到进程内 provider，并把 `HostSubagentJobRuntime`、消息服务和渠道发送器接到同一 Jobs/engine。持久队头、邮箱和恢复 CAS 归 [Jobs](../../jobs/docs/agent_recovery.md)，历史与回合归 [MemCore](../../memcore_integration/docs/lifecycle.md#agents)。

首版双向沟通的设计、actor归属修正、QQ选择演进和未验收范围见[10-18—19执行史](../../../docs/archive/subagent_dialogue_20261018/subagent_conversation_unification_execution_plan_v1.md)及[复审](../../../docs/archive/subagent_dialogue_20261018/subagent_conversation_review_v1.md)；其中自动捕获普通final、TaskWork等待答复和首版工具排除不是当前通信要求，以本页及消息服务契约为准。

后继[共同运行基座实施史](../../../docs/archive/agent_runtime_20261019/agent_session_runtime_unification_execution_plan_v1.md)记录A—E本地完成及当时未部署／未实机验收；其中删除旧独立循环文件和桌面尚无发送器的描述不覆盖当前纯恢复策略与已装配的工作台发送端。现行交接及验证仍以以下机制为准。

<a id="identity"></a>
## 身份与权限

[driver.py](../subagents/driver.py) 冻结宿主签发的 `AgentSessionScope`：自身 Agent ID 用于记忆、项目、锁和控制；父坐标保留真实调用人权限、材料授权与渠道目标。集合按 Bot、渠道、父会话、角色共享，不按群友拆分；共享集合不继承创建者权限。稳定 ID 路由，重名返回候选，展示名字不授予权限。

[inputs.py](../subagents/inputs.py) 的 `session_payload` 以本次冻结 `execution_context.client_mode` 判渠道，仅 `qq_text` 构造 QQ 交付上下文。桌面回复坐标不是 QQ 身份，已有冲突 marker 不主动删除以绕过门禁。QQ 的 actor/principal 三字段由本次 metadata 覆盖，缺失写空，不从旧 input_record、memory_metadata 或 reply sender 补齐。主人 causal actor 可以与回复对象不同；缺 actor 的旧任务不能取得管理/设备权限。[policy.py](../subagents/policy.py) 复用 `resolve_qq_actor_relation`，真正授权仍由共同工具/渠道入口核验，不按子身份禁用社交、记忆或会话工具。

`child_identity_prompt` 写宿主名字、Agent ID 和父角色关系，不继承主角色完整人设；人类在工作会话说话默认面向该 Agent。QQ @ 的真实输入保留，但共用 Bot 账号不等于要求转交。

### 新建会话时复制派发前记忆

`spawn_subagent(inherit_context=true)` 仅适用于新会话；默认仍是空上下文。原生工具批次开始前绑定当前开放回合和输入的 MemCore 读边界，包含当时的历史与此前已记录的回合证据，不含本批调用、结果或后来的输入。只有宿主验证签名的独立桌面会话或桌面工作 Agent 支持此选项；QQ、角色 master/master 共享或镜像坐标、服务域、无原生批次凭据等明确拒绝，不能用其他会话或当前最新状态兜底。源库在捕获后改变可能导致保守拒绝。

复制先落独立分支库和幂等收据，再登记会话和投递初始任务。内核保留原生历史，把继承的开放回合标为中止；不执行历史工具，不导入宿主权限、引用授权、消息订阅、项目或模型配置。新任务仍走正常准入。实现见 [dispatch_snapshot](../../memcore_integration/dispatch_snapshot.py)；验证见 `tests.test_subagent_dispatch_snapshot`、`tests.test_subagent_engine.SubagentEngineTests.test_native_snapshot_child_first_sdk_request_is_frozen_before_batch`（真实 SDK 编码、本地模拟传输）。

<a id="routing"></a>
## 冻结模型与共同执行

[model_route.py](../subagents/model_route.py) 支持 inherit/shared_service/independent；受理与执行核对 mode/fingerprint、原生工具能力，失败明确结束，不回退父模型。独立 client 按 owner scope 与实际服务配置缓存，通过原 runtime 注册共享冷却；`freeze_subagent_llm` 捕获设置与客户端引用，指标/错误锁独立，不修改父模型推理配置。未改路线的 owner 交接沿模型运行时保留健康状态，真实路线变化仍撤销旧目标，见[目标与重载](../../model_runtime/README.md#模型目标与重载)。

逐 Agent 模型偏好由 Jobs 独立偏好记录按 owner/角色/渠道/Agent 保存；空值表示继承，不复制默认。`AgentMessageService` 在真实输入准入时读取偏好，`model_override` 只替换有效服务中的 model id；inherit 的明确选择固定主 chat 服务，与工作台候选来源一致，未选时仍保留父 target 的原继承行为。空会话创建不读偏好或调用模型，创建带任务、续接、人类消息与 Agent 来信均经同一消息准入。忙时 steer 不改当前 Job 模型；若未消费输入被移交后继，使用其准入时 `next_run` 快照，不在执行时读取后来偏好。

driver 在三个 mode 都以 `frozen_model=request.model` 恢复当次模型，保留原 `model_role`（含历史 vision）；不读当前偏好、不修改共享 bundle。更改默认模型本身不把已排队/运行的选择换掉，服务、mode 或不可证身份变化仍被 fingerprint/路线引用校验拒绝。

驱动绑定自身 namespace、处理孤立回合后，在 `(agent_id, agent_id)` 的 coordinator hold 内进入 engine `_process_turn_stream_inner`。prepare/generation/tools/control/completion/finalize 共用原主线；工作 Agent 不持有整轮插件租约，具体插件调用仍走执行端准入。`observation_scope` 显式替换父 sink，即使本轮没有桌面观察器也不让工具结果流入父窗口。桌面协作群显式唤醒使用独立 Job，不 steer 进已有请求；只有宿主绑定的房间唤醒回合会把自然 final 幂等记在本工作会话的[书桌展示记录](../../channels/desktop/workbench/CONTRACT.md)，不因 silent 自动转投角色或群聊。

[contracts.py](../subagents/contracts.py) 区分请求、能力与 `SubagentRunResult`；[providers.py](../subagents/providers.py) 验证真实 child ID/终态，保留完整 `reply_text`，公开 summary 有界。静默成功合法，不补正文；错误身份、未知状态不能规范化为成功。宿主恢复回调只在本轮内存存在，不把 client、PreparedTurn 或回调写入请求持久载荷。

<a id="jobs"></a>
## 队头、受理与控制

[HostSubagentJobRuntime](../subagents/jobs.py) 的 `register` 仅幂等登记空会话，不调用模型或要求项目；首次真实输入才调度。`submit` 的短锁覆盖读队头与输入/后继受理，不跨模型和工具执行：

- 同发起者或可信主人可补充当前最早未结束运行，其他 actor 排入后继；新运行重算本次真实授权。消息 ID 对正文、回复关联等不一致时返回冲突。
- `only_if_idle=True` 在相同锁内先恢复原幂等回执，再检查 head；busy/unknown 不追加邮箱也不新建唤醒。`input_is_waiting` 只查精确已受理 Job，缺失/终态不等待，未知或读失败保守等待，不调度新队头。
- 每 Bot 的 `subagents` lane 支持跨 Agent 并发，同一 Agent 仍按 head 串行。`BACKGROUND_SUBAGENT_WORKERS=0` 不设宿主数量上限，正数使超额任务排队，负数拒绝；重建 runner 生效。普通工具队列不因此改变，见[后台 lane](../../docs/runtime_lifecycle.md#lanes)。
- `_run` 领取、续租使用原 Store 与 `JobClaimLease`；丢 token/lease 不重新执行。provider 真实结果由 `_settle` 写终态，再 `_publish` 通知；调度失败保留原因并继续后续队头，进程内 `_scheduled` 不是持久真相。
- 产品控制携带原 job/run 与 `execution_epoch`、可选 revision；driver 只在真实 hold 内登记 `(agent_id, run_id, epoch)→token` 并 finally 移除。过期控制返回 not_running，不命中后继。无坐标控制只保留旧两参入口兼容。pause/stop 撤销准确当前 head 的目标续跑，旧终态控制不撤销后继；真实结算/释放/schedule_next 后才通知目标服务空闲。
- 删除先核验 owner/actor，再经 Store 确认任务停止、实际接收方报告已结算，之后独立删除 MemCore；失败保留可重试删除来源。人类交付失败不能冒充已结算，静默成功按 not_requested；历史主模型消费回执仍可用于旧报告结算。
- 归档/恢复独立于删除：`set_archived` 只改同父 owner/角色/渠道下的工作台显示偏好，桌面当前集合可修改，QQ 仍需真实任务发起者或主人。归档不要求停止/消费报告，也不更改执行状态；名称解析始终包含归档以保持唯一性，`session` 返回 `archived`，历史与后续通信仍可用。工具批量入口见[管理与项目](../../tools/docs/management_and_projects.md)。

新请求只接受 delegation/dialogue。历史 activity Job 在 provider 前明确结束为退役失败，保留载荷/轨迹；晚到工具结果只记原活动域，不重新唤起活动 Agent。当前活动走[角色原会话](../../activities/README.md)。

<a id="inputs"></a>
## 输入、邮箱与显式通信

`input_payload` 保留人类作者、时间、@、引用、转发和材料；Agent 来信写 `event.agent.message` 外部事件，不冒充本 Agent 的 assistant。旧任务无 input_record 时使用原正文。`collect_session_inputs` 仅消费本 run；真正写入 MemCore 成功后 acknowledge，隐藏恢复中的新主人消息也持久记录，不因宿主 wake 是 transient 丢弃。

房间唤醒使用独立的主输入；[session_payload](../subagents/inputs.py) 只从 `host.collaboration` 的匹配唤醒凭据和本次 run 生成内存路由对象。普通输入、补充邮箱、历史文字和 JSON 同名字段均不能绑定 `agent_room(post)` 的默认目标。

可信 `host.jobs` 单任务通知只有在 message_id/completion_event_id、父 owner/角色/渠道、原 Agent 全匹配且已消费或已取消时才直接确认出队。人类输入、未消费结果和其他 scope 不跳过；只清重复通知/过期目标唤醒不表示需要再调用模型。有效定时唤醒在消费前重核规则/目标，沿原允许沉默的 prompt scope。

普通答复终局 `seal_session_inputs(defer_pending=True)` 先清重复通知，再由 Store 以 execution_epoch、live lease、队头和撤权状态原子封口，将剩余输入与其授权/模型/回复/项目快照交给后继普通运行。详见[队头与输入转交](../../jobs/docs/agent_recovery.md#队头与输入转交)。已释放的服务故障 manual_required 不阻塞合规人类输入：同发起者或主人可在原事务将旧失败留档并创建后继；系统结果、用户主动暂停与未释放执行不适用。新输入不重投原 task、不 rearm 旧目标，并保留 Retry-After 下界。

内部通信只通过[AgentMessageService](../../conversation/docs/agent_messages.md)：send 受理不等待答复，reply_to 可使迟到显式答复进入原持久会话的新运行。普通 final 只走本会话绑定的人类出口，不自动汇报父模型；artifact_handles 交给 Agent，send_file 才交人类渠道。memory_only 双向只入历史、不唤醒、不伪造已读。显式 finish_turn 成功且同批无必读结果时走共同工具终局；失败继续主线，普通空响应不能冒充主动静默。

<a id="projects"></a>
## 当次项目与后续绑定

`bind_project` 在原调度锁内默认拒绝忙碌改绑，显式 defer 写 next_project_binding；submit 先尝试补充当前运行，仅创建后继才应用下一目录。`_request_from_job` 恢复读取该 Job 当次绑定，显式空目录不回退旧 payload。新委派继承发起轮冻结目录，已有会话保留自身目录。

driver 在模型请求前读取根 AGENTS.md 并写原 Job 规则快照，恢复复用原文。规则仅一次进入固定 system 项目区，不写普通历史；工具续调/压缩后复用同一 config，读取失败在请求前结束。identity_prompt/project_prompt 与 legacy system_prompt 分开，提示环境按配置消费，不靠删词拆旧提示；主角色只有按需读规则的提醒。归属见[项目规则](../../project_workspaces/README.md#instructions)。

<a id="recovery"></a>
## 服务故障恢复：stage 不等于等待

[recovery.py](../subagents/recovery.py) 只做 handoff/episode 纯策略与进程内路线引用，不创建队列或模型循环。generation 的 `_model_recovery` 是安全失败/预算事实，不证明已排队。实际顺序由 [finalization](../turns/finalization.py)、driver、jobs 与 [Store 恢复事务](../../jobs/docs/agent_recovery.md#服务恢复事务)共同保证：

1. 在旧 MemCore turn 仍 open 时 stage 安全 anchors/预算事实，Job 保持 running/live claim。只有 `ok=True` 且严格正整数 stage_revision 才抑制失败 final、保留邮箱；stage 失败按原失败结算。
2. finalization 必须核验 abort 回执为同一 turn 的 aborted/already_aborted；driver 只有共同 guard/coordinator/execution 等 owning scopes 正常退出后才置 `recovery_resources_released=True`。工作 Agent 不新增整轮插件 scope；现有执行 scope 的清理失败也不能当成功释放。stage 后异常/取消保留证据但不放行；未创建资源的 recovery_blocked 可明确返回 released。
3. runtime 排空真实续租线程，再由 Store 重验 token/lease/attempts/head/revision/control，才转 queued/waiting_service 或 paused/manual_required。不发完成通知；staged/run_end.recovery_staged 不是等待状态，中间 crash/未知关闭沿原失联 unknown，不自动重跑整任务。
4. 到期交原 HostLoopDuePort，不占 lane sleep；worker claim 前重核，hold/准备后共同首 generation 再核 episode/时钟/Goal/项目/实际路线。lane 排队不延长资格，最终门是协作检查，不宣称强停原子保证。

恢复保持同一 Job、root input source、工具和交付事实，新开引用原 source 的 hidden host turn，不重投 task/artifacts、不重开 closed turn。bind/prepare 前先验证 namespace 与 root/last turn 终态/隐藏引用；失败转人工，不调用模型。普通新输入首次遇故障时，历史 Goal 未 armed 只影响之后自动恢复，仍 stage/释放/CAS 转 manual，不把本次普通运行取消；真实 stop 与 claim/lease 失效始终有效。

自动 episode 为 30 分钟，持久 probe 单 send，延迟 60/120/240/300 秒后保持 300；Retry-After 是下界，不裁短到窗口内。时钟倒退、过窗、等待超过余窗或资格不可证转人工。实际 continue 用原 Job + 稳定 request_id/CAS 确认当前配置，过窗只给有限单 probe，不 rearm 被撤销目标；重试仍遵守服务期限。成功 probe 清 episode 后回正常预算，不再以旧 goal_ref 否决正常目标更新；新故障捕获当前资格，未清 episode 保留原资格。被准入拒绝的 hidden turn 保留旧 handoff/计数，仅更新 anchor，不虚增服务失败。

`RouteReferenceRegistry` 用实际 client 与冻结参数做私有比较，生成 opaque ref；凭据不输出/hash/持久化。重启不凭同名模型猜旧路线，需真实人工 continue。人工 continue 是“偏好只影响新运行”的显式例外：确认时按该 Agent 当前偏好和有效服务捕获路线，driver 使用确认时 model/role，并重新核验当前服务及参数；后到偏好不能悄悄替换确认选择。注册表仅在进程内另保存 model/推理/安全路线 metadata 快照，人工探针再次失败时，后续自动探针沿 checkpoint 的已知 route_ref 复用该快照。旧 Job payload 不被改写；重启丢失引用仍要求人工确认。`confirm_current_route` 不跳过实际 client/参数身份校验，也不恢复撤销的目标资格。

计数各有来源：execution_epoch=HostJob.attempts（claim 次数），recovery_epoch 是失联代次；[RequestBudget](../../model_runtime/retry.py) 的 actual_requests 统计单次逻辑请求的 SDK create 准入，[recovery.py](../subagents/recovery.py) 的 COUNTERS 将其累加到 episode，[jobs.py](../subagents/jobs.py) 的 recovery_snapshot 再以 actual_attempts 展示该 episode.actual_requests。准入不保证 HTTP 已发送。[Store](../../jobs/store/agent_recovery.py) 的 recovery_totals 只跨 episode 累计恢复相关的固定预算字段，不是整任务 token/cost 或完整网络请求总量。短期逻辑请求 120 秒预算与持久 30 分钟 episode 分开。handoff v2 只扩展严格验证的 service_cooldown 事实，outer checkpoint 仍 v1，零 SDK 准入不补成传输失败。

恢复观察仅在真实 release/manual/clear/terminal 后按持久 revision 投影；回调失败不改变执行。工作台快照/迟到隔离见[恢复与控制](../../channels/desktop/docs/workbench.md#恢复与控制)。

<a id="delivery"></a>
## 结果与文件意图

driver 从本轮实时及终局 tool_events 只收 `send_to_user is True` 的 file_ready/generated_file_ready，按精确 `(handle, delivery_mode)` 去重；同文件不同 file/voice/both 意图分别保留。登记/artifacts 不授权发送，发布异常不抹掉显式意图。只有成功且未取消/撤权运行把它放入 result.deliveries，经原 Job 交终局渠道；provider 不验证文件归属、不制造送达状态。实际 success/failed/unknown、流快照与补发见[完成交付](completions.md#delivery)。

<a id="preferences"></a>
## 工具展示与表达

[preferences.py](../subagents/preferences.py) 共享 Bot 工作提示和 `tools/exposure/initial` 初始清单，不提供逐子配置。只在父授权、execution_allowlist 与真实 handler 内补齐裸旧选择，已解析 on_demand/catalog_only 不重新提升；父常驻不降级，复制绑定并同步 native_declared，不改父选择。ToolContext 随后按 Agent 自身 memory 坐标应用覆盖；schema 发布仍归共同首基线/压缩代际/profile revision，常驻不授予安装/执行权限。

QQ 角色与工作 Agent 共用短句、自然标点和成对引用指导；工作 Agent 不输出角色 JSON。QQ 出口清标题/强调，不改内部显式消息、代码和原始结果；长报告建议文件而非宿主强制转换。legacy builder 的通信指导与新环境按可调用能力选择的指导分属原提示路径，具体 finish_turn/memory_only/寻址参数只由工具契约说明。目标和经历笔记属于自身 namespace，授权仍取真实父 actor；笔记在共同 MemCore 结算后发布，不在调用时追加本轮正文。

## 验证入口

- 身份/权限/隔离：[test_agent_message_authority](../../../tests/test_agent_message_authority.py)、[test_subagent_channel_permissions](../../../tests/test_subagent_channel_permissions.py)、[test_agent_session_scope](../../../tests/test_agent_session_scope.py)、[test_subagent_shared_conversation](../../../tests/test_subagent_shared_conversation.py)、[test_subagent_engine](../../../tests/test_subagent_engine.py)。
- 队头/输入/删除/并发：[test_host_subagent_jobs](../../../tests/test_host_subagent_jobs.py)、[test_subagent_management](../../../tests/test_subagent_management.py)、[test_subagent_continuation](../../../tests/test_subagent_continuation.py)、[test_subagent_concurrency](../../../tests/test_subagent_concurrency.py)、[test_initiative_agent_handoff](../../../tests/test_initiative_agent_handoff.py)。
- 恢复：[test_subagent_recovery_driver](../../../tests/test_subagent_recovery_driver.py) 断言 stage 先于 abort、任一 owning scope 失败都不释放、取消后不放行；[test_agent_model_recovery_runtime](../../../tests/test_agent_model_recovery_runtime.py) 覆盖普通首故障无 grant 转人工、新人类输入不 rearm、hold 后过窗/改路线零模型准入；[test_agent_job_recovery_store](../../../tests/test_agent_job_recovery_store.py) 与 [test_host_loop_due](../../../tests/test_host_loop_due.py) 核验 CAS/到期端口。
- 模型偏好：[test_subagent_model_preferences_runtime](../../../tests/test_subagent_model_preferences_runtime.py) 覆盖三模式冻结、inherit chat/历史 vision、共享 bundle 不变和服务身份拒绝；`test_agent_messages` 覆盖准入/steer/清空继承，`test_agent_model_recovery_runtime` 覆盖确认后编辑偏好、再次失败后自动恢复及重启人工确认。
- 项目/展示/文件：[test_workbench_projects](../../../tests/test_workbench_projects.py)、[test_subagent_policy](../../../tests/test_subagent_policy.py)、[test_tool_initial_presentation](../../../tests/test_tool_initial_presentation.py)、[test_subagent_file_delivery_intent](../../../tests/test_subagent_file_delivery_intent.py)。隔离传输测试不代替真实 QQ、桌面或生产模型遵循提示的验收。
