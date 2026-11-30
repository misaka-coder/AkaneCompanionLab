# QQ 装配、身份与偏好快照

返回[QQ 地图](../README.md)；消息分流与材料来源见[入站专题](inbound.md)。QQ 连接账号、当前发言人、共享会话、交付目标是不同坐标，不能互相替代。

<a id="assembly"></a>
## 每 Bot 装配和 HTTP 边界

[HTTP 路由](../../../routes/qq.py)调用 [build_qq_event_handler](../assembly.py)，连接当前 engine、gateway、配置、队列、协调器、插件桥、命令、内容准备、主动观察、后续回合和发送回调。入站、队列与后续复用同一 runner/协调器；attention 读取网关同一份 preferences。回调闭包在实际调用时访问已构造的组件，不因导入包或构造回调启动模型循环。

- Host 注入的监督器负责异步后续；未提供时用 `asyncio.create_task`。同步 OneBot 回复通过 `asyncio.to_thread` 离开事件循环。
- `QQPluginTurnAdapter` 接收 `engine.goal_continuation`，不创建 QQ 专属目标执行授权。插件事件注册回 qq 出口；工作 Agent 的直接答复通过 `engine.agent_reply_senders` 注册 `build_qq_agent_reply_sender`，使用当前 Bot 的 engine、gateway 和流式配置，不绕入主角色模型循环。
- `ModelServiceConfiguration` 从 Host 经路由/装配传给命令 handler；会话 `/模型` 覆盖和当前 Bot 全渠道 `/预设` 生效范围不同。
- `route_base` 必须匹配安全 `/api/...` 路径。部署使用每 Bot 的规范路径，默认兼容 `/api/qq` 只别名到默认 Bot；两条入口共用该 gateway 的重复事件门禁，不能重新获得一次处理资格。
- **只有传入 `channel_config` 时**，webhook 才先对原始请求体执行 `authorize_webhook`，JSON 必须是对象，随后执行 `authorize_event_identity`；具体是否强制凭据/`self_id` 由 runtime config 控制。不传 channel config 的手动装配沿 `QQ_BRIDGE_ENABLED` 兼容入口，不可称为自带 webhook 鉴权。
- [部署安全](../../../host/security/deployment.py)的 webhook 鉴权接受已配置 token 或原始 body 的 `X-Signature: sha1=...` HMAC；常量时间比较，账号不符返回 `qq_self_id_mismatch`。禁用桥接不执行业务。状态和 self-check 用独立 `admin_auth`，未提供时回退 `AdminWriteAuth.local_compatibility()`，并非公开诊断端点。

验证入口：`test_qq_multi_bot_dispatch` 断言错误 secret/self_id、正确 engine/发送账号、默认别名去重、Bot 偏好/插件 broker 隔离；`test_qq_plugin_runtime_wiring`、`test_qq_queue_processing_fence` 检查装配交接。

<a id="gateway"></a>
## 网关是外部兼容接口，不是状态副本

[bots/bindings/conversation](../../../bots/bindings/conversation.py)在 QQ 启用时构造 [NapCatQQGateway](../gateway.py)。网关保留外部方法签名，将身份、入站、引用、防抖、命令、媒体和文本交付委托给实际 owner。包内实现直接引用 owner，不反向导入 gateway/assembly 或 HTTP 路由拿业务函数。

公开的偏好字典、防抖状态、表情去重、近期 Bot 消息和引用回执引用仍指向 owner 的同一份状态；reload 用原地更新保持引用身份，不创建第二套缓存。实例之间不共享这些可变状态。角色/服装/回复修改把 handler 从可信事件取出的 `sender_role` 原样传给命令 owner，不从正文或共享 profile 推断管理员。

`send_generated_files` 仅转交原 Job 的 `prior_results` 与可选 `delivery_observer`；重试资格和尝试事实由消息 owner 决定，网关不另写回执。`restore_admitted_passive_context` 委托队列恢复已准入工单，不再次把恢复当新 webhook。

验证入口：`test_qq_gateway_modules` 的字典身份、独立实例、防抖及反向依赖断言；`test_qq_gateway` 的对外契约。

<a id="identity"></a>
## 存储身份与真实作者

[QQIdentityRuntime](../identity.py)拥有昵称/群成员标签缓存，按群与账号区分。群会话和存储 profile 使用 `qq_group_shared_<群号>`，作者另保留当前 `qq:<user_id>` 与 `actor_profile_user_id`；私聊用独立会话，主人私聊按共享主人映射。群共享存储不提升群友权限，昵称、Bot 名字和引用作者不替代实际 Actor。

`resolve_qq_actor_relation` 根据当前 client mode、实际 `actor_stable_id` 和配置的主人 QQ 核验 owner/participant，供子代理控制、管理与设备权限复用。`sender.role` 只从真实事件读取。@ 的位置、对象和名称属于消息证据；普通名字命中不使群消息唤醒 Bot。获取昵称失败时保留可观察状态/缓存，不把缺失名字补成身份事实。

验证入口：`test_qq_group_identity`、`test_qq_nickname_addressing`、`test_qq_subagent_selection`。

