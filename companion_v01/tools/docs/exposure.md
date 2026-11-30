# 能力选择、展示与执行绑定

本专题说明工具如何进入当前目录、何时发布到模型，以及为什么已展示或已绑定不代表执行许可。ToolSpec、调用来源与短引用见[契约与协议](contracts_and_protocol.md)，整体入口见[工具地图](../README.md)。

## 选择与状态归属

[resolution.py](../exposure/resolution.py) 的 `resolve_capability_selection` 结合当前宿主、客户端、身份、域与权限建立 `CapabilitySelection`，保存本轮工具名、schema 名、实际 handler、执行回执与范围。`build_capability_snapshot` 借 [context.py](../exposure/context.py) 判断附件/材料种类；[registry.py](../exposure/registry.py) 的 `CapabilityRegistry` 复用既有依赖选择 schema 与 offer；[modules.py](../exposure/modules.py) 的 `build_default_modules` 使用 [models.py](../exposure/models.py) 的快照/模块类型组合当前能力。展示层没有另一份能力注册表或任务台账。

`resolve_tool_handlers` 有选择时直接读同一批 handler 身份，无选择时只调用一次 resolver。带客户端的执行查找沿 raw selection，避免先组装又丢弃投影后重建动态对象；无客户端的管理查询保留原展示投影规则。`restrict_capability_selection` 保持授权上限，不因初始清单、加载或模式更改扩大集合。

