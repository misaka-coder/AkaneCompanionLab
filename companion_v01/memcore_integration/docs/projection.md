# 权威投影、请求证据与工具物料

返回[记忆接入地图](../README.md)。原始记录、冻结表示和来源账本由 MemCore 持有；本模块接入宿主 adapter、当前回合私有续传与请求观察，不维护另一份模型历史。

<a id="surfaces"></a>
## 历史与活动后缀

[projection/surfaces](../projection/surfaces.py) 读取 context/open-turn 投影并序列化 payload/source/metadata，保留核心 working 卡片和投影代次；[sources](../projection/sources.py) 稳定去重可见原文、摘要及显式 IDs。

隐藏宿主/恢复轮无 current_source_id 而有 active_turn_id 时，`build_open_turn_projection` 先证明真实开放 owner。`split_hidden_turn_surface` 从全量时间线首个所属来源分出活动后缀，材料仍按来源顺序，不复制/重排总 messages/source/metadata；随后隔离历史破损工具对并重算 hash。空 owner 投影保持空后缀，失效 owner/缺失来源明确失败。

[tool_history](../projection/tool_history.py) 依权威 source IDs/turn IDs 选择完整工具批次，按真实来源排除已作当前输入的消息，不凭本地列表位置猜。隐藏轮无可见当前刺激时不擅删第一条调用。仅未折叠、调用匹配的消息可补本轮私有思考/原生签名；`working.*` 不回填旧思考或签名，新批次正常接续。

续传参数比较先走宿主 `_sanitize_tool_trace_value`，再走核心 `sanitize_projection_payload`，与真实写入和投影同口径。`continuation.overlay` 缓存整批对齐值。回合正常闭合后，[私有回放缓存](../projection/tool_reasoning.py) 可按原会话、来源和实际产出路线恢复原生块。原生助手消息可合并工具前正文和同批多条调用，登记及回放使用这条消息的完整来源 ID 集合。真实调用、顺序、参数或路由漂移时拒绝复用。一级覆盖的闭合槽只在实际组装出带锚点的小结后停止回放。

<a id="requests"></a>
## 真实请求绑定与可降级审计

[request_observation](../projection/request_observation.py) 的 host observer 由 engine 显式构造，再交 [Agent 请求 observer](../../agent/completions/request_observation.py) 组合，二者使用一次选定的实际模型能力。

1. 对 provider 编码后 persistent messages 验证角色、source IDs、数量及位置，再 `bind_request_projection_messages`。普通可写回合来源绑定失败是 `context_authority_failed`，拒绝请求，不靠审计降级绕过。
2. 将已绑定消息/实际索引、历史、模型 route、系统前缀与 schema 交 `record_request_projection`。已终局 request_frozen 回放形状不符有明确 skipped 分支，不修改旧回合。
3. 成功记录后可调用 `capture_compaction_request`；可选捕获异常只记录 `prefix_capture_failed`，不取消已通过来源验证的请求。记录器持久化失败也以 degraded 保留真实回复并附可观察失败，不冒充记录成功。
4. 同轮未折叠的 `current_user_prompt` 用 `setdefault` 冻结：优先采用请求观察携带的原始 `current_user_prompt`（无该字段时回退正文提取并截断在图片块及合成图片标签前），避免多模态工具续轮重复拼接 `【图片来源】` 等块破坏 append-only 前缀。工作摘要（`working.*`）接管当前消息槽时更新为最新摘要正文；实际请求冻结、主模型成功消费和用户交付是三个不同事实。维护内部 fork 不证明后台结果被主模型消费。

[replay](../projection/replay.py) 仅接受来源、正文、版本与映射都匹配的终局只读回放（并核对未淘汰的 `working_compaction_segments` 覆盖层）；持久但未发送的尾部不能升级为 REQUEST_FROZEN。工作发布只递增 projection_generation，普通历史还有 compaction_generation，回放需观察二者。工作续作要求由 prompts 在请求期重放，捕获 fork 时作为无 source 的背景，不变成持久输入或工具选段。

