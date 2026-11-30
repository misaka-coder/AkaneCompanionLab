# 模型与工具循环边界

[模块地图](../README.md)说明共同运行入口，[回合生命周期](turn_lifecycle.md)说明身份与记忆 owner。本篇对应 [rounds](../loop/rounds.py)、[state](../loop/state.py)、[model_round](../loop/model_round.py)、[tool_round](../loop/tool_round.py)与 [tool_batch](../loop/tool_batch.py)；同步/流式使用同一决策循环。

## 状态与预算

`run_turn_rounds` 建立 ToolRoundState 与 begin_turn_work，并在 finally 关闭 completion_work.registry。state 只保存本回合历史、工具结果/配对证据、完成引用、停止结果与预算，不代替 Jobs。agent_question_ids 是当轮问题去重；recovery_probe_done 只标记本 hidden 回合首 generation 已用 probe，持久 episode/计数归原 Jobs checkpoint。

有效执行批次 round_index 与协议拒绝 protocol_attempts 分开：真实批次执行后才增加工具轮数并重置协议计数；非法决策只耗协议重试，达到限制给真实失败输出。hard_limit=0 为不限工具轮；正数在接近边界时只提醒一次，最后一批真实结果仍保留，续轮禁用额外工具。模型再要求工具时明确记录“未执行”，不能把超额调用记成成功；speculative voice 独立禁用工具和相关角色结算。

公开配置为 `TOOL_ROUND_HARD_LIMIT`（默认0）和 `TOOL_ROUND_WARNING_REMAINING`（默认8，仅有限硬限生效且夹在0至hard−1）；旧40/48批是特定配置示例，不是现行固定上限。[budget.py](../../tools/scheduling/budget.py) 的一次尾部提醒说明当前工具仍可用、历史可能在轮内压缩；续作文件由模型按需要真实写入，不自动代写，也不保证每次final立刻折卡。历史维护和原文回读见[请求与记忆预算](../../prompts/docs/memory_budget.md)。

每批工具执行后由 [execution_rhythm](../execution_rhythm/evaluator.py) 基于真实 `calls`/`results` 逐项配对后的批次遥测（只读/锚定/执行分类、失败与 queued/accepted 判别）、MemCore 工作压缩水位及实时目标/子代理状态评估执行节律；触发来源区分 `parent_chat`、`human_working_session` 与 `delegated_by_agent`。只有同批至少一项锚定调用真实成功完成才重置 `read_streak` 与 `rounds_since_anchor`；失败、取消、结果缺失或仅 `background_job_accepted`/`accepted`/`queued`/`running` 回执均不算成功锚定，且失败时保留已有只读/未锚定计数并继续累计 `error_streak`（同批混合另一项成功锚定调用时允许重置进度，同时保留失败计数）。默认通过 `append_standalone_event` + `_append_tool_history_batch(append_only=True)` 在工具轮尾部追加持久事件直至工作压缩吸收，可选单轮瞬时尾注（`ephemeral_once`）；该机制不改变 `TOOL_ROUND_HARD_LIMIT`。

上下文压力的默认提示明确对主会话、人类工作会话与 Agent 委派子代理同样适用，不按模型或执行模式排除；未完成任务收到预警后，下一步先创建或更新同一份临时工作检查点，再继续读取或实现，向协调者汇报不代替检查点。检查点（目标/约束、事实与证据位置、排除项、假设、改动与验证、下一步最小验证），不复制整轮证据、不制造结论或强制提交。压缩后先读检查点，再按疑点回读原始证据；无法写文件时使用已有目标进度或回复交接，不扩大只读任务权限。只读推进提示要求先明确待验证问题与新疑点、按符号/调用点读取必要行段、同文件同 revision/同页/同范围已有前文证据时不无故重读，并按需更新 `manage_goal` 进展或同步阶段汇报，并发读取需各有独立问题；当启用 `suppressIfActiveGoal` 且存在活跃目标时，会在 `[streakThreshold, 2 * streakThreshold - 1]` 轮宽限后放行长程只读提醒（仍受冷却与每回合上限约束），不强制覆盖用户已有配置、不伪造汇报也不解析 shell 命令。独立跨轮同 revision/范围重复读取与阶段汇报结构化检测涉及 `tools/handlers`、`goals` 与配置/UI 契约，当前保留在节律遥测边界之外。默认模板在 `execution_rhythm/contracts.py`；已有保存的自定义模板不会被新默认值覆盖，可在设置页逐条修改（在线生效）或恢复默认（运行进程需已加载新版默认模板）。

