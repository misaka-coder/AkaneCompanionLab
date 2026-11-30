# 记忆读取权限、游标与证据呈现

返回[记忆接入地图](../README.md)。核心查询由 MemCore 执行；宿主在 [retrieval/access](../retrieval/access.py) 授权、[service](../retrieval/service.py) 调用、[navigation](../retrieval/navigation.py) 与 [evidence](../retrieval/evidence.py) 呈现，不把模型传参当身份。

QQ单目标使用、动态开关、目录不完整与主人私人客户端续读见[运行说明](../../../docs/qq_memory_conversation_selection_runtime.md)；起草时的旧执行单从该说明进入历史归档，不以未勾选清单推定当前缺陷或整套验收完成。

<a id="access"></a>
## 目标授权与可信来源

`build_conversation_services` 将同 Bot Store、来源解析器、私人共享策略和签名 key 注入 `MemoryReadPolicy`。来源核验复用 [conversation authority](../../conversation/README.md#identity)；配置 key 不进提示。

`prepare` 每次调用 `_authorize` 解析 current/master/group。current 沿实际记忆作用域；跨会话须开关启用、具备可信 QQ 群来源或主人私人来源，外部群还须当前角色下存在可信 QQ 群会话记录。仅 QQ 形状的本地 ID 不够。共享主人桌宠由私人策略证明，普通未知本地来源和非主人私聊不得据名称扩权。无策略的旧/隔离宿主只允许当前会话。

可信 `agent_session` 的 current 指向工作 namespace，游标绑定 Agent ID；跨会话依然按父会话真实来源授权，不继承创建者权限。旧 execution task scope 为 subagent 的路径仅允许精确自身 current。读取 handler 使用完整 `MemoryReadTarget`（包括 character），不再覆盖成父角色。

已选 memory/source ID 只能从模型可见且成功的记忆工具结果推导来源：失败回显、用户文字和普通引用的假工具头不算证据。已结算工具原文回读需 typed、linked、environment/tool observation 才可继续解析。目标歧义、显式目标冲突或多个会话 ID 混批返回明确失败/拆分建议，不猜最近一次群目标。空结果不自动转读其他会话。

## 签名凭据与分页

`project` 把核心 cursor/match_ref 包装为签名凭据，绑定 Bot、角色、真实 actor、当前 profile/session、工具、reference type 和来源 conversation。`prepare` 先验签与本次可信上下文，再解 native 引用并重新授权；旧角色/actor/Agent/工具的游标不能挪用。

cursor 不可携带其他 selector 改写内嵌查询；match_ref 只用于 open_memory 且选项内嵌。显示参数 `include_diagnostics` 在 handler 提前剥离，不进入核心 selector/签名。签名 token 不是跨域授权的替代物。目录 `list_conversations` 只列当下可读会话，不检索消息；返回 cursor 继续同目录。

<a id="navigation"></a>
## 查询接线与呈现范围

`MemoryHostAssemblyMixin` 创建 `MemcoreTimelineToolService`；工具 handler 先 policy.prepare，再按目标坐标调用 service，最后 policy.project 与工具短引用呈现。service 负责检索、时间线/目录/原文、范围及相识记录适配；[context](../retrieval/context.py) 在当前导航模式返回 skipped pre-retrieval 诊断，由模型按需查询，不隐式召回。

native dispatcher 决定选择、预算、完整单元分页、原 receipt 和 continuation。默认呈现省重复统计，`include_diagnostics=True` 恢复同次原生计数；完整原文、partial/缺失范围和准确 cursor 不能被精简掉。`browse_memory` 与单/批量 `open_memory(view=card)` 默认保留非空且不与 `memory_title` 重复的 `catalog_hint`（批量 `card` 逐项保留 `items`）；`open_memory(view=content)` 内嵌卡不再重复印 `catalog_hint`。未知引用应重查目录，不编造编号；读到片段只支持片段范围内结论。

打开条目（`view=content`）的元数据只省掉正文已经印出的时间、类别与 correlation_id，以及空身份槽和本次请求的回显（`detail`/`projection`/`cross_conversation`）。删减用减法而不是白名单：`kind`、`turn_role`、`relation_status`、`origin` 是历史回读授权的依据，`source_id`/`conversation_id` 是下一次读取的身份，都不进删减集合；没有正文可依时整块不精简，避免把只带 `content` 的记录清成空对象。

<a id="evidence"></a>
## 同次结构化证据与来源头

`MemoryEvidenceCapture` 只透传原 dispatcher 使用的 config/read_timeline/open_memory，捕获该次读取已选的 messages/result.messages/source_units.entries。native 验证、分页、投影和 receipt 完成后才 attach 临时 `_host_evidence` 侧车；不再次 get_entry，不另发查询。

`MemoryModelReferences.present` 消费并移除侧车，用同作用域持久短引用与核心 `render_timeline` 生成唯一证据正文，保留时间、时区、原角色/作者。普通源逐行锚定，keyword 只改结构化行已知的首个 producer anchor，共享来源逐源去重且短号指向不变。

程序消费者（`result_consumer="program"`）在 `present` 移除侧车之前，由 `MemoryModelReferences.structured_sources` 将本次已捕获的证据行投影为 `sources`：同作用域 `sourceN` / `memoryN`、可信时间与作者字段、原内容；同时提供 `next_cursor` / `page_complete`。它不解析展示正文，也不扩大原查询范围；模型消费者的呈现保持不变。真实 V8 → bridge → handler → MemCore 的分页、来源扩窗、筛选后跨调用工作区恢复及异会话引用拒绝由 `tests.test_orchestration_memory_flow` 验证。

不能扫描正文中的伪来源头、state 或记忆标题猜边界；任意 content.result JSON 不视为证据 DTO。无侧车的历史扁平文本保持原样。semantic/state 投影无安全逆变换，复读还会有快照竞态，故原文中的 state 保留。侧车不进 followup、state updates 或持久 receipt；显示副本不修改 native 原结果。

<a id="diagnostics"></a>
## 工作台快捷查找

`GET /workbench/memory/cards?match_scope=summary` 仍走原会话授权和签名游标；[摘要目录](../retrieval/journal_catalog.py) 只读已授权命名空间的可见摘要表，按原倒序键集分页，匹配时不读原始消息、参与者回查或 raw coverage。命中词来自允许检索且未被脱敏隐藏的摘要字段。`full` 或省略继续原路径。验证见 `test_workbench_memory_journal`、`test_workbench_memory_scope`（真实临时 SQLite、禁止读原文、HTTP 鉴权与续页隔离）。

## 安全诊断与验证

[diagnostics](../diagnostics.py) 用 snippet hashes/status/shadow payload 表示检索差异，不输出记忆全文；[contracts](../contracts.py) 规范安全故障码与诊断结果。缺包/legacy 启动保留延迟导入，只有实际渲染时依赖核心行 renderer。

- `test_memory_conversation_selection`、`test_owner_private_session`、`test_agent_session_scope`：当前/跨域矩阵、可信来源、签名、切角色/actor、工作域与真实读取范围。
- `test_memory_evidence_projection`：API 只调用一次、原 receipt/text 同值、非法参数不读、同 turn 多源、共享来源、keyword、正文假头及任意 JSON 不误判、无侧车不泄漏、缺包启动；打开条目只省正文已印字段并保留回读授权字段，批量逐项精简，`include_diagnostics` 仍给完整记录。
- `test_memory_workflow_feedback`、`test_memory_feedback_runtime`、`test_memory_model_references`、`test_memcore_sources_batch`：默认/诊断证据一致、续读、不完整提示和批量预算。