桌面协作房间增量从房间台账投影到当前请求，不额外复制为独立 MemCore 来源。包含房间增量的请求照常经过通用审计和维护 fork 捕获，既不额外替换房间正文，也不跳过压缩；普通持久消息仍按原 request 索引绑定，桌面与 QQ 私聊的既有共享记忆规则不变。参见 [Agent 请求边界](../../agent/docs/tool_loop.md#协作房间请求边界)及 `tests.test_collaboration_deltas`。

<a id="renderers"></a>
## 当前显示 adapter 与历史兼容

[renderers](../projection/renderers.py) 的 `configure_assistant_history_projection` 是安装入口，context、终局、ledger 与压缩都读取同一当前 adapter；不在各 reader 留初始化副本。纯助手显示归 [prompts/history](../../prompts/docs/memory_budget.md#历史呈现)，显式历史版本/旧路径投影迁移由本模块执行，并枚举主库和持久分支；普通查看不改冻结表示。

- 新独立 `message.assistant.intermediate` 投影在核心 project_entries 后使用原 semantic_text，并复用核心清洗，不包装成带日期的记录正文；汇报和工具动作合流仍由核心处理，不用正则删正文时间戳。
- 新问题答案根据 trace 作 questionN 显示副本，当前/历史一致；旧无 trace 输入不改。`AssistantHistoryProjectionAdapter` 重写核心 `format_memory_id`，通过规范化坐标和同一引用 Store 的 `MemoryModelReferences` 将顶部更早长期记忆地图（`memory.overview`）与新 `semantic.v2`/`summary.v2` 展开卡统一映射为稳定短句柄 `memoryN`；只改显示 ID，不改原 record/source/ledger 或既有冻结字节。首屏上下文投影仅在顶部总览声明一次相对时间锚点规则与更早长期记忆地图，独立 `open_memory(view=content)` 仍保持单卡自包含锚点。
- 新 `memory.experience` renderer 呈现模型自述、正文、来源各一份，保持作者及真实终态。工具 renderer 登记双向 action/result 引用，卡片提供事实、精确预览和 open_memory 回读；权限仍先于回读。
- 输出协议切换快照归 [tool_instructions](../projection/tool_instructions.py) 的 `reconcile_output_protocol_snapshot` 与 [prompts/context/output_protocol](../../prompts/context/output_protocol.py)：按 `(namespace, compaction_generation)` 持久锚定当前 `<line>` 协议指纹，仅在真实发请求且协议变更（或同代际升级首次遇到历史旧 JSON）时于当前开放回合尾部追加一次可信切换快照；跨 `client_mode` 共享以保持 QQ/桌宠同轴一致、按 `bookmark_scope_key` 防跨 namespace 泄漏，且不改动历史已存旧记录。

<a id="catalog"></a>
## 工具目录发布

[catalog](../projection/catalog.py) 的 `resolve_tool_exposure_snapshot` 在真实压缩代次保存不可变发布序列。新建记录将已解析的目标 `system.namespace` 摘要纳入 `source_id`，避免跨 namespace（如共享私聊与旧独立桌宠会话）在同压缩代次撞全局主键；同 namespace 已有旧格式基线时优先沿原链无缝复用。公共 inventory 变化追加 publication，普通 modes 变化只读已发布选择并等重建；create=False 读取同序列最新项。A→B→A 不能按内容回退旧 baseline，重启继续相同序列；代次由 MemCore 校验，不接受调用方伪造。

最终发布的 catalog_only 不产生逐项通知，其余工具真实契约变化/退出照常报告。service 与模型读取同一最新 authority；目录展示不是工具权限，执行时仍走当前校验。

<a id="instructions"></a>
## 完整工具说明物料

[tool_instructions](../projection/tool_instructions.py) 管独立运行期说明。加载/管理工具只提交已准入契约，[engine tool_trace](../../engine_services/tool_trace.py) 先写完完整调用/结果批次，再以结果 source 的开放 turn 为锚点 `append_tool_instructions`，交本次 followup。

来源由真实压缩 generation、客户端 key 和完整契约指纹构成；只复用当前可见相同来源。anchor 缺失或 turn 非 open 明确拒绝。统一加载的 `capability_bundle` 把完整 Skill/Tool 依赖闭包作为一份文档、一条条目写入，`content` 是已预算的最终正文，不再包 JSON；成员类型、精确 ID 与版本保存为 `loaded_capabilities` 索引。包不完整时在写入前拒绝，一条包写失败不发布其中单项。书桌手动指定技能时，[skill_preload](../../prompts/context/skill_preload.py) 在当前消息尾部追加一行使用指令，按选择顺序列出成功载入或已可见的技能；失败项和未点选的依赖不列入。选择标记的指纹含消息锚点：同一来源重试去重，不同来源再次点选会有新标记，但不重复整份手册。未选择的新消息不追加；标记不修改用户正文、不新增原生工具权限。旧调用方传多份文档时仍可能返回 partial/items，不伪称整体回滚。说明为独立 prompt-context、不可检索/不 semanticize；终局工具折卡不折掉它，原证据留存。

同文件还维护两类跨 `client_mode` 共享、按 `(compaction_generation, bookmark_scope)` 隔离的只追加代际锚点：`prompt-context:output-protocol:<compaction_generation>:<scope_key>:<seq>`（角色对话输出协议按需切换快照）与 `prompt-context:goal:<compaction_generation>:<scope_key>:<seq>`（当前作用域目标锚点）。目标通道按正文指纹 `content_hash` 与状态三元组 `(goal_id, revision, status)` 分流：新代际（含二级压缩后）仅对未终结目标重锚一次「状态 + 完整正文」，终态直接翻篇不重锚；同代际内正文变化追加合并完整快照，仅状态变化（如外层暂停/取消/恢复）或同目标转终态仅追加 1 行极简状态更新，无变化零写入；无开放回合锚点时退回当轮 `ephemeral_snapshot` 兜底。一级工具卡压缩不递增 `compaction_generation` 也不折叠此类 `prompt-context:*` 条目，因此无需尾部重塞目标快照。

provider 与 surface 同时按实际 generation/client 过滤旧代次/其他客户端说明，payload/source/metadata 必须对齐。加载不授予执行权限，写入成功也不等于模型实际看到，当前契约变化仍由调用入口核验。

<a id="reload-index"></a>
## 能力重读索引（跨压缩提示）

[surfaces](../projection/surfaces.py) 在读取权威上下文后构造 `open_turn_loaded_capabilities`：仅针对当前仍为 `open` 状态的回合与当前 `client_mode`，直接查询 `store.get_turn_entries(kinds=(TOOL_INSTRUCTION_KIND,))` 全量成功写入记录（覆盖已被代次切换滤掉、或被 `working.*` 折叠的条目），支持 `capability_bundle` 的 `loaded_capabilities` 成员索引与旧单条 `capability_id`（旧条目不把说明正文哈希当契约版本），并对照 `_verbatim_visible_source_ids(surface)` 记录当前表面是否仍逐字可见及其版本。

- **状态归属与范围隔离**：历史已加载记录归 MemCore 当前开放回合所有；[memory_projection](../../prompts/context/memory_projection.py)、[tool_context](../../prompts/context/tool_context.py) 与 [composition](../../prompts/context/composition.py) 仅读取该索引并在 `ephemeral_turns` 注入单次请求提示，绝不写入 MemCore 持久历史，也不恢复或拼接被压缩的说明正文。
- **非新指令与防误报**：提示明确标注为非新指令的目录索引（`CAPABILITY_RELOAD_MARKER`），仅覆盖当前开放回合；已关闭回合后的新回合、`current_turn_recovery` 降级分支、其他客户端或已完整可见且版本一致的能力均不提示；预算尾部/头部紧急裁剪移走历史可见组时及时标出缺失，但条目数超过上限时显式声明省略且不将 `capability_list`（全量可用目录）误述为历史已加载清单。
- **真实可用性与权限过滤**：提示前经 `ToolContext.live_loadable_capabilities()` 核对当前 `effective_allow_tool_call`、`execution_allowlist`、实时工具 handler、技能 `required_tools`（统一按真实可发现工具集合校验）与加载工具准入；已撤权或依赖缺失的能力绝不泄露在重读提示中，并以统一入口 `capability_load`（`skill:<name>` / `<tool_id>`）为主提示重读（`load_skill` 仅在可用时作兼容附注）。

## 验证入口

请求侧图片由 `projection/tool_history` 补回，原始字节仍不写入 MemCore。同一开放轮内普通工具批次重建历史时，保留仍能与权威媒体正文唯一匹配的上一批图片；新的图片批次替换旧像素，不累计历史截图。正文不匹配或有多个候选时不猜测、不追加孤立图片。此保留不承诺跨人类轮、重启或压缩后仍有像素，历史加载回执不是当前可见证明。回归入口为 `test_tool_image_retention`。

- `test_tool_trace_anchor`、`test_capability_bundle_projection`、`test_capability_reload_hint`：多文档批次锚点不漂移、完整 `capability_bundle` 单条写入与传递、跨代次/working 折叠/预算头部裁剪重读索引、版本更新、有界省略脚注及撤权/allowlist 权限过滤。

- `test_tool_history_isolation`、`test_agent_model_recovery_runtime`：隐藏 owner、空后缀、工作卡片、材料穿插及真实恢复请求；`test_provider_continuation` 核对清洗后并行批次可续传而真实漂移拒绝。
- `test_memcore_request_projection_replay`、`test_tool_completion_request_guards`、`test_memcore_integration`：严格来源绑定、终局只读回放、记录失败降级及明确 stream_unsupported 同请求兼容。
- `test_assistant_progress_projection`、`test_assistant_history_projection`、`test_question_model_references`、`test_output_protocol_anchoring`：多 provider、清洗、当前/历史一致、同代际 `<line>` 协议切换锚定及已冻结字节不变。
- `test_tool_exposure_memcore`、`test_tool_cabinet_projection`、`test_tool_instruction_snapshot`：同代发布重开、真实变化通知、独立说明写入/去重/隔离/followup/终局折卡。
- `test_turn_requirements_snapshot`、`test_memcore_request_pressure`：请求期背景、工作代次和真实压缩后来源一致。
- 失败命令的卡片提示走同一操作投影：宿主从结构化执行状态写入可选 `trace_metadata.compact_failure_hint`，MemCore 0.1.38 在新生成的失败折卡上呈现。成功、旧冻结卡和完整原回执不变；有提示的卡片仍须通过原节省门槛。[命令侧入口与读回](../../execution/docs/process_and_output.md)。
