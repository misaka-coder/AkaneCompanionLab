# 事实写入、回合终局与经历 outbox

返回[记忆接入地图](../README.md)。这里记录渠道/Agent 已有事实；模型调用、工具执行、实际交付和任务调度各有自己的 owner。

<a id="inputs"></a>
## 身份与来源

[writes/inputs](../writes/inputs.py) 组织入库输入、工具条目、作者、addressing、引用/转发及结构化事件。身份来自可信渠道和作用域，而不是正文里的名称。`memory_scope` 只按私人共享策略规范化记忆坐标，原问题/业务领域坐标仍用于对应对象引用。

mention 投影共用 helper，但顶层 addressing 不去重，`mentioned_actors` 不带 `is_assistant`，调用点先截前 16 项再过滤；不能为“统一”这些展示差异改写原事实。

新 USER 非旁听的问题答案经固定 `question_answer_data` 与 `object_reference` 登记 `question_answer_reference` trace；保持原 payload、语义正文、actor、source 和完整问题 ID。renderer 只作显示副本，旧无 trace 条目不追改。工作会话的人类输入使用同一入口，namespace 来自真实 AgentSessionScope。

<a id="turns"></a>
## 开放回合与真实终局

[turns](../writes/turns.py) 提供 begin/append/complete/abort；[guards](../writes/guards.py) 用唯一 ContextVar 跟踪未结算回合并在异常退出时清理。Agent 决定终局，MemCore 结果决定是否已结算。

- `complete_input_turn` 把最终语义正文、注释和 provider 历史投影交 `system.complete_turn`。紧凑历史由 [prompts/history/assistant](../../prompts/history/assistant.py) 生成，交付/回读保留原正文。
- `append_final=false` 用于静默结束等不新增最终回复的结算；`already_completed` 不重复追加。
- 宿主 `_finalize_memcore_input_turn_for_delivery` 为幂等完成做最多两次即时尝试。仍失败则显式 abort，给真实模型结果附有限、无路径的 `_memcore_failure`（区分 aborted/abort_failed），保留已生成回复，不把记忆失败写成模型成功交付或吞成空成功。
- 通知抑制不追加最终文字，并写独立 suppressed 回执；回执失败同样可观察。异常 abort、停止和正常 complete 都保留真实终态，不按年龄强关活跃任务。
- 终局先完成核心事实/工具投影，再按原策略调度维护和发布笔记；是否发送、是否被模型消费仍查相应渠道/Agent 回执。

<a id="standalone"></a>
## 独立事件与被动记录

