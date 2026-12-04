# 请求快照与发布边界

[模块地图](../README.md)给出阶段主线。本篇涉及 [snapshot](../context/snapshot.py)、[tool_context](../context/tool_context.py)、[composition](../context/composition.py) 与 [goals](../context/goals.py)。

## 材料与工具发布

- `prepare_request_materials` 在 PreparedTurn 的 `request_projection_state` 保存材料，读写均深复制；无可写状态时直接准备。键含身份/当前输入、客户端、模式、模型、显式上下文、压缩代际、投影状态与工具契约。普通时间流逝、播放/养成和 cwd 变化不单独刷新；权威历史及工具结果始终沿原接线追加。
- `ToolContext._read_current_exposure` 使用 `request.tool_coordinates` 与真实 actor 决定准入。工作 Agent 默认风格和会话覆盖只改变展示，覆盖与目录历史按 request 自身 profile/session/character 记忆域隔离；渠道发送沿父会话。活动的只读集合与已有 execution_allowlist 取交集。
- `synchronize_exposure` 交给 tools/exposure 冻结 schema/模式/插件稳定块；发布边界按实际回执区分 `compaction_or_inventory_change` 与非权威投影的 `next_request`。新代际重新采样当前权限，冻结不掩盖权限撤销。管理 handler 绑定真实 published modes，待发布选择不产生已发布目录事实。
- `_build_native_exposure` 每次重建清空旧 schema/别名，携带本次 `execution_target` 与模型覆盖检查原生支持；名称及别名从实际 schema 绑定 `CapabilitySelection`。schema 名称集合与提示可见数量都不是授权凭证，执行仍复验。
- `_refresh_sections` 在初始和压缩刷新时统一组装工具/Skill/插件目录、宿主稳定事实和轮次说明。目录版本未变不重复追加；写入后重读失败返回 `projection_refresh_failed`。目录只保留当前客户端/代际的 base 单份与原位 update，历史能力快照前缀在投影边界过滤。

## 执行坐标展示

首次 `_refresh_sections` 把执行 handler 返回的坐标保存在请求期状态，同轮重建继续使用它；新回合从实际选择重新读取。工作 Agent 与非工作会话统一将 `working_directory_prefix` 一行放在稳定背景、历史之前（Responses 中也在 `input` 开头），不展示项目名或 `workspace_id`，不写入 MemCore 历史；仅异常不可用（`execution_coordinates: unavailable`）或凭据环境说明通过 `execution_context` 放进尾部动态块。

