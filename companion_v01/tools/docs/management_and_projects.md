# 工具管理、Agent 通信与项目位置

本专题说明工具 handler 如何把模型参数接到真实身份、领域状态和项目路径。handler 负责准入与模型呈现；目标、问题、主动规则、插件、MCP 和项目状态分别由各自服务持有，不在工具层另设账本。调度与输出机制见[执行与调度](execution_and_scheduling.md)、[结果与完成](results_and_completion.md)。

## 真实身份与管理资格

[agent_room](../handlers/rooms.py) 将当前桌面空间的 `roomN` 复原为内部房间 ID，权限仍按当前主体与成员区间验证；列表和模型回执使用短号。`post` 只有在本次角色/工作唤醒的宿主执行绑定有效时才能省略 `room_id`，其他情况先 `list` 后显式选群。模型 `post` 默认只同步；单条传 `wake_policy="all"` 可在发帖时唤醒全组，不必查询并枚举成员，也不要求房主权限。有 `mentions` 时只唤醒点名对象。`committed` 与序号只证明写入，不代表送达、已读或唤醒结束。

`ToolExecutionContext.agent_session` 是宿主提供的工作身份，模型不能提供 sender、actor 或宿主 run ID。目标/问题/主动规则使用 `memory_coordinates`，工作 Agent 对应自己的 namespace；通信和工作会话集合沿父 owner/profile/session、角色与渠道寻址。原 profile/session/character 字段仍承载授权、材料与人类交付作用域，不能为了统一寻址而将这些坐标互换。

[management_permissions.py](../handlers/management_permissions.py) 的 `can_manage_extensions` 为插件、MCP、Skill 管理核验本次受信操作者：QQ 使用有效数字 `MASTER_QQ` 与当前 `actor_stable_id`，不比较旧 delivery.user_id，不从共享 master profile 推导主人资格；有 QQ 标记时先过 QQ 判断，缺 actor、冲突标记或未知渠道拒绝。正常 `desktop_pet` 使用桌面准入。目标和问题变更也依据当前真实主人 actor，不借旧回复坐标提权。工作 Agent 身份本身既不增加权限，也不自动剥夺原调用资格。

资格与具体动作审批是两道边界。`gate_extension_mutation` 读取 extensions family 的当前策略，disabled 返回 blocked，ask 才查精确 grant/创建审批；批准绑定 capability、action_id、会话、规范化参数 fingerprint 与真实授权 profile，不能把一次批准泛化到不同参数。审批创建失败须报告没有可处理请求。

- [ManageExtensionToolHandler](../handlers/extensions.py) 的 list/market 之外动作均经过该 gate，包含 test_source 和 staging；市场候选用精确 digest，安装用 stage_id 与明确权限集合。构建、探针及原子安装/激活归[插件服务](../../plugins/README.md)。
- [McpManageToolHandler](../handlers/mcp_management.py) 的 list/discover 不创建修改审批，其余动作经 gate，所有动作仍须管理资格。连接和审批归 [MCP](../../mcp/README.md)，展示归工具 exposure；管理 schema 不接受 activation_mode/pinned_tools。`load_mcp` 加载当前目录，`invoke_mcp` 在准备阶段转到精确能力，不能借兼容入口绕过目标的准入。
- Skill validate 与 publish 的区别及手册来源见[Skill 地图](../../skills/README.md)，publish 仍经过真实资格和动作审批。

## 目标与非阻塞问题

2026-11-02的[动作接口交付记录](../../../docs/archive/tool_workflow_contracts_202610/action_tool_contracts_20261102.md)按历史留存，保留首轮失败、夹具修正及当时未部署；使用规则由本专题与领域地图维护，不将旧成绩当本轮在线验收。

[goals.py](../handlers/goals.py) 的 `ManageGoalToolHandler` 和 [questions.py](../handlers/questions.py) 的 `ManageQuestionToolHandler` 使用唯一动作字段表与公开 ToolSpec，`argument_error` 返回具体字段及改法，不静默吞掉不适用参数。读写交给 [GoalService](../../goals/README.md) / [QuestionService](../../questions/README.md)，handler 不接受模型声明的 profile/session/actor。