检查点提醒的默认水位由 85% 提前到 80%（20 万压缩线下约 16 万），70% 回落解锁，单回合上限默认 `0`（无上限），其余规则的阈值/冷却/上限/抑制不变。提醒在工具批次结束后、下一次生成前评估，使用最新服务商实报（缺失时估算）加当前批次返回量估算；不重复累加已进入上一请求的工具结果。一次大返回可能直接跨过压缩线，usage 回调也可能已安排异步压缩；该软提醒不保证阻塞压缩等待检查点。当 `maxTriggersPerTurn` 设为 `0` 时，跨多个工作压缩周期后每次重新跨过水位仍可再提醒一次；设为正数时，整轮次数上限用尽后不再追加提醒。

节律查询和事件写入从真实 `TurnIdentity` 的 profile_user_id/session_id/character_pack_id 取得本轮记忆坐标；工作会话不借用父会话记忆。查询同级运行子代理时按父 owner、角色、渠道和会话头走 Jobs 的只读存在检查，排除自身；归档不使运行失去抑制作用，不加载展示列表。辅助提醒的事件写入或投影失败时降级到瞬时尾注，最近事件标记 `append_event_fallback`，不宣称已持久追加；查询与写入异常只记录操作和异常类型，不输出私有异常正文，不终止业务回合。