这个快照描述当轮展示，后续新源码、命令、登记、委派调用按 [tools 项目定位](../../tools/handlers/project_location.py)的当前项目规则解析。select/close 后的新操作不能被旧提示坐标覆盖；已受理源码/登记 Job 参数及活动命令各自固定，权限独立核验。项目规则由 Agent config 注入，不反复写入普通历史。宿主区段见 [engine_services](../../engine_services/README.md#实例与调用链)。

## 协作房间增量

[Agent 只读增量](../../agent/docs/tool_loop.md#协作房间请求边界)经 `ContextRequest.room_delivery` 单次进入 `composition`，以独立的 `event.room.updates` 结构化文本插入 `post_user` 槽，不改变稳定提示、工具声明及 MemCore 来源映射。每批锚定当前开放回合后缀中的最后一组完整来源，已发块不会跟随新工具结果迁移；如果工作压缩/修复使原锚不再精确存在，跳过失效重放，不尝试插入残缺工具对。房间正文与发言者标识均作为不可信引用，不赋予工具权限。

## 目标代际锚定与一级压缩边界

**目标快照**已从旧的请求期 `post_user` 内存冻结插槽解耦，改为在 [assembly](../assembly.py) 读取 MemCore 投影之前由 [context/goals](../context/goals.py) 统一调用 `reconcile_goal_snapshot`，通过 `prompt-context:goal:<compaction_generation>:<scope_key>:<seq>` 单向追加持久通道锚定（`semanticize=False`、`retrieval_policy=NEVER`），无 MemCore 或无开放回合锚点时退回 `goal_snapshot_ephemeral` 尾块兜底：

- 通过 `engine.goal_service.get_current` 按 request 自身 `(profile_user_id, session_id, character_pack_id)` 读取目标，未装配服务不投影，读异常显式输出 `goal_state_unavailable` 且不泄露数据库路径或异常正文；模型侧 ID 经 `job_store` 映射为 `goalN`，绝不暴露内部 scope 或时间戳。
- 按正文指纹 `content_hash`（`objective / completion_criteria / progress / next_step / blocker / checklist`）与状态三元组 `(goal_id, revision, status)` 分流：跨压缩代际（二级压缩后新代际首轮）仅对未终结目标（`active / blocked / paused`）重锚 1 份「状态 + 完整正文」，已终结目标（`complete / cancelled`）不重锚；同代际内正文变更追加合并后的完整快照，仅状态变化（如外层暂停/取消/恢复）或同目标转终态仅追加 1 行 `GOAL_STATUS_MARKER` 状态更新，无变化零写入以保护前缀缓存。
- 一级工具卡压缩（仅递增 `projection_generation`）只折叠 `tool_use` / `tool_result`，不改前文普通用户原话，也不折叠 `prompt-context:*` 条目；因此不再在尾部重塞目标快照，也不再执行过时的 `turn_requirements_replay` 用户原话重放。领域和资格见 [goals](../../goals/README.md)；非阻塞问题的工具结果正常配对，真实答案由 [questions](../../questions/README.md) 接入原会话。

<a id="workbench-preferences"></a>
## 书桌自定义偏好

[请求选择](../context/custom_prompts.py)使用真实桌面客户端、物理父会话与工作 Agent 身份读取[书桌选择账本](../../jobs/store/custom_prompts.py)。模板不参与请求；只查当前作用域是否设置过偏好，未设置时跳过正文读取与 MemCore 对账。无当前选择且无待结束标记时不添加占位文本。QQ 不读取书桌设置，工作 Agent 不继承父会话选择。

每次构建和预算刷新权威 surface 时，[持久投影](../../memcore_integration/projection/custom_prompts.py)按本次 L2 代际读取生效条目，比较上一份修订与顺序。只在发生变化时往开放回合的末尾追加 `prompt-context:workbench-preferences:<代际>:<namespace键>:<物理选择键>:<序号>`。内容为注明来源的用户级变更，不仿作人类发言、不进入 system、不接入输出协议、工具授权或检索。使用内核已识别的 `material.runtime_context.tool_instructions` 环境封套，让退役条目能按来源组通过压缩验证；这不是一次工具调用或工具加载。无可写回合时仅在这次请求的尾块显示变更，不写入虚构回合。

同代际修改只追加替换或结束的条目，重复请求/一级工具压缩不重锚。新代际、不同物理桌面、其他 namespace（包括复制了原始来源的 fork）和其他客户端的旧块在投影前过滤。新代际只重锚同一书桌选择账本判定仍生效的条目；UI 按同一代际读存储。写入只说明请求材料已准备，不表示真实提供商已收到或遵守。`tests.test_custom_prompt_projection` 覆盖来源、重启、代际、原生分支和无锚点。

## 验证

`tests.test_tool_turn_prompt_snapshot`、`tests.test_tool_cabinet_projection`、`tests.test_tool_exposure_wire` 覆盖同轮前缀、发布与父准入/自身记忆域；`tests.test_goal_prompt_snapshot` 覆盖 `prompt-context:goal` 跨代际重锚、正文/状态分流、一级压缩零重塞与故障安全提示，`tests.test_goal_runtime_integration` 与 `tests.test_goal_continuation_integration` 覆盖真实工具回合与自动续跑。来源绑定与生命周期另见 `tests.test_context_lifecycle_chain`、`tests.test_memcore_chat_prefix`、`tests.test_model_object_references`；工作身份策略见 `tests.test_subagent_policy`、`tests.test_agent_session_runtime`。
