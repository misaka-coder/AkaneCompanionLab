# 回合准入、作用域与记忆收尾

[模块地图](../README.md)定位共同执行主线；模型与工具的请求边界见[工具循环](tool_loop.md)。本篇负责一次真实回合从准入到关闭，不把模型生成、持久任务完成和渠道送达合并成一种状态。

## 装配与主线

[engine](../../engine.py)将 [runtime.run_turn](../runtime.py)绑定为 `_run_turn_core`，在既有插件、私人会话和未结算记忆 guard 内执行 prepare → rounds → complete；同步入口耗尽同一生成器并取返回值，流式入口转发事件。未开始迭代的流不写输入、不请求模型；关闭正在生成的流须关闭 provider iterator，并由原 guard abort 尚未结算的回合，不能补造最终答复。

[bots/bindings/jobs](../../bots/bindings/jobs.py)调用 [assembly.build_subagent_runtime](../assembly.py)，复用传入 Store、后台调度、完成发布、会话引用和输入队列，绑定真实 provider、driver、Jobs runtime、显式通信与工具 handler。同一 HostLoopDuePort 交给 engine、子任务 runtime、MemcoreManager，不新增调度循环。RoleActivityService 共用 program_capabilities 和活动目录，绑定 initiative_rule；实际调度仍归 bots，历史活动控制沿既有 Jobs。

`run_turn` 在 prepare 前校验 initiative 当前唤醒和 GoalContinuationService 的真实 nonce/资格，过期返回 stopped；运行结算只向同一服务报告真实 outcome。结构化 plugin_event/goal_continuation/qq_initiative 保留 host 事件身份，不冒充新的人类输入。主动唤醒的实际投递结算属于渠道，[finalization](../turns/finalization.py)只将唤醒原因写入助手时间线。

## 身份与准备

[contracts](../contracts.py)的 PreparedTurn 汇合 TurnIdentity、TurnRequest、TurnPersistence、提示/记忆状态与诊断；它们只属于本次运行。`AgentSessionScope` 由宿主注入：Agent ID 负责自身记忆、项目选择与控制，父会话负责真实 actor 授权、材料和人类交付目标，存储/显示身份不授予权限。Jobs 保存安全作用域，不保存客户端或密钥；普通 payload 不能构造恢复配置或旧执行对象。

[preparation.prepare_turn](../turns/preparation.py)使用 [context](../turns/context.py)规范化角色、actor、布尔值与临时输入，验证 trusted dialogue target；服务域必须有宿主目标。它从真实 AgentSessionConfig 重建 scope，移出 `_turn_control_id`，只接受既定 turn_kind 对应提示族。工作配置替换身份、提示、冻结模型与记忆域，不加载角色人设/养成或角色私人共享 scope；媒体仍按父渠道授权解析。

- AgentSessionConfig.identity_prompt/project_prompt 分离身份与项目指导；identity_prompt=None 保留调用方只提供 system_prompt 的兼容构造，不改变权限来源。
- 可选 CareFeature 在原位置接收已验证 private scope；组件缺失、None 或工作配置跳过时，在渲染前清除 desktop_care/care_state，不把客户端字段当宿主快照、不补建 Store。
- 可选 MusicFeature.prepare_turn 提供当前 MusicTurnContext，再传给 renderer；工具续轮沿本次准备事实，不反向从 renderer 取服务。LocalTimings 记录原阶段采样。
- `_load_turn_visible_memory` 返回原始记录列表，历史/摘要内容由请求阶段 MemCore 投影负责；诊断兼容字段不代表实际执行了旧前置检索。
- AgentSessionScope.activity_kind 仅辨认历史活动迟到结果；历史计时/只读/决定字段在 Jobs 读取边界处理。新活动策略在原角色的 request_projection_state，经历笔记写调用者自己的 namespace；历史待发布笔记沿原 outbox 恢复。

## 媒体与处理前冷却

[media.prepare_turn_media](../turns/media.py)接入桌宠明确附件、用户原图和屏幕帧；[images.AgentImageInputsMixin](../turns/images.py)由 engine 装配，共用于用户、工具、后台完成与插话的图像合并。实际目标由 LLMRuntime.resolve_turn_execution_target 返回冻结目标或带真实原因的多模态不可用结果；工具图像仅从聊天目标升级，视觉目标不回退。不以空目标或伪造回复替代不可用。

原 QQ/桌面 queue owner 只在 begin_processing fence 前调用 `gate_pending_turn`：先解析真实图片并冻结实际 target，冷却通过 PendingTurnCooldown 让原 inbox available_at 延后，尚未开始的回合不记为失败 run。QueuedTurnMedia 只在本次内存 payload 中消费一次，不持久化 client/target。已 processing 或已执行工具后，不据此重排原人类输入；未知结果保留未知，generation 只沿本次请求失败边界结束。验证 [test_queue_cooldown_admission](../../../tests/test_queue_cooldown_admission.py)明确检查首次准入前零执行及开始后异常不重投。