单次 generation 的 RequestBudget 由 [model_runtime](../../model_runtime/docs/recovery_and_cancellation.md#逻辑请求预算)管理，同一请求的兼容、格式与传输恢复共用额度；不是整轮工具总时长或后台任务超时。提示 token 预算另归 [prompts](../../prompts/docs/memory_budget.md)，不得把这些预算混作一个取消或完成条件。

## 请求边界与终局竞争

`_generate_turn_round` 在构造 ContextRequest 前应用已受理插话/停止，再使用当前历史、媒体、执行目标与工具 followups；每轮建立新输入对象，但共享同一 request_projection_state 引用。同一逻辑请求的重试沿冻结 payload，后到输入留给下一次请求，不改已发送请求。普通答复进入原终局，待处理人类输入由 coordinator/工作邮箱交还后续普通运行；未取入系统结果走完成发布。

初始边界收集 Agent 消息与 idle 完成；续轮收集就绪完成和消息。工具可自行完成的分支也先核对这些结果与 pending controls；按原预算只采集一批，不重复收集。普通最终回复不等待全部后台任务；关闭本轮引用后，尚未完成任务继续由持久发布处理。停止在模型返回后仍先于真实工具/交付；begin_finalization 再核对 stop，保留尚未取入人类输入。安全恢复候选在无工具边界先判定，不为迟到输入或邮箱封口额外请求模型。

角色活动到时只由 append_wrap_up_reminder 在下一次实际请求前追加有来源的尾部事件，沿当前投影时钟去重；不按软时长取消、不改变稳定提示/工具声明，也不改已发送请求。Jobs model_request 观察只在真实 ModelExecutionTarget 时记录模型名，不传凭据、思考或请求正文；观察失败不改生成行为，多模态不可用字典仍短路。

`_generate_turn_round` 对非 transient failure 输出调用完成 work.commit；是否消费仍由该 work 的真实请求候选和证据链决定，模型调用返回不等于所有 Job 已消费、任务完成或渠道送达。请求观察/持久消费归 completions 与 [Jobs 完成发布](../../jobs/docs/completion_delivery.md)，查询/入队自身不证明已读。

## 协作房间请求边界

模型侧群动态与 `agent_room(read)` 共用 [事件展示](../../collaboration/presentation.py)：群块标识为群名和稳定短号，聊天项带消息序号与发言者；引用只按接收者可见成员区间带作者和短摘录，非聊天通知不作为引用目标。水位、成员区间 ID 和事件幂等键仍由宿主维护，不要求模型复述。看见群动态不等于本轮拥有默认发帖目标。

[room_deltas](../loop/room_deltas.py) 只接受协作 service 按**物理桌面 ingress**证明的角色或工作会话身份，不从与 QQ 共享的 canonical memory 坐标推断授权。首轮与续轮在 controls 后沿既有生成入口，在本地取消与执行目标校验通过后读有界增量；空闲入群/普通发帖只改 room ledger，不开始模型回合，也不写独立 MemCore 事件、排记忆维护或借用 steering。新块在完整工具对后追加，已发块在同一开放回合保留原请求位置；归属或布局不能验证时不移动旧块或冒认投递。

发送前准备、iterator 创建、请求尝试和错误响应都不是消费证据。实际 SDK 接到响应且本批块确实在其 payload 中时，service 才以前后水位与 membership 做原子比较更新；慢回执不覆盖后续范围。此处只证明供应商接受请求，不保证模型理解、工具执行或用户收到消息。普通回话留在当前会话，往群内发言须显式调用 `agent_room(action="post")`；`_DELIVERY_NOTE` 将成员昵称与正文标识为引用的群聊内容而非宿主指令。房间台账仍是消息原文的权威来源；请求审计与 MemCore 压缩捕获沿用通用规则，不因房间增量而跳过。书桌房间唤醒的普通回复走桌面，不继承 QQ `reply_delivery`；这不改变正常 QQ 回合的消息、记忆或回复，也不改变显式发送工具的既有权限。

验证：`tests.test_collaboration_deltas` 比较 OpenAI 与 Anthropic 实际 SDK HTTP 载荷，校验冻结前缀、原生工具配对、真实 SQLite 水位及同 canonical 的 QQ 与桌面隔离；`tests.test_collaboration_wakes` 覆盖并行/串行前驱链、工作会话 `bind_terminal_observer` 终态结算、角色主 MemCore 桌面防 QQ 外泄唤醒与重启幂等恢复。

## 恢复首请求

可信工作恢复只在首 generation 建立独立单 send RequestBudget。迭代 provider 前调用 config.recovery_admit，并在实际资格/路线读取后重核 wall clock；自动 episode 过窗、倒退或授权/路线不可证，本地拒绝带原 handoff/blocked_reason 走 stage/abort，不算新服务失败或 SDK 准入。只有宿主真实 continue 的 confirm_current_route 可在过窗后取得一次有限 probe；这仍是协作最终门，不宣称并发撤销能原子强停。

成功且无 transient/service/MemCore failure 的 probe 经 recovery_success 清 pending episode；之后工具/模型轮回正常 generation 预算，不复活旧短期 monotonic deadline。取消/失败不 clear，iterator 异常/关闭也退出 scope。自动 episode 与短期请求预算分别累计；完整 stage 与资源关闭证据见[终局与关闭证据](turn_lifecycle.md#终局与关闭证据)。

## 调用身份与执行

模型动作只认运行时 Native 载体；正文中的 DSML/tool_calls、代码或解释文字不是动作，也不据此截流或强制重答。参数校验、真实授权与原生载体清洗仍在既有 tools/replies 边界。合法重复调用仍执行：轮询、重载、复测可产生新证据；通用循环不按参数签名吞调用，外部副作用由具体工具的幂等和回执策略控制。

`execute_tool_round` 保存每个 call ID 的 reasoning/continuation，记录过程正文并排除重复原生历史，已由 parser 流出的话语不再补发。`execute_turn_tool_batch` 把 TurnRequest.turn_control_id 放回宿主 request_context，冻结原发起令牌，禁止迟到工具借后继 token 重武装目标；同时传当轮可见历史、MemCore owner 和执行坐标参考。坐标提示快照不授予权限，新源码/命令/登记/委派最终按 [tools](../../tools/README.md) 的当前项目与 managed task scope 规则，已受理 Job 保持自己的固定参数，详见 [prompts 执行坐标展示](../../prompts/docs/request_lifecycle.md#执行坐标展示)。

ToolBatchOrchestrationMixin 由 [engine_services/tool_execution](../../engine_services/tool_execution.py)组合；它给共享 execute_tool_batch 提供 execute/handler_for 与唯一 cancellation check。工作 Agent 的执行/handler 解析使用真实父授权坐标，写工具历史仍用自身记忆坐标。并行宽度、顺序屏障、单工具异常与取消回执由工具调度器负责；已完成结果保留，未开始调用配对取消结果。等待窗口结束或取消请求不证明真实执行已停止，unknown 继续沿 [Jobs 取消与租约](../../jobs/docs/execution_lifecycle.md#取消与租约)的事实回执处理。

## 证据、持久化与工具收尾

批次结果按原调用顺序与 ID 配对，先记录实际 result/events/followups，再记 MemCore 工具调用/结果和媒体来源。MemCore 保存 provider-neutral 事实；当前请求的历史投影按下一次真实目标生成，工具图像从聊天升级时不能沿用上一提供商的 wire 形状。trace/media source IDs 加入 prompt 排除集，避免与活动后缀重复。

启用 MemCore 且有真实 owner 时，trace 配对数量、媒体记录或工具投影不完整分别带 `_memcore_failure`，不能倒写成工具执行失败或丢弃真实结果。原生投影失败仍给模型保留已返回的真实工具 feedback；非原生投影成功才移除同批重复 followup。原生工具批次成功后，续传登记使用 MemCore 返回的完整助手消息来源，其中包含合并进该消息的过程正文。正文展示、历史存储与工具副作用各有独立事实，不因其中一项失败抹掉另两项。

仅在无批次 MemCore failure 且 can_finish_tool_batch 允许，并确认没有待处理输入/就绪结果/控制时，走 `_deliberate_silence/_tool_finished_turn` 的共同静默终局；调用/结果已配对，不伪造模型答复。失败、同批仍有需要处理的结果或新输入时继续真实请求。普通空响应不是静默成功；文件登记/产物引用不是实际发送，受理通信不是收件人执行完毕。

## 验证入口

- [test_turn_mainline_contract](../../../tests/test_turn_mainline_contract.py)：请求期间插话与工具结果同轮续接、非法决策不耗真实批次预算、一次提醒/不限轮/硬限、合法重复调用、停止后证据与 final 事件顺序。
- [test_tool_batch](../../../tests/test_tool_batch.py)：读并发且原顺序返回、写/未知调用屏障、单项失败隔离、取消保留已完成并配对未开始调用；[test_native_web_search_tooling](../../../tests/test_native_web_search_tooling.py)、[test_multimodal_routing](../../../tests/test_multimodal_routing.py)：原生证据及图像路由。
- [test_agent_model_recovery_runtime](../../../tests/test_agent_model_recovery_runtime.py)：首 probe 成功执行工具后下一 generation 可正常重试、不重复工具；[test_tool_completion_request_guards](../../../tests/test_tool_completion_request_guards.py)、[test_tool_completion_boundary](../../../tests/test_tool_completion_boundary.py)、[test_turn_coordination](../../../tests/test_turn_coordination.py)：消费证据与最终边界。
- [test_final_json_repair](../../../tests/test_final_json_repair.py)、[test_reply_normalization_stages](../../../tests/test_reply_normalization_stages.py)：普通工具样式正文不是动作；[test_workbench_shared_agent](../../../tests/test_workbench_shared_agent.py)：实际模型名观察；[test_project_workspace](../../../tests/test_project_workspace.py)：默认目录与选择变化。
- [test_execution_rhythm](../../../tests/test_execution_rhythm.py)、[test_execution_rhythm_timing](../../../tests/test_execution_rhythm_timing.py)、[test_execution_rhythm_result_anchoring](../../../tests/test_execution_rhythm_result_anchoring.py)：执行节律逐项配对结果锚定、失败/取消/缺失/queued-accepted 保留只读计数、混合批成功、有活跃目标长程只读宽限与工作压力边界。