目标 get/list 只读自身 scope；已有目标变更交原服务做 expected_revision CAS、终态和历史校验。create 的 changes 可初始化完成标准、进展、下一步及清单；pause/resume/complete/cancel 将附加 changes 与动作状态一次提交，相冲突 status 拒绝。清单勾选不推导完成，complete/cancel 为不可重开终态。

目标 `active` 是持久意图，`execution.armed` 是本进程继续资格。成功非 get/list 写入且返回 active 时尝试 arm，其他状态 disarm，读取或失败不重新武装；arm 仍需可信 actor、会话引用、有效 turn token 和运行端口，保存成功可同时返回未 armed。停止、暂停或重启后不从一条 active 记录自动恢复授权；next_step 和清单不授予工具权限。生命周期与恢复边界由目标领域持有。

目标 handler 直接从领域 payload 生成 `CapabilityResult`，不解析 followup 文本。program 消费者使用同作用域 goalN 引用并保留完整公开 DTO 与 `auto_continue_available` 兼容字段；底层桌面/领域 DTO 的完整 ID 不变。业务失败仍是错误结果，保存成功不推导 armed。

问题 publish 还检查接收端与真实活跃委派：

- 无接收端返回 unavailable 且不创建；成功立即返回 pending、displayed=false，仅证明持久受理，不证明展示、阅读、同意或回答。
- 活跃 delegation 由宿主注入 callback 查询当前 Job 来源及 queued/running 状态，不能按模型参数或子代关系猜测；独立 dialogue 工作会话可沿原规则发布。委派中的问题通过显式 Agent 消息交协调者汇总。
- update/withdraw/close 使用 CAS；withdraw/close 只结束 pending，不制造用户答案，也不提供重开入口。真实回答从人类输入链受理，accepted / delivery 状态不是模型消费或工具审批。

模型输入输出的 `goalN/questionN` 在当前真实 `memory_coordinates` 下由同一 HostJobStore 持久解析/分配，旧完整 ID 沿原领域处理。仅转换声明的引用字段，不替换用户正文或选项 ID；未知短号明确失败并提示 get/list，不能猜 ID 重试写入。list 是分页索引，get 返回完整业务内容；变更及冲突只呈现引用、revision/status 和必要执行/失败事实。

问题 get 默认 standard 保留正文、选项、真实回答、必要投递状态及原因，省时间和原调度 receipt；仅 get(detail='full') 恢复时间与诊断 receipt。模型复制不改变原 Store/HTTP/UI DTO；目标 `_public_goal`、问题 `_public_question` 的原 DTO 接口保持领域 ID。回执瘦身不代表丢弃证据或已消费回答。

## Agent 通信与会话管理

[subagent.py](../handlers/subagent.py) 的 `SpawnSubagentToolHandler` 登记/复用持久工作会话，可省 task、无需项目；有首条 task 时通过同一 `AgentMessageService.send` 受理输入。空建会话不请求模型。登记幂等身份含发起 Agent、原输入与 invocation，两个 Agent 使用相同原生调用 ID 不会变成同一会话。默认目录只在新操作准入解析，继续已有 Agent 保留自身绑定。

[agent_messages.py](../handlers/agent_messages.py) 的 `AgentMessageToolHandler` 使用可信 Context 构造发送者和 scope，调用[消息服务](../../conversation/agent_messages.py)：

