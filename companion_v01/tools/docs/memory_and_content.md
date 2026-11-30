# 记忆导航与内容工具适配

本专题聚焦工具入参、真实身份和服务结果的交接；记忆查询/写入策略归 [memcore_integration](../../memcore_integration/README.md)，角色资源、养成、音乐与 Skill 各由原领域持有。工具 handler 不直接构造第二份内核状态，也不从展示成功推断业务成功。

<a id="navigation"></a>
## 记忆来源、短引用与权限

[memory.py](../handlers/memory.py) 的 timeline/browse/open 与会话目录 handler 共用原服务和读取策略；[memory_results.py](../handlers/memory_results.py) 负责主动 retrieve 的真实调用与结果。装配从 [assembly.py](../assembly.py) 注入既有依赖，retrieve 的引擎接线沿 [engine_services](../../engine_services/README.md)。

`_prepare_read` 先剥离展示专用 include_diagnostics，再经 `MemoryModelReferences.resolve_call` 恢复原节点、来源与签名凭条，随后交 `MemoryReadPolicy.prepare` 准入；无策略时拒绝跨会话，精确跨会话能力不具备时明确 unavailable。原策略和服务执行后的 `project` 继续限制返回来源，不因短号可见或请求指定 conversation 就授权。

实际 profile/session/character 必须整组取自 `context.memory_coordinates`，或策略返回的完整目标；不能拼父角色与工作 Agent namespace。后续短引用与 cursor 继承已验证的来源，会话目录也由原 `list_conversations` 返回。`memoryN` 是记忆节点，旧 `memN` 仍只指原工具卡，未知或种类错误明确拒绝，不重新解释旧引用。短引用身份归 [protocol/memory_references.py](../protocol/memory_references.py)，工具卡引用归 [protocol/references.py](../protocol/references.py)。

<a id="projection"></a>
## 模型呈现、证据与分页

`MemoryModelReferences.present` 只改渲染拷贝的导航字段，正文与 envelope continuation 使用同一投影；原 trace_receipt、state_updates 和证据身份不被短号回写。timeline/browse/open 默认省重复统计，保留来源、读取范围、不完整警告和可操作续读；include_diagnostics=true 显示同次读取的原生统计，可与 cursor/match_ref 同用，不进入原生 selector、不改变签名凭据或分页。