桌宠快照在 `build_capability_snapshot` 读取材料工作台的实时 `capability_inventory`，只消费四个类型存在性布尔值；其他渠道不触发这条工作台探测，服务缺失或探测异常保持空事实。探测不读取文件正文，也不把 `files_scanned` 当总文件数；早停、预算和路径/符号链接检查见[材料工作台](../../materials/docs/workspace.md#目录遍历与分页)。存在性只是展示输入，不授予路径访问或工具执行权。

模块组合中 `COMMON_TOOL_NAMES` 提供 agent_message、manage_subagents 的共享通信/查询，spawn_subagent 仍需执行能力准入；工作 Agent 过滤父会话专属管理入口。agent_message 不执行 Shell，目标与操作者由消息服务核对；handler 登记仍需进入真实模块选择。项目执行分组预先提供 send_file，不要求已有生成物，保证授权冻结后本轮新作品仍可登记交付；工具只准备材料，实际发送归渠道。桌面 manage_question 在模块中可见后，执行时仍核验真实接收端与委派资格。

[prompt.py](../exposure/prompt.py) 的 `build_native_tool_round_instruction` 由引擎提示接线调用，只描述实际附带工具；模型工具声明的权威仍为本次 selection 与实际原生 schema。

## Provider 与 offer

[providers.py](../exposure/providers.py) 在同一次选择中构造现有插件、MCP、Python adapter，resolver 和查找复用该批对象。MCP adapter 构造使用共同的传输/入口判断；非法配置不创建 adapter，合法 adapter 的构造异常继续上报，不伪装为没有能力。协议、凭据与会话传输由 [MCP](../../mcp/README.md#传输与凭据) 和[能力适配](../../capabilities/README.md#mcp)负责，实际执行归 Broker/领域服务。

[offers.py](../exposure/offers.py) 的 `ServerLocalOfferIndex` 只缓存 server-local offered 观察，按工具、用户、会话和渠道分区。同一 handler 代次/同 scope 的并发调用共享一个在途探测，不把“尚在检查”当成不可用；探测与等待都在索引锁外，不阻塞其他 scope/工具。就绪与不可用结果各有 TTL。

`register`（含同对象重新登记）及 `replace_handlers` 换代/移除会清缓存并立即释放旧等待者为不可用，迟到结果不能写入新代缓存。显式 offered 配置事实可独立于瞬时 readiness，否则沿 enabled/ready 契约；探测异常报告未 offered。该缓存不是执行许可，也不代替派发前的实时准入。

## 初始模式与会话覆盖

[initial.py](../exposure/initial.py) 的 `INITIAL_TOOL_MODES` 是精确 ID 清单，任务基础工具 resident，未列入者按 `DEFAULT_EXPOSURE_MODE` 为 on_demand；内置、插件、MCP、工作 Agent 共用同一版本与规则。`resident_schema_names` 在授权内为裸选择缺失的模式补齐，不覆盖已经解析的 on_demand/catalog_only。清单只作用于已准入工具，不注册或授权工具；修改默认值须核对会话覆盖与发布边界，不能热改已发出的 schema。

三种模式：resident 为原生声明，on_demand 为日常短目录，catalog_only 仅在总目录中可发现。模式不等于权限，收起不是停用或卸载；合法已知 ID 可直接 capability_invoke，capability_load 也不要求先升档。

[session_preferences.py](../exposure/session_preferences.py) 把覆盖保存在原 toolExposure authority 的 sessionSelections 分区，以宿主真实 profile/session/character 三元组的 hash 定位。落盘 profile 仍来自原工具坐标，身份/hash 不进入模型反馈；模型参数不能替换作用域。分区沿工具目录的物理会话，桌宠和 QQ 即使共享主人记忆 namespace，也不自动同步展示选择。工作 Agent 使用父坐标准入、自己的坐标保存，不能修改父或兄弟选择。

`read_session_preferences` 只读；`update_session_preferences` 的 set/reset 复用 [tool_exposure_config](../../capabilities/configuration/storage.py) 的原锁与原子写，不推进 profile revision。UI 请求携带会话内容生成的不透明 revision，在锁内比较，冲突不写；同选择无覆盖变化且无需兼容归档时不写盘。set 精确覆盖指定 ID；reset 仅移除此会话指定或全部例外，不清兄弟会话。

[preferences.py](../exposure/preferences.py) 的 `read_initial_preferences` 读取共享基线，profile 只另提供独立发现搜索开关。历史 profile 显示字段不参与运行期模式计算；读取不迁移。首次显式会话写入在原锁内通过 `retire_profile_display_fields` 保留旧字段精确恢复副本和已有 sessionSelections，恢复数据不进入公开 DTO。旧用户级显示 payload 明确拒绝；陈旧全量保存不能丢恢复副本、覆盖其他会话或复活旧字段。恢复副本迁移本身可能产生 changed，即使本次覆盖相同。

[skill_preferences.py](../exposure/skill_preferences.py) 为 Skill 三档曝光提供 `skill:<name>` typed ID 规范化、共享会话存储入口及 `resident` 完整依赖闭包投影：
- 所有 Skill 初始默认为 `on_demand`，永不伪装为原生工具声明，也不增加权限；与工具覆盖共享同一 `sessionSelections` 字典与 `session_revision` CAS。
- `update_session_preferences(..., target_kind=...)` 支持 `"tool"` / `"skill"` / `"all"` 分组无 ID `reset`：工具控制中心与 Tool reset 不误清 `skill:*`，Skill reset 不误清工具；统一 reset 全清。
- `bind_cabinet_handler` 将当前可信 `memory_coordinates` 的 `skill:*` 覆盖绑定到 `CapabilitySelection.skill_exposure_modes`，不通过 handler 私有属性探测 scope。
- `project_resident_skills` 复用 `planner.plan_capability_load` 构造完整闭包，任一依赖缺失或超出 `DEFAULT_LOAD_MAX_BYTES` 整次 `rejected`，严禁发布残缺 `SKILL.md` 正文。
- `engine_services/tool_capabilities.py` 在 `load_skill` 或 `capability_load` 就绪时渲染 Skill 三档；若 `resident` 闭包失败，省略常驻包并保持 `catalog_status="ready"`（同时在 `round_context` 的 `【能力目录状态】` 显式报错），避免 MemCore 保留旧目录快照导致撤权正文残留。相关测试见 `tests/test_skill_exposure_preferences.py`。

## 发布与目录事实

[projection.py](../exposure/projection.py) 的 `project_selection` 从当前已准入集合投影目录与公开契约；`ToolContext._read_current_exposure` 在工作默认之后应用真实坐标的会话覆盖。`freeze_for_projection` 通过 [MemcoreCatalogMixin.resolve_tool_exposure_snapshot](../../memcore_integration/projection/catalog.py) 维护持久发布基线，原生契约与 modes 一起发布，不把 desired 直接当 published。

- 普通升降档在同一压缩代次保持已发布模式，下一次重建生效。当前合法能力集合或公共契约指纹变化则在下一 provider 请求重建，并兑现待发布选择。
- 原生分区由目录 scope 与 publication_version=2 确定，不读取旧偏好版本；该分区快照包含完整 modes，不以两档推断 catalog_only，不修补旧版快照。
- 一般同 namespace/代次/内容的基线可复用一次读取；带 inventory 的发布必须读取同代持久追加链，不能按 desired 内容缓存，否则 A→B→A 会复活旧模式。重启与 service 读数共用这份 authority。
- `apply_published_contracts` 优先保留本轮已构造的发现入口，仅当冻结声明包含当前缺失的发现入口时才构造备用目录，避免无用的 Skill 包复扫；不跳过当前选择、Skill 校验或执行时实时准入。
- 插件高优先规则撤销和记忆模式撤销保留显式安全例外，不以等待压缩继续沿用已撤销规则。
- 桌面内置协作工具 `tool:agent_room` 默认 `on_demand`（未进群零常驻 schema 开销）；当当前桌面会话存在至少一条活跃 `room_memberships` 或本回合由房间唤醒触发且未设置显式 `manage_tool_exposure` 覆写时，`ToolContext._read_current_exposure` 经 `projection.py` 的 `auto_promoted_tools` 在新回合边界自动提升为 `resident` 原生声明（已冻结回合中途不改 schema 前缀）。验证 `test_collaboration_agent_room_tool`。
- 授权目录坐标与提示记忆坐标不同时，冻结 scope 另含真实记忆域，两个 Agent 不能因父目录相同复用持久 source_id。快照只存公开 ToolSpec、摘要与不透明版本，不保存 handler、凭据或运行配置。

`ToolContext._refresh_sections` 通过 `catalog_state` 从已发布模式、实时目录、Skill 和插件说明派生目录事实。只有 on_demand 逐项出现在日常短目录；resident 不重复描述，catalog_only 的增删/契约变化不触发逐项日常通知，但 list/load 仍查真实目录。修改 hidden 表示要同步 MemCore `_catalog_changes`，避免漏掉其他工具真实退出与契约变化。无变化不追加目录事件，也不在回执后注入第二份“当前持有列表”。

## 加载与管理入口

[discovery.py](../exposure/discovery.py) 的 `CapabilityDiscoveryCatalog` 从当前选择提供搜索、列表、契约回读与实际目标查找；[definitions/discovery.py](../definitions/discovery.py) 提供统一参数定义。`build_capability_discovery_handlers` 每次建立投影时绑定固定发现/管理入口，不把管理入口混入业务候选目录；它们不能被自收起。`capability_list` 与 `capability_search` 统一混合返回 Tool 与通过当前工具准入的 Skill（短项含 `kind: "tool" | "skill"`），支持可选 `kind` (`all`/`tool`/`skill`) 筛选；是否可见或加载 Skill 遵循现行宿主权限边界：`execution_allowlist` 显式给定且不含 `load_skill` 时拒绝（如 `shopkeeper` 服务域），而 `execution_allowlist is None` 时即便未注册 legacy `load_skill` handler 也可经 `capability_load` 发现并加载 Skill，`CapabilityDiscoveryCatalog.restricted(None)` 不误删 Skill。

`ManageToolExposureHandler` 由 `bind_cabinet_handler` 在 ToolContext 完成发布后绑定可信 memory 坐标、storage profile、published modes 和真实发布边界。无可信绑定时明确不可用。`manage_tool_exposure` 通过 `skill_preferences` / `session_preferences` helpers 统一规范 `tool:<id>`、`<id>` 与 `skill:<name>` 的 `get`/`set`/`reset`（变更不授予新权限，Skill 仍须满足工具准入与现行 allowlist 约束）。set 的所有目标必须在实时目录，整批未知 ID 拒绝、不部分保存；get/reset 可处理已保存但已下线覆盖；升档时若附带的 `capability_bundle` 整包加载被拒绝（如超预算或依赖缺失），偏好保存保持成功不回滚，回执必须显式返回 `accepted_ids=[]`、`load_status="rejected"`、`load_reason` 与 `load_recovery_hint`，且不写入正文文档。

短目录使用 SDK 的 `display_name` 作为用途标签；SDK 没有独立 short_hint 字段。搜索仍匹配完整 description，加载保留完整契约，不截断条件或限定语。目录版本仅用于内部游标校验，普通回执不输出完整摘要哈希。

get/set/reset 的回执只报告本次相关 override_mode、published_mode、effective/note、changed 和发布边界；普通升降 effective 为 next_rebuild，无变化为 unchanged，未知档位不猜。加载或升档所需完整说明通过 `ToolExecutionResult.tool_instruction_documents` 交原批次 postlude，再由 [MemCore 说明物料](../../memcore_integration/docs/projection.md#instructions) 独立发布；工具回执只报告 accepted_ids、缺失 ID 与下一步调用指引，不重复完整 schema/guide 或内部 pending_record 状态。受理不等于已写入或模型已消费，真实写入失败阻断对应 postlude 并保留原因。加载不修改权限或展示模式，也不为缺实现制造成功。

统一加载由 [planner.py](../exposure/planner.py) 规划：工具 ID 兼容原精确 ID，Skill 使用 `skill:<name>`；工具依赖的操作手册须显式声明，不反查所有业务 Skill 的 `required_tools`。Skill 主文、required_tools 和显式手册依赖递归去重，作为单条 `capability_bundle` 一次发布。默认预算为 524288 字节（512 KiB，`DEFAULT_LOAD_MAX_BYTES`）；未显式传入 `load_max_bytes` 时（包括 `project_resident_skills` 与 `capability_load`）读取宿主进程环境变量 `AKANE_CAPABILITY_LOAD_MAX_BYTES`（仅接受正整数字符串，修改宿主进程环境生效，非 UI 设置且回执/文档不公开环境值；非法或 `<= 0` 配置整次拒绝为 `capability_load_budget_config_invalid`，不得静默放开预算）。依赖不可用、权限不足、内容读取失败或整包超过 UTF-8 字节预算时整次拒绝，不拆包、不截断正文；references 仍按需读。工具接口以完整 TypeScript 视图呈现，JSON Schema 仍是执行校验权威。旧 `load_skill(name)` 主文入口委托同一规划器，不能绕过依赖或预算拒绝；资源入口保持包内安全路径校验。验证见 `test_capability_bundle_projection`、`test_skill_runtime` 和 `test_skill_runtime_acceptance`，覆盖真实 handler→tool trace→MemCore→provider 投影，不以手造回执替代加载链路。

展示发布的阶段先后见[11-02对齐实施](../../../docs/archive/tool_protocol_presentation/tool_exposure_publication_alignment_execution_plan_v1.md)与[11-03统一实施](../../../docs/archive/tool_protocol_presentation/tool_presentation_context_unification_execution_plan_v1.md)。前者即时升档、profile-revision和回执保用法被后者取代；历史成功数、未处理失败与受控服务fixture各有范围，不等当前provider缓存命中或生产安装。当前状态和验证以本专题为入口，不按旧票据重做迁移。

## 绑定与执行复核

[contracts.py](../exposure/contracts.py) 的 `ContractBoundHandler` 分离冻结展示与本次执行。`contract_snapshot` 的 fingerprint/contract_ref 只描述该作用域的披露契约，不是授权或执行 gate。`bind_for_execution` 在调用准备/按需路由时解析一次当前 handler，bound copy 的 tool_spec/元信息使用当前实现；未绑定视图仍显示冻结 spec。

批调度的 `bind_for_scheduling` 用宿主持有的 CapabilitySelection 为同次调用先绑定当前实现，把 bound copy 写入本调用 resolved_handlers 的实际名称 key（包括旧 snapshot 别名），preparation 复用它。共享选择、allowlist、tool_names 和已发布 schema 不变；没有可信 carrier 时保守串行，异常交原拒绝链，不根据旧 read 契约推测新 effectful 实现。

已绑定 `retain_invocation` 只保留同次实现与生命周期，不再次完整组装目录；正常/异常路径都由原调用方 release。保留引用不是授权：`admit_execution`、`execute`、`execute_admitted` 经 `_bound_for_call` / `availability_error` 重新读取当前准入并核对 provider grant，之后仍执行 handler 自己的权限、MCP runtime epoch 与桌端 Broker 租约校验。实现被替换不改已绑定调用，停用或撤销必须拒绝；resolver 抛错与目标缺失分别报告 capability_resolution_failed 和 capability_not_available，不能把宿主故障写成权限变化。

普通直接/按需调用保留绑定与派发前现态两次完整解析；不把多来源且没有统一撤销版本的状态缓存为执行许可。ToolSpec 的当前读写属性供调度共用，见[定义与属性](contracts_and_protocol.md#定义与属性)。

`route_invocation/_route_target` 把 capability_invoke carrier 转到实际目标，保留原模型调用 ID、名称、完整外层参数、receipt 与选择；外层宿主调度字段和内层业务 arguments 是两个命名空间。`route_mcp_invocation` 先转换兼容 carrier 再还原模型 wire，background 不得丢失或混入目标业务。修改 carrier 要一起核对 scheduling_parameter、schema、preparation 与原生配对，provider 真实策略不因路由变化绕过。

## 控制中心与服务读数

[service.py](../exposure/service.py) 的 `read_exposure_state/save_exposure_state` 由 [catalog 路由](../../routes/capabilities_runtime/catalog.py) 使用，沿请求 client_mode 解析实际选择，省略时保留桌宠默认，未知模式拒绝，QQ 不强制当桌宠。

每条记录分别读当前已发布 modes 和会话目标覆盖，按是否已有基线、待发布选择、模式差异与契约差异合成一次 pending 判定；pendingReason 与它一致，集合变化为 next_request，普通模式变化为 next_rebuild。preferences 返回所选会话覆盖与内容 revision，不暴露旧用户级显示配置或把固定发现入口混入业务表。保存成功后才重新读取实际状态，不维护第二份 handler 登记。非 MemCore 路径沿现有立即投影契约，不假称持久冻结。

控制中心单工具/来源组都用 set 与精确 ID 写明确选择的会话，reset 只清当前选择的例外；同模型管理共用存储和发布边界，不能借 UI 写父/兄弟会话或把期望模式当已发布。

## TypeScript 接口视图

[typescript_view](../exposure/typescript_view.py) 是纯渲染层：从权威 ToolSpec / JSON Schema 派生模型可读声明，不更改执行校验契约或原生工具的协议形状。必填、枚举、nullable、数组和对象结构保留为类型，正则、长度、数值范围与条件等 TS 无法直接表达的限制保留为注释；未知返回值是 `unknown`，不编造 DTO。生成函数的返回视图为 `ToolCallResult<T>`：`T` 对应成功时 `.data`，统一信封的 `status/kind/task_ref/error/continuation` 与 `.artifacts[].handle` 仍可见；登记产物引用独立于业务值，不假定业务 `.data` 含有 `managed_artifacts`，也不以产物登记声称已交付。具体异步等待由 `tools.call`/`tools.wait` 负责。动态调度字段由调用方先传入 `scheduled_tool_spec`；远程 `$ref` 不联网读取，无法解析时明确标注 `unknown`。渲染器保留原说明文本，长指南外移由工具 owner 另行处理，不在此层静默删说明。

原生 resident 声明由 `protocol/schema.py` 调用 `render_tool_output_description`，复用同一 JSON Schema→TS 渲染器，将仅含返回值的说明追加到原用途描述中；不重复输入、元信息、完整信封定义或操作手册。无输出 schema 明确 `unknown`。该附录仅为 provider 展示投影，不写回权威 spec 或 `capability_load` 正文，重复构建不叠加；原生声明的纯投影按完整公开 spec 内容做进程内有界复用（最多128份），键包含 description 与可变 schema 当前内容而非仅 schema_hash；返回深复制，不缓存 handler、会话选择或准入，目录/撤权仍走实时原链路。已发布绑定仍使用自己的冻结输出契约，不偷换为实时新实现。曝光策略、权限与正文加载边界不变，详见[原生协议](contracts_and_protocol.md#native-与-typed-调用)。

验证：[test_capability_typescript_view](../../../tests/test_capability_typescript_view.py) 覆盖当前内置工具、调度字段、局部引用与约束注释；存在本地 `tsc` 时额外验证完整接口及原生返回片段可编译，无编译器则明确 skip。[test_native_tool_output_descriptions](../../../tests/test_native_tool_output_descriptions.py) 覆盖返回说明、未知契约、长说明无截断、非变异、冻结绑定、曝光筛选及真实请求构建→Chat/Responses/Anthropic/Gemini 同步与流式编码（不发外部请求）。

## 验证入口

按改动选择 tests 下对应模块，特别核对不可用、异常、换代、重复与会话切换，而不仅是 schema 存在：

| 范围 | 测试模块 |
| --- | --- |
| 同次选择、provider 构造与真实绑定 | `test_capability_exposure`、`test_tool_exposure_provider_wire`、`test_capability_adapter_mcp_orchestration`、`test_capability_adapter_python_orchestration` |
| MCP 配置、转译与传输 | `test_tool_exposure_mcp`、`test_mcp_runtime_transport_boundary` |
| 目录与固定发现入口 | `test_capability_discovery`、`test_tool_cabinet_preferences` |
| offer 并发、换代/停用与隔离 | `test_tool_readiness`、`test_tool_exposure_provider_wire` |
| 统一初始模式及工作 Agent | `test_tool_initial_presentation`、`test_subagent_policy`、`test_subagent_shared_conversation` |
| 会话覆盖、版本冲突、无损归档与陈旧保存 | `test_tool_cabinet_preferences`、`test_tool_exposure_api` |
| 同代/跨代发布、A→B→A、重启、hidden 与服务读数 | `test_tool_cabinet_projection`、`test_tool_exposure_memcore`、`test_tool_cabinet_control` |
| 父授权与真实记忆域、工具证据隔离 | `test_agent_session_runtime` |
| retain 后停用/撤销/替换/解析异常、释放与参数配对 | `test_capability_exposure`、`test_tool_orchestration_contract`、`test_tool_execution_traits` |

结构检查只能证明链接和入口有效；真实模型消费、外部 provider/桌面设备授权仍须各自环境验收。