[standalone](../writes/standalone.py) 写独立消息、事件、被动 QQ 批次及插件事件；QQ 负责入站/排队，记录旁听不额外启动模型回合。耗时接入 [LocalTimings](../../docs/shared_primitives.md#timings)，不另建调度器。

`append_completion_boundary_event` 是窄幂等入口，仅接受 `task.work.completed`、`host.jobs`、对象 fields 和非空 source/turn。manager 写锁内对 namespace、turn、kind/role/origin/actor、完整 payload/语义正文逐项核对；相同展示重入返回 `already_recorded`，保留首写时间戳。关闭回合只准复用已有匹配条目，不准追加。

普通 `append_standalone_event` 仍 strict append；异内容、跨域/跨回合复用及底层读写冲突明确失败。该展示 source 由 [Agent completion collection](../../agent/completions/collection.py) 按回合管理，不改 Job 的唯一完成身份；写入仅证明展示痕迹，消费证明仍由实际请求与成功响应决定。

<a id="facts"></a>
## 工具、材料、语音与私人镜像

| 入口 | 本模块负责 | 外部权威及约束 |
| --- | --- | --- |
| [tools](../writes/tools.py) | 已准备工具批次写入、在实际 namespace 分配双向 action/result mem 引用 | tools/Agent 执行真实工具；source/correlation/原生 ID 保持，卡片不因正文自称成功而改状态 |
| [materials](../writes/materials.py) | 媒体输入、材料引用、清理及工作台清理事件 | [materials](../../materials/README.md) 管文件/登记/缓存/删除，写证据不替代文件操作 |
| [metadata](../writes/metadata.py) | 注释暂存、元数据/标签规范化、真实存在性及相应索引更新 | 不用空注释冒已有元数据，保持调用点既有索引决策 |
| [voice](../writes/voice.py) | 语音回合、单元、重放与实际语音输出事实；外部完成后结算并发布笔记 | 合成、播放、发送由声音/渠道 owner 确认，记录本身不是播放证明 |
| [private_exchange](../writes/private_exchange.py) | 读取已完成主人私人对话并导入目标群 | [private/mirror](../../conversation/private/README.md#mirror) 决定授权目标、排队和回执 |

[Agent 批次提交](../../agent/loop/tool_batch.py) 按调用／结果原顺序交 [engine tool_trace](../../engine_services/tool_trace.py) 形成稳定 source/correlation，再调用 `record_tool_batch`。本轮已成功记录的调用 ID 集合用于避免重复写轨迹，不是跳过合法重复执行的缓存。真实凭据脱敏保留必要操作路径与完整模型可见结果，不在存储层另加通用截断；分页及可见正文整形归结果生产者。写入或投影失败保留实际工具结果并报告记忆失败，不能把记录成功当模型消费或用户送达。

私人快照只接受 closed 回合、唯一实际提交且非空的 final，以及 prompt-visible 的主人文字/语音输入（包括真实插话）；不加载工具轨迹和中间 host 事件。作者不在主人身份集合或无完整对话时明确返回非可镜像状态。镜像服务控制接收群与重试，不把导入当作群消息发送或新授权。

<a id="notes"></a>
## 经历笔记：受理与发布分离

[writes/notes](../writes/notes.py) 让 `remember_experience` 接收模型已写好的正文，不另调模型总结。handler 提供可信坐标、原 turn ID 和 native invocation ID；`accept_experience_note` 必须证明原回合 open，并交[宿主笔记 outbox](../../store/docs/durable_records.md#notes)可靠受理。回执只是 accepted，不改变当前模型历史，也不是向人发送。

真实 complete/abort/语音结算后，`publish_experience_notes` 查询来源域的 terminal turn，再追加 `memory.experience` 独立条目，最后更新宿主发布回执。条目为 assistant 模型自述，保留正文、来源、作者、原 turn 和真实终态，默认可检索、可参与普通摘要；不复制工具历史，不把自述当作用户指令。`finish_turn=true` 静默结束同样可发布。

- 新笔记仅写调用者原 namespace。历史 outbox 含 `target_coordinates` 时按已存目标补发，仍由来源 turn 的终态控制；目标不可用保留 pending，不把当前调用扩成任意目标写入。
- MemCore append 与宿主回执是两个提交，不是跨库原子事务。append 失败留正文；append 成功但回执失败以同一 source ID 重试，不重复发布。
- 发布失败不撤销已完成回复。Engine 绑定原 Store 后启动恢复，后续普通回合再重试终态 pending；namespace 孤立回合恢复先行，仍 open 不发布。遗忘工作会话清其 outbox，防补记复活。

## 验证入口

- `test_memcore_delivery_outcome`、`test_turn_mainline_contract`：正常/静默/错误终局、真实交付与记忆失败分离。
- `test_completion_boundary_idempotency`：真实临时库重复/并发、异内容/跨域冲突、关闭回合只读重入；消费另核对 `test_tool_completion_restart`、`test_completion_boundary_resume`。
- `test_question_model_references`、`test_question_runtime_integration`、`test_tool_references`：原坐标、旁听/旧数据、原生引用与真实请求。
- `test_memcore_integration` 的原序批次投影、完整模型可见轨迹／凭据脱敏用例及 `test_provider_continuation`：工具来源、批次配对、必要操作证据和当前回合私有续传分层。
- `test_experience_memory`：accepted 前后投影不变、静默/取消、发布/回执故障、重启补发、工作域隔离、历史目标、摘要并发和默认检索。
- `test_owner_private_group_memory`、`test_qq_passive_memory_recovery`、`test_voice_runtime_production`：按实际改动核对镜像、被动恢复与语音链。