- send 成功表示输入已受理，不等待收件人模型完成；普通最终正文留在当前人类会话，需要内部汇报时显式 send。
- 新消息提供稳定 ID 或唯一名称；重名返回候选。reply_to 指向收到的 Agent 对话消息，由服务确定原发件人并关联答复；省略目标正常，显式冲突拒绝。迟到答复可进入同一会话的新运行。
- memory_only 双向只记录，不唤醒、不标已读。artifact_handles 用于内部材料交接；send_file 则交给绑定人类渠道，两者不互相替代。
- read 查询真实 receipt；模型保留完整 reply.messages，仅省重复的 reply.text 别名，不标已读、不消费完成、不截短合法答复。消息幂等身份绑定发起者、原输入和调用 ID，内容冲突归持久层判断。
- send 默认继续请求模型；显式 finish_turn=true 且真实成功受理，才允许发送者参与共同静默终局。read 不支持该参数，失败和同批其他结果仍按消费者需求处理；参数不传给远端、不改变权限、不等待远端完成。终局仍过工具配对、停止/插话和 MemCore 边界，见[共同续接](results_and_completion.md#共同续接与静默终局)。

`ManageSubagentsToolHandler` 的 list/view/history 读取同角色共享集合、公开过程与真实回执，不要求 Shell，也不请求模型。list 默认隐藏已归档，`include_archived=true` 可包含；archive/restore 用 `agent_ids` 批量修改工作台同一份显示偏好（最多50个），不要求任务停止或报告已消费，不修改历史/项目/任务/完成回执。桌面按当前父集合修改，QQ 仍核验真实发起者或主人；工作 Agent 仍用物理父 owner，不改自身记忆域。归档后稳定 ID 和唯一名称仍能 view/history/restore/继续，归档同名仍参与歧义判定。delete 才另查运行停止与交付结算，不删除项目文件或独立分享的结论。工作 Agent 使用同一集合，不另造多层子树；继续输入使用 spawn(agent_id) 或 agent_message。领域主线见 [Agent 地图](../../agent/README.md)。

## 主动规则与插件调用

[initiative.py](../handlers/initiative.py) 将规则操作交原服务与 scheduler，自己不评估到期条件或运行模型循环。作用域用当前 `memory_coordinates`；`_wake_context` 只从可信 Context 捕获 actor/auth、父坐标和签名引用，公开投影剥离宿主 metadata。decide 默认绑定本轮宿主 initiative_rule_id / decision_id，不因另一条唤醒后来排队而改写其备注。非 chat 活动的 run 交已绑定活动服务进入原会话提醒队列，并保留主人私聊及 invocation 守卫；更新/删除/停用撤回旧活动决定，排队的新唤醒仍由执行前守卫复核。goal_id 只关联本 scope 目标，不恢复目标或授予继续资格；goalN 仅在公开 rule/rules 副本转换，原 state_updates/数据库保留领域 ID。机制归[主动规则服务](../../initiative/README.md)。

[plugins.py](../handlers/plugins.py) 的 `PluginCapabilityToolBridge` 提供当前 capability binding 与短组合 service_scope；普通插件调用经过 [AdapterCapabilityToolHandler](../handlers/adapters.py) 的规范化、审批与 execute_admitted，仍核验真实身份及当前 binding liveness，旧 handler 引用不代表当前调用权。插件运行、取消、产物与发布的权威见[插件地图](../../plugins/README.md)。

固定 QQ 回复消费入口 `PluginCapabilityToolHandler.execute_reply_tts` 只接受 tts/synthesize/v1、QQ program 消费者与完整非 global 会话；它不发布给模型 schema 或插件 IPC，也不接受免审布尔参数。此专用回复路径复用 liveness、owner-only、原 schema 和 execute_admitted，并保留 Broker 的租约、预算和取消；普通 execute / 服务调用仍走原审批。不要把这一固定消费入口泛化成插件免审权。

## 项目位置与准入冻结

新建工作 Agent 的可选 `inherit_context` 与项目绑定分开：它要求[宿主签名与派发前原生记忆切点](../../agent/docs/subagents.md#新建会话时复制派发前记忆)，不能续接到已有会话，不替代新任务本身的工具授权。

[project_location.py](../handlers/project_location.py) 的 `project_scope` 使用真实 actor 做原 catalog 授权，仅以稳定 Agent ID 分离当前选择；`default_project_location` 只解释位置，不执行文件访问或增加权限：

1. 工具显式 workspace_id/cwd/绝对 path 先按各入口处理，仅覆盖当次操作；未显式覆盖时，已有 `TaskExecutionScope` 的工作目录优先。
2. 其余新操作读取当前会话或 Agent 的项目选择。没有选择时用 Agent 原始绑定目录或普通执行根；没有配置项目服务的执行入口保留 Context working_directory 回退。
3. 提示中的工作坐标是该请求的展示快照，不覆盖后续 select/close。提示读取使用 allow_missing_actor=false，作用域失败显示不可用；缺群 actor 的宿主业务续接可沿原规则回执行根，但不因此取得项目目录权限。

[project_workspace.py](../handlers/project_workspace.py) 的 `_operation_location` 共用于检查/写入/补丁，保留 workspace/cwd/绝对 path 冲突诊断。绝对搜索路径只有实际为目录时才作 cwd，单文件由同一 provider 授权父目录并保留文件选择。provider 安全路径、catalog scope 与输出授权分别核验，位置解析成功不是权限批准。

`_ProjectWorkspaceHandler.admit_execution` 在 managed Job 准入将源码操作固定成显式 workspace_id 或已授权实际 cwd/path，不做读写；path 登记/发送也在原准入固定位置。manage_project_workspace 自身执行时改变当前选择，不预先冻结该动作；run_command / spawn_subagent 属于直接生命周期工具，在自身调用边界固定。已排队/运行任务和已有 Agent 不随父选择漂移，新调用才读取新选择。

## 源码检查、版本与分页

实际文件操作归[项目工作区服务](../../project_workspaces/README.md)。工具侧 `ProjectInspectToolHandler` 把可执行 next_call 渲染进模型正文，并在 envelope 保留同一 continuation；只检查内部字段不等于模型确实能继续读取。

program 消费端另从本页源数据生成结构化 `CapabilityResult`：read 的 `lines` 含 1-based line、0-based column、text 和行末 complete；整个请求范围的 complete 与文件 EOF 分开，下一范围调用在 diagnostics.next_range_call。list/search 的 entries 含 index/value；超大单条目以 index/json_fragment/offset/next_offset/complete 无损分页，按 index 拼接后 JSON.parse，不解析模型展示正文。program 条目页使用独立指纹，不能借模型展示页游标切换坐标。continuation 携带 type，交 tools.call 的 arguments 时去掉 type。

目录管理、write/edit/apply_patch 直接从服务操作 payload 生成结构化回执，并复用公开 revN 转换。补丁文件输出必须带 sha256 或 revision，不为程序放宽为任意成功字典。取消与拒绝也有真实结构化错误；普通模型正文及分页格式保持原样。验证见 `test_orchestration_native_results`、`test_project_workspace`、`test_project_default_cwd`。

- rev 引用绑定原路径及 SHA-256，写入前恢复原 hash 交原服务 CAS；引用作用域/路径不匹配明确拒绝。分页 page 另绑定工具、选择参数与源码指纹，源变化拒绝旧页，不能用位置指纹取代源码 revision。
- `_bind_page_location` 用实际 workspace_id 或 effective_cwd/path 固定续页及 next_range_call；别名、相对 cwd 和绝对文件输入均规范到实际位置。`inspection-location-v1` 将根与相对路径纳入指纹，内容相同的另一个目录也不能接走原 cursor。
- envelope.complete 只表示请求范围结束，reached_eof 才表示文件尾；未到 EOF 可提供不携带上一范围 cursor 的 next_range_call。remaining_lines 在 partial_line 时包含当前未读完行。
- `_page_byte_budget` 将页头、选择参数及续读开销计入 64 KiB 契约，正文分别有 50,000/32,000 字节上限并预留 4 KiB 游标/页尾。共享 `paged_reading.slice_page` 优先完整行，超长行/条目以字符偏移无损续读，entry_partial 明示部分条目，不按字节拆坏 Unicode/CRLF。
- 搜索实际匹配与跳过边界归服务。可选 rg 只筛原字节候选，字面匹配仍由字符串规则核验，正则/大小写分支保留原引擎；不可用或失败报告必要回退原因，不把 rg 错误当无匹配。
- `_coalesce_search_context` 在模型分页前合并同文件重叠上下文，但每个命中仍占一个 entry，保留 line/column 与不同列的长行片段，不按正文值删除不同位置证据；原 matches、计数与源指纹不改。`search-context-union-v1` 区分投影位置，旧游标明确 stale_cursor。
- 搜索将真实 cancel callback 交服务；中途取消报告 search_cancelled，不声称完成或从未执行。补丁预检失败不写入；提交失败尝试回滚，rollback_failed 时必须检查 failed_paths，不能声称全部恢复。
- `write_file`、`edit` 与 `apply_patch` 在准入和直调 `execute` 均核验原始参数类型而不做隐式 `str(...)` 强转：`write_file` 拒绝 `null`/非字符串 `content`（同时保留合法空串 `""`）并拒绝非法 `mode`/`expected_revision`/路径类型；`apply_patch` 对空白或非字符串 `patch` 返回明确 `argument_error`，并对 `expected_files` 的字典类型、非空路径键与 `revN`/64 位 SHA-256 字符串值严格校验。
- `expected_files` 的键若带一对冗余外部字面引号（`"..."` 或 `'...'`），且补丁正文确实声明了去引号后的路径，则在准入与直调一致地安全归一化，避免模型无意义重试；没有正文依据的非成对引号、空路径和真正含内部引号的合法文件名保持原样或明确拒绝，不做泛化 strip。
- `edit` 是单文件字面替换入口：`path` + `old_string` + `new_string`，默认要求 `old_string` 唯一匹配，`replace_all` 可选，`new_string` 可为空串以删除文本；`expected_revision` 可选，省略即普通编辑，传入时才做并发版本守卫。找不到或匹配多处均返回 `suggested_read`（真实 workspace_id 或 cwd）与恢复建议；CRLF/LF 在模型复述文本时可安全对齐，未触及的换行、BOM 与字节保持不变。
- `edit` 的定位按严格到宽松递进：先逐字匹配（含行尾约定与转义文本还原），再按整行比较行尾空白、整体缩进与内部空白；命中后按文件既有缩进与换行重建被替换块，并在结果里用 `matched_by` 说明用了哪条规则。宽松匹配同样要求唯一位置，多处命中仍报 `old_string_not_unique`，不会静默择一。`write_file` 负责整文件写入，`apply_patch` 负责多文件、增删与改名的结构变更。
- `edit` 与 `apply_patch` 由 `edit_file` 与 `apply_file_patch` 更名而来；旧名在 `tools/protocol/names.py` 保留为入口别名，使已保存的工具偏好与历史调用记录继续解析到新工具，不再作为新调用名对外提供。

## 修改与验证

- 当前 actor 与管理资格/精确审批：`tests.test_agent_message_authority`、`tests.test_extension_management_eligibility`、`tests.test_extension_management`、`tests.test_mcp_host_manager`、`tests.test_skill_runtime`。
- 目标/问题字段、CAS、作用域、armed、接收端/委派、standard/full 与原 DTO：`tests.test_goal_tool`、`tests.test_goal_continuation`、`tests.test_question_tool`、`tests.test_goal_question_references`；Native→Jobs→handler 与真实隔离 HTTP 入口见 `tests.test_goal_managed_invocation`、`tests.test_question_managed_invocation`、`tests.test_goal_runtime_integration`、`tests.test_question_runtime_integration`。
- 通信配对、完整答复、幂等、整批静默与共享管理：`tests.test_agent_messages`、`tests.test_agent_message_batch`、`tests.test_agent_message_continuation`、`tests.test_subagent_shared_conversation`、`tests.test_subagent_artifact_delivery`；固定 TTS 例外见 `tests.test_qq_reply_tts_admission`、`tests.test_plugin_owner_permissions`。
- 主动规则、唤醒归属与目标短号：`tests.test_initiative_rule_tool`、`tests.test_initiative_lifecycle`、`tests.test_goal_reference_outlets`。
- 当前选择/显式覆盖/真实 queued 准入/活动命令不漂移：`tests.test_project_default_cwd`、`tests.test_subagent_engine`、`tests.test_execution_output_handoff`。分页来源、版本、UTF-8 预算和模型正文：`tests.test_project_location_consistency`、`tests.test_project_tool_feedback`、`tests.test_project_search_context_noise`、`tests.test_tool_followup_paging_contract`。

这些是改动相应机制时的行为验证入口；本轮文档校验范围由交接记录另行说明。