群准入显式传空唤醒词表；旧 `wake_words` 与登录昵称不提供角色命令前缀。当前群身份在实际模型回合运行前注入一次 `extra_context`，不是重写冻结消息：群名片优先、同一成员昵称兜底，成功缓存60秒、失败/空名15秒并清掉旧标签；账号与可得的群字段核验后才用名字。正文普通 `@显示名` 与结构化 assistant ID 分工，入站自称标签不替代核验。前后阶段与未验收边界见[2026-09 历史记录](../../../../docs/archive/qq_identity_delivery_202609/qq_group_identity_trigger_repair_20260908.md)。

<a id="context"></a>
## 回合事实与交付目标

[QQMessageContext](../context.py)承载准入、作者、群/私聊目标、角色/服务目标、偏好和有序消息链。`to_turn_payload()` 输出模型/记忆事实：展示文本与保留 @ 的 `memory_message` 分开，包含真实 actor、消息来源、寻址、引用/forward；`to_delivery_context()` 保存后续投递所需目标，由 [delivery/context](../delivery/context.py)恢复，不能用当前新选择覆写旧任务目标。

`verified_forward_ids` 只接受当轮或已核验引用的 source message，且 conversation kind/id 与当前目标一致；当前入站对象也必须匹配消息 ID 与目标。未知 ID、跨群目标或模型自填列表不授予读取权限。转发资源 ID 不因此变成普通消息 ID 白名单。定向 dialogue target 的 memory domain 决定回合角色域，原作者仍保留。子代理人类输入也复用这些事实，不通过复制角色消息伪造用户。

验证入口：`test_qq_forward_source_binding`（含交付恢复后白名单）、`test_qq_subagent_selection`。

<a id="profiles"></a>
## 部署档案与公开快照

[profiles.py](../profiles.py)由 Host bootstrap 加载 TOML 档案：schema version、允许字段、最多 64 项、唯一 profile_ref 和 Bot QQ 都有校验；safe ID、HTTP(S) URL（无 userinfo）、非空无控制字符凭据、可选绝对共享根分别验证。共享根拒绝相对路径及 `..`。

账号/连接档案是部署配置，不受会话偏好覆盖。凭据及共享根不出现在 dataclass repr；`public_snapshot()` 仅暴露配置状态、数量与 profile refs。解析失败返回结构化 status/reason/field，不把密钥值或文件正文放进异常。缺失文件仅在调用者明确 `missing_ok` 时返回空档案。

验证入口：`test_qq_channel_profiles`、`test_qq_multi_bot_dispatch`。

<a id="preferences"></a>
## 偏好快照、失败与私有记忆同意

[QQSessionPreferences](../preferences.py)保存角色、服装、模型、回复方式、群识图/表情/主动观察、私有记忆接收和子代理选择。各字段锁指向同一个 RLock：完整快照读取与随机临时文件写入/replace 在同一锁内，旧写入不会覆盖新字段。失败保留原文件并清理临时文件；`state_error` 仅记录异常类型。reload 校验字段并原地更新字典；无效 UTF-8/JSON 等读取失败可以在修复文件后恢复。

- Bot 由偏好实例及状态文件隔离，会话 key 严格规范化。普通 setter 的内存更改与持久化返回值应按其真实实现处理，不把所有保存失败都宣称为内存回滚。
- 子代理 key 为 `[profile, parent session, character]`，同群成员共享一个选择；`select_subagent` 保存失败回滚这次内存变更。旧四坐标的私聊选择仍映射到原私聊，旧成员级群选择不提升为全群选择。群切换/退出门禁在命令层，真实权限随每次发言人重算。
- 私有记忆接收偏好包含 `enabled` 和递增 `generation`，要求真实状态文件。保存失败回滚；`private_memory_import_guard` 在同一锁内核对启用和 generation，只保护短原子导入，不在锁内跑 LLM。此偏好不等于跨会话任意读权限。
- 群选择子代理时，attention 在各请求边界读同一份选择并暂停主角色自动观察；背景记录仍可保存，未 @ 不会因此主动唤醒子代理。

验证入口：`test_qq_gateway_modules`（并发完整快照、replace 失败/脱敏/恢复），`test_qq_subagent_selection`，跨模块私有记忆契约见[conversation/private](../../../conversation/private/README.md)。

<a id="normalization"></a>
## 共享规范化与展示

[constants](../constants.py)保存 QQ 支持值、状态版本与文件名 UTF-8 字节上限；[validation](../validation.py)负责 safe session/角色/服装/模型和回复模式。文件名先取 basename，超限按字符累计 UTF-8 字节，尽量保留后缀并加省略标记。服装 ID 拒绝路径分隔符/控制字符，模型 ID 使用共享提供商规范化。

回复模式支持 text/voice/both，auto 兼容为 text；调用者显式空 default 仍为空以区分未配置，未知值走有效 default。[formatting](../formatting.py)提供跨入站、指令与交付的文本空白/时间格式；`commands/workspace` 用 `_qq_item_time_label` 展示材料时间，不改写来源事实。

<a id="resources"></a>
## 角色资源投影

[resources.py](../resources.py)的 manifest builder 调用 engine 共享角色资源服务，绑定当前 profile、`qq_text` 与角色包；缺服务、异常或非字典返回空 manifest。`QQTurnRunner.prepare_payload` 调 `apply_qq_current_outfit_visual` 把当前会话服装映射到回合视觉字段；资源清单与真实文件仍归角色模块，材料就绪归入站/材料模块。这不是新的资源库或媒体下载入口。