来源头由[调用专属原生行证据](../../memcore_integration/docs/retrieval.md#evidence)生成，不用正文正则猜 source 行。作者原话、state 原文和旧冻结历史保持；state 未来若需精简，应由快照提供明确 semantic/state 分段，不能事后再读库反推。模型页面不展示捕获 sidecar，但内部原生文本、receipt 与证据事实保持一致。

`OpenMemoryToolHandler` 保留批量每节点的状态和独立续页；若 sources 结果连同签名/框架超过宿主字节预算，返回 source_page_exceeds_host_byte_budget 与更小 page_size 的建议，不截断证据充作完整。失败、不完整、读完本页和读完来源分别表达；continuation 只选择未读范围，不决定整个用户任务已结束。

<a id="retrieve"></a>
## 主动检索与空态

`execute_retrieve_memory_tool` 同样先恢复引用并走原策略，再调用 manager；原 confirmed_snippets、memcore_read、trace_receipt 保留证据与记账身份。`_build_retrieve_memory_tool_result` 将原服务导航转成模型来源，区分 found、empty、读取失败与截断；前评分候选数和显式放宽实体条件有各自字段，返回排名靠前单元不等于全库只存在这些记录。

摘要中的重复 ID 只在已选原 ID 与既有摘要包前后缀精确一致时去除；原话中同名字符串不清洗。空结果只能说本次没有新增匹配，失败不能写成历史无记录；需要原文时按返回来源用 open/timeline 核对，不猜引用或补事实。

<a id="notes"></a>
## 经历笔记与终局发布

[memory_notes.py](../handlers/memory_notes.py) 的 `RememberExperienceToolHandler` 只把模型提供的笔记交 `accept_experience_note`，不再总结或直写内核库。绑定宿主 `_host_origin_turn_id`、invocation_id、调用者 memory_coordinates 与作者身份；缺真实回合/调用 ID 则失败，无参数可指定别人的 namespace。主角色、工作会话各自保存，提醒沿原主会话坐标。

回执只返回可靠受理状态；真正写入时机归[记忆 notes 发布](../../memcore_integration/docs/writes.md#notes)。finish_turn 通过共同 `bind_result_followup`，只在可靠受理且允许结束时静默终局，失败仍交回模型；静默不跳过发布，也不把笔记发给人或唤醒另一 Agent。

<a id="character"></a>
## 角色材料与商店服务

[character_world.py](../handlers/character_world.py) 的 `LoadCharacterContextToolHandler` 根据当前角色和明确 targets 调用 context_library_service.load_context，返回 loaded/failed 明细及完整 producer-bounded 内容。它只读额外设定；服务缺失或条目失败明确 unavailable，不补造角色资料。

[character_shop.py](../handlers/character_shop.py) 显式持有 resources、DialogueRegistry、卡片目录和可选事件端口；[ToolCapabilitiesMixin](../../engine_services/tool_capabilities.py) 装配依赖，[Bot](../../bots/README.md) 绑定共享 QQ authority，不持 engine 或私有记忆策略。`_execute` 验证 service DialogueTarget、memory_domain、QQ 模式和工具白名单，再以受信 origin 判 owner；参数不能覆盖所服务角色或扩权。

商品定义每次从原 metadata 读取，变更沿 [care/shop_settings.py](../../care/shop_settings.py) 的路径/CAS 与原子修改；create 身份支持重试，update/delete 验 revision 和自定义商品，取消/冲突不制造事件。图卡缓存按实际文档内容寻址，不新增配置缓存或失效回调。

商品编辑与 `_with_change_event` 是两个事务：已提交商品不因事件端口未配/禁用、拒绝或抛错回滚；notification 分别保留 unavailable/failed，真实无变更为 not_needed。确认图卡消费实际结果，渲染或渠道失败也不抹掉已提交事实。机制归 [care](../../care/README.md)，确认卡归 [QQ cards](../../channels/qq/docs/cards.md#商品与购买回执)。

<a id="skills"></a>
## Skill 读取与发布

[skills.py](../handlers/skills.py) 的 `LoadSkillToolHandler` 调原 registry.load，支持主手册与渐进资源，完整正文沿 producer-bounded 结果返回；未找到和读取失败分开说明。手册读取不执行脚本、不改变工具权限；脚本仍由已有执行工具按真实 cwd 运行。路径与解析规则归 [skills](../../skills/README.md)。

`ManageSkillToolHandler` 对 validate/publish 都核真实主人资格，publish 另走原精确动作审批。validate 只验证草稿，不算安装；publish 原子安装成功后下一模型请求热读新目录，不需要后端重启。失败保留 last-good；发布的说明不新增权限。装配只在 skill_registry 可用时建立相应入口，权限与审批复用 [management_permissions.py](../handlers/management_permissions.py)。

<a id="music"></a>
## 本地音乐控制

[local_music.py](../handlers/local_music.py) 的 `LocalMusicControlToolHandler` 由 [ToolCapabilitiesMixin](../../engine_services/tool_capabilities.py) 注入原服务 provider；仅声明桌宠播放队列的已知动作与 source_id，实际 available/execute 回执归服务。无桌面 UI 明确 unavailable，不把排队确认当播放成功或允许迟到回执执行；系统播放器控制是不同入口。QQ 音乐卡与音频见[材料与交付](materials_and_delivery.md#qq)，歌曲状态与时间线归 [music](../../music/README.md)。

<a id="validation"></a>
## 修改与验证

- 引用与原权限：`tests.test_memory_model_references` 覆盖目录→匹配→来源→邻近时间线、同库重开、private alias、不同来源冲突、未知引用和批量独立续页；`tests.test_memory_conversation_selection` 核目标策略。
- 证据投影：`tests.test_memory_evidence_projection` 核原话/state 字面内容不误洗、原生调用仅读一次、receipt/正文一致及 sidecar 不泄露；`tests.test_memory_workflow_feedback`、`tests.test_memory_feedback_runtime` 核默认简明与同次详情回读。
- 主动检索与笔记：`tests.test_memcore_integration` 的 retrieve/摘要 ID 去重用例；`tests.test_experience_memory` 核可信原生配对、可靠短回执、终局发布和同轮冻结前缀。
- 内容：`tests.test_service_character_shop` 核真实 CRUD、重放去重、CAS/取消、owner、独立事件失败及确认卡失败不回滚；`tests.test_skill_runtime` 核渐进读取、路径安全、原子发布、热重载与 last-good；`tests.test_local_music_control` 核队列确认与真实回执、迟到/重复及撤权。

这些是行为验证入口；本专题的静态链接检查不等于已运行上述用例或完成真实 QQ、桌面播放器及记忆内核验收。
