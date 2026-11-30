# 后台完成：采集、模型消费与渠道交付

持久任务、终态和回执由 [Jobs](../../jobs/docs/completion_delivery.md) 管理，本目录只衔接活跃回合、实际请求和普通渠道队列。**受理/入队、结果进入请求、有效响应确认消费、文件可用、实际发送是不同事实**；任一阶段都不能替后续阶段制造成功。共同循环入口见[模块地图](../README.md)。

<a id="tracking"></a>
## 活跃引用与寿命

[tracking.py](../completions/tracking.py) 的 `HostCompletionWork` 以 owner/角色/渠道/turn 注册唯一活跃 work，同时保存稳定 Agent ID；工作 Agent owner 是父坐标，但消费 turn 是自身 MemCore。`request_work` 只接受唯一匹配，不跨渠道猜目标。`hold` 必须按原 scope 找到 work、仍需模型且未消费，并以 notify 实际成功为准。

`TurnCompletionWork.track` 登记引用，notify 标 ready，query 标 queried，collect 形成 offered，都不是模型消费或人类送达。内部 [TaskWork](controls.md#work) 等真实就绪事实；每批最多 16 项/128 KiB，不扫描整库。读取前从 Store 核对 completion_event_id；已消费/撤权/取消则 discard 同时清 ready/offered/queried/request_jobs/呈现引用，不能留下 close 后复投的在途结果。

`commit` 只在共同 model_round 收到有效且非瞬时失败响应后调用，再检查本轮取消，通过 Store 原子 consume_model_completions 保存当前请求证据并清引用；落库失败抛明确信息。`HostCompletionWork.close` 释放登记，把未消费且 completion pending 的原 Job 交发布器，不 join/取消正常后台任务。普通最终回复不关闭其执行寿命。

<a id="collection"></a>
## 安全边界采集

[collection.py](../completions/collection.py) 的 `begin_turn_work` 为真实回合建立引用，推测语音候选不建；实际冻结模型决定是否 request-bound。`collect_agent_messages` 在请求边界收已受理输入，不建立“必须答复”任务：主会话只收同 actor、跳过队列当前输入，成功写历史后才记 in_history；工作会话走[本 run 邮箱](subagents.md#inputs)。

`seed_idle_completion_results` 用可信 `_host_completion_job_ids` 重读 Jobs，核验 owner/角色/渠道/Agent、终态、required followup、无 task_scope、未消费且未撤权/取消。活跃 collect 与 idle seed 共用 `_append_completion_evidence` 写终态事件、媒体、工具历史投影；只有成功投影后登记引用/排除源 ID，持久或图片投影失败不跳过并假记已读。

展示来源为 `completion_event_id:boundary:turn_id`，不替换 Job 唯一完成身份。严格解析同时支持旧 `completion_event_id:boundary`；精确 namespace/turn/完整载荷的窄幂等写允许同回合重入，失败后新回合有新展示身份。已持久但投影失败可重试；历史展示来自前一 turn 也合法，不要求来源后缀等于当前消费 turn。

<a id="evidence"></a>
## 实际请求证据

[engine_services/tool_execution.py](../../engine_services/tool_execution.py) 选定同一实际 model_client，先建 MemCore binding，再显式组合 [request_observation.py](../completions/request_observation.py)，不靠 engine MRO。普通每次尝试先 `observe_request([])` 清旧候选，必要 binding 成功才登记本次精确输入；失败/拒绝/异常不能沿用上次候选，重试 replace 而非 union。独立与复用前缀的内部摘要请求不经过此观察链，不能替换主请求候选或提交消费。

[request_receipts.py](../completions/request_receipts.py) 从最终 provider history_messages 校验完整 OpenAI/Anthropic 原生调用—结果配对、真实 source-owned 描述符、owner/角色/渠道/Agent 和未消费终态：

- direct managed 结果按 Agent 分区的 invocation key 定位，完整结果须等于持久终态呈现；accepted/running 页即使后来任务结束也不能消费。capability_invoke 保留外层完整配对后解析真实 capability 与参数。
- read_task_output 通过已授权短引用/旧 ID 定位，校验 producer 所属引用与终态头。Shell 的新 JSON 与旧 producer 终态标记保留兼容，running 页、仅含 ID 或任意正文提及不算证据。
- completion boundary 必须是 source-owned 完整文本真实出现在 user 输入，且 completion_event_id 匹配；新增 event fields、同名字符串或展示过不能替代。历史高水位裁切按 surviving suffix 对齐 source groups。
- transient/窄恢复允许已授权内存工具历史，但只确认本轮 queried/offered 的 live 引用，不能借此恢复任意历史 Job。task_scope 的静默任务由原任务消费，不转角色。

观察器只登记候选，成功响应才由 tracking.commit 持久确认；解析拒绝、取消或重试成功但省略原结果都不消费。生产 LLMRuntime/冻结副本支持 observer；无能力的历史客户端保留 offered/queried 弱模式，不能声称 provider wire 证明。独立 jobs/processes.observe_query 在无 completion_work 时仍有旧终态观察消费接口，不属于本请求证据链。渠道 `model_status=completed` 只是模型处理阶段，不能替代逐 Job model_consumed_by。

<a id="continuation"></a>
## 空闲续接、批次与撤权

[continuation.py](../completions/continuation.py) 在取得真实回合作用域后 `prepare_completion_turn`，从冻结 inbox 批次恢复 Job；模型 required 和 direct 产物分开。所有 required 未消费 Job（不只 managed）提供可信 ID 给 collection。managed 正文覆盖后仍在 extra_context 保留原回合关联与“只补新增事实、更正、失败或剩余交付”的本轮指引；不复制另一份未经核验的原答复，不用模糊相似度丢结果。无新增时 QQ 角色可显式空 speech，模型是否遵循仍需真实验收。

`completion_turn_payload` 只合并相同 completion_batch_key 与已冻结 batch_id，保留逐项成功/失败/取消和原事件；未列任务状态未知，不能由本批推断整项请求完成。全部已消费/无需模型时准备静默帧，不重开模型。超 128 KiB 且非 producer_bounded 的结果经 [presentation.py](../completions/presentation.py) 复用现有投影与生成文件回读，不复制整份材料；材料仍按原 owner/私有 scope 建立。

`CompletionTurn._current/model_scope_revoked` 在真实执行和取消检查重读 Job 及完成身份，入队不是执行授权。`direct_jobs/direct_events/allows_file_target(job_ids=...)` 允许按准确来源 Job 缩窄文件检查；发送前由 job_delivery_events 核验完整取消/撤送规则，不能因同批别的 Job 拥有同 generated_id 绕过当前来源撤权。桌面 [routes/think.py](../../routes/think.py) 可先发 direct 文件，再 `processing(model_only=True)` 只记模型 Job，保留早期 direct 回执；[QQ queue](../../channels/qq/turns/queue.py) 保持原默认流程。processing/渠道模型完成均不代写消费。

<a id="dispatch"></a>
## 完成路由与晚到结果

[dispatch.py](../completions/dispatch.py) 由 Bot lifecycle 完成端口调用，先重读原 Job、核对 completion_event_id；cancel_requested 返回 suppressed，不新增历史/发送/唤醒，不撤销此前真实副作用。已消费则早返回。

- 原工具 Job 有 agent_session 时，用保存的稳定 Agent ID 恢复目标，不看 QQ 当前选择。required 通过同一 AgentMessageService 以可信 host.jobs 通知进入活跃邮箱或后继运行，受理不算已读；无需模型/撤权只沿原时间线策略记录，显式产物仍经绑定人类端口。
- 普通工作运行终态由 `_deliver_direct_agent_reply` 走自己的 reply_delivery；缺目标/发送器明确失败，不自动唤醒父模型。内部汇报另用显式 agent_message。
- 角色 required 完成进入既有 conversation/job_completions 普通队列；无需模型按原 timeline/direct 规则处理。历史独立活动的晚到结果只记原域，不恢复活动模型、不伪造消费。

<a id="delivery"></a>
## 渠道发送、流快照与恢复展示

`publish_subagent_progress` 由 driver 按共享生成器顺序立即发布句段，不等工具阶段/最终完成。驱动文件意图见[工作结果](subagents.md#delivery)。纯 speech_chunk/speech_unit_text/voice_segment/voice_unit_end 在读 Job 前 ignored，不逐 token 改 checkpoint，也不产生送达成功；桌面文字合批由请求观察器负责，声音单元沿共同渠道路径。

可交付句段、阶段、工具可见动作回执、停止、final 和显式文件先核 epoch、保存有界公开进度，再调用 `AgentReplySenders`；旧执行事件在记录前及记录后重读均检查，duplicate 不再发送。事件 epoch 默认兼容首次执行，恢复必须匹配 HostJob.attempts。首次 progress/展示身份保留 legacy；恢复使用 recovery-v2 与渠道 v2:attempts，execution_epoch 是 claim 次数，不是 HTTP 尝试或 recovery_epoch。

发送在子 worker 等待渠道回执，不阻塞 QQ 入站 loop。返回的完整 stream/text_receipts/file_receipts 写原 Job 的 agent_reply_delivery；公开 progress 最多 40 条只是观察，不用其判断老正文是否送达。终局 `_send_agent_output` 合并运行期快照与终局重试回执，仅补未送达项；即使 final 为空仍对账/补失败句。完整 reply_text 独立于有界 summary，不拼宿主编号前缀。

实际文件范围、file/voice/both 叶子结果和 unknown 安全由渠道核验；已完成不重发，unknown 不因重复终局而盲目重传。发送异常保留既有成功文本/文件证据，不改变任务执行终态。无正文/文件且无需对账是 not_requested 静默；模型未参与的交付写 model_status=not_requested。桌面工作台回执证明[持久展示](../../channels/desktop/docs/workbench.md#持久交付)，不保证窗口已收到或人已读。

原 delivery receipt 已 completed 时，仅调用渠道可选 `repair_material_projection` 无发送端口修复材料显示；不改 ACK/终态、不授权重发。无该端口保持早返回，修复异常仅记录诊断，不能把原成功改失败；未完成沿原回执重入。真实交付回执和模型消费分别参与子会话删除结算，不能互相伪造。

## 验证入口

- 请求证明：[test_request_observer_composition](../../../tests/test_request_observer_composition.py) 核对 OpenAI 流式/Anthropic 编码、失败尝试不并集、维护 capture 不发送且保留候选、取消/解析拒绝不消费；[test_tool_completion_request_guards](../../../tests/test_tool_completion_request_guards.py)、[test_tool_completion_restart](../../../tests/test_tool_completion_restart.py) 核验恢复与遗漏证据。
- 采集/批次：[test_completion_boundary_resume](../../../tests/test_completion_boundary_resume.py)、[test_completion_boundary_idempotency](../../../tests/test_completion_boundary_idempotency.py)、[test_idle_completion_consumption](../../../tests/test_idle_completion_consumption.py)、[test_completion_delta_followup](../../../tests/test_completion_delta_followup.py)、[test_session_completion_batches](../../../tests/test_session_completion_batches.py)。
- 撤权：[test_completion_model_cancellation](../../../tests/test_completion_model_cancellation.py)、[test_plugin_completion_revocation](../../../tests/test_plugin_completion_revocation.py)、[test_desktop_completion_file_scope](../../../tests/test_desktop_completion_file_scope.py)。
- 实际出口与去重：[test_agent_message_continuation](../../../tests/test_agent_message_continuation.py)、[test_qq_agent_text_stream](../../../tests/test_qq_agent_text_stream.py)、[test_body_stream_delivery](../../../tests/test_body_stream_delivery.py)、[test_agent_recovery_delivery_identity](../../../tests/test_agent_recovery_delivery_identity.py)、[test_material_delivery_projection](../../../tests/test_material_delivery_projection.py)。[test_subagent_file_delivery_intent](../../../tests/test_subagent_file_delivery_intent.py) 断言 unknown 多次终局仍仅一次传输、超父 scope 不准备发送；这些隔离测试不证明生产 QQ/桌面网络已交付。
- [test_qq_agent_leaf_delivery](../../../tests/test_qq_agent_leaf_delivery.py) 覆盖 file/voice/both 叶子ACK与unknown保留、仅重试明确失败、旧扁平回执不可盲重放及准备失败不抹先前成功；不是跨进程发送后checkpoint崩溃窗口的exactly-once证明。

完成来源冲突、SDK结果还原、QQ重复回复/文件叶子、正文流和取消通知的阶段原因、首败与后继验证见[2026-10—11历史组](../../../docs/archive/README.md#完成恢复qq交付正文流与取消阶段记录)。其中结果还原有受控部署后继，正文流有授权安装但未重启，其他本地片段不能因此一并视为已部署；旧计时与测试也不证明当前实例或物理交付。