## 输入与隐藏恢复

[input_memory](../turns/input_memory.py)准备真实输入、引用、附件及来源记录，再打开对应 MemCore owner。普通持久输入、临时 host 输入、speculative voice 与外部预提交语音各走原分支：预提交语音要求 source_id/turn_id/voice_turn_id 完整，复用外部 owner，不由共同终局抢占结算。

工作恢复仅接收 AgentSessionConfig 的 recovery_context/recovery_turn_id/recovery_route_ref 及回调。prepare 使用空 transient host 输入，不向 recent_raw 注入合成 human，不再次标记原 task recorded；补充邮箱仍逐条记录/acknowledge。`open_turn_memory` 用新 epoch turn_id 调用 begin_hidden_host_turn，只引用原 input_source_id；必须明确 ok、writable 和 turn_id，否则请求前失败。打开后登记共同 guard；不重开 closed turn、不恢复 PreparedTurn/client/guard。

`build_request_projection_state` 固定 current_user_source_id，临时输入该值为空；current_memcore_turn_id 仍保存真实开放 owner，供 [prompts 历史分段](../../prompts/docs/memory_budget.md#权威来源与续传)分离历史与当前工具后缀，避免同批重复。record_request_projection 与临时事件边界一致。角色活动的已校验策略、显式工具名单和收尾时钟由同一函数准备，不改变记忆坐标。

## 终局与关闭证据

[finalization.complete_turn](../turns/finalization.py)先整理输出、尝试安全恢复 stage、结算记忆；流式未成功 stage 才发 final_ui，随后补 trace/debug 并发内部 final。此处不执行 QQ/桌宠发送。工作输出保留普通正文、工具事件与产物引用，跳过角色 JSON/养成适配，仍走共同记忆结算；产物引用不是发送意图，普通 final 不自动转发另一 Agent。

[persistence](../turns/persistence.py)决定可持久化的最终正文：transient failure、deliberate silence、notification suppressed 不创建普通助手气泡。明确静默仍按真实 provider envelope 或已完成宿主动作关闭 owner，保留工具配对；外部语音 owner 由其原服务结算。成功持久化再沿 MemCore 交付结算与压缩入口，普通取消/失败走原 abort；存储非致命失败随输出附带，不能抹掉已经发生的正文或工具事实。

安全恢复候选仅限工作会话、有效 finish handoff、eligible_for_defer、无已公开 partial/当前呈现且未取消。`_stage_model_recovery` 在 abort 旧 turn 前写最小 handoff/anchors/route_ref；异常、失败或非正整数 stage_revision 保留原失败结算。成功 stage 抑制公开失败 final_ui，但内部 final 保留交接，stage 本身不是已排队等待或恢复成功。

staged 分支必须拿到原 owner 的 `ok=True`、`status=aborted|already_aborted`、一致 turn_id 的 abort receipt，否则抛 `subagent_recovery_turn_close_unconfirmed`。guard 的告警/吞错/空回执不证明释放；driver 退出、coordinator/plugin scope 和续租线程正常释放后，原 Jobs 才可 CAS queued。首 probe 本地拒绝保留旧 episode/handoff/计数，仅更新 hidden anchor，确认释放后转人工，不新增 provider failure。持久恢复事务见 [Jobs](../../jobs/docs/agent_recovery.md)。

## 验证入口

- [test_turn_mainline_contract](../../../tests/test_turn_mainline_contract.py)：未开始流零副作用、实际 provider 期间 close/abort、同步流式等价、停止不交付陈旧 final、预提交语音复用、final_ui/final 顺序。
- [test_turn_context](../../../tests/test_turn_context.py)、[test_agent_session_scope](../../../tests/test_agent_session_scope.py)、[test_owner_private_session](../../../tests/test_owner_private_session.py)：真实身份、作用域和权限隔离；[test_tool_turn_prompt_snapshot](../../../tests/test_tool_turn_prompt_snapshot.py)：工具续轮冻结。
- [test_agent_model_recovery_runtime](../../../tests/test_agent_model_recovery_runtime.py)：工具副作用后恢复不重放、未确认 MemCore close 不发布 waiting；[test_memcore_delivery_outcome](../../../tests/test_memcore_delivery_outcome.py)：记忆与真实交付结算。
- [test_subagent_engine](../../../tests/test_subagent_engine.py)、[test_subagent_policy](../../../tests/test_subagent_policy.py)、[test_agent_session_runtime](../../../tests/test_agent_session_runtime.py)：真实装配、共享执行与文件不重复发送；实际 QQ/桌宠/provider 验收另做。
