# QQ 命令、真实权限与会话目标

[模块地图](../README.md)负责消息准入和交付主线；本篇描述本地命令如何接到既有服务，图卡见[制作与展示](cards.md)。协议事件的真实来源、命令目标和执行权限是不同字段。

## 语法与分派

- [parser](../commands/parser.py)的 `COMMANDS`、`split_qq_command`、`QQCommandResolution` 是正式指令、参数及帮助条目的来源；kind 描述语法形态，[handler](../commands/handler.py)按正式名字分派。已识别但参数错误的命令本地报用法，不交模型猜；普通非命令仍走聊天。
- `QQCommandHandler` 由 [assembly](../assembly.py)装配；[gateway](../gateway.py)构造角色、模型、管理、养成、表情等业务适配。handler 返回本地 response、动作后继续聊天的 action_note/message_override 或插件接管结果，不能把本地拒绝与继续模型混同。
- 解析表的 owner_only 仅过滤帮助展示，不是执行鉴权。HTTP 响应中的 command_ok/command_status、state_persisted 与 send_result 分别表示业务、偏好落盘和真实发送；一条拒绝提示成功发送不代表操作成功。
- [directed](../commands/directed.py)先让正式命令及插件命令处理，再解析单句角色/服务入口。角色与服务同名报冲突；[DialogueRegistry](../../../conversation/targets.py)验证真实目标、人设和记忆域。非空默认角色按目录不区分大小写查找再使用正式 ID，保留正式 ID 自身大小写；缺失/歧义返回 unavailable，不能退成空角色。原本空默认角色允许通用服务入口。
- 单句目标不改会话角色选择或普通记忆域，不把服务或子代理目标变成主人身份；帮助入口也通过同一解析检查冲突与可用性。

## 执行权限

[permissions](../commands/permissions.py)只判断群偏好修改，不解析、不保存、不发送。可信事件 `sender.role` 经 `_qq_sender_role(event)`、handler 和 gateway 传到具体执行方，缺失值不是管理员；正文自称、共享 profile 和材料作者均不授予修改权。

| 操作 | 当前执行门禁与范围 |
| --- | --- |
| [角色、服装](../commands/characters.py)、[回复方式](../commands/models.py)修改/默认/内置 | 群内要求配置主人或真实群主 owner/管理员 admin；查询/列表全员可用。私聊保持个人偏好。未配置主人不放行普通群成员。服装拒绝不进入模型，成功的动作可带事实继续聊天。 |
| 群材料清理/删除原文件 | handler 在 `clear_workspace_files` 前只准配置主人；群主/管理员也拒绝。查询开放，私聊保留独立工作台范围。 |
| 群子代理切换/退出 | 只准配置主人；查询、列表、每人的原发送权保持。私聊选择独立。 |
| [administration](../commands/administration.py)的识图、表情、搭话修改 | 真实主人/群主/管理员检查在对应执行方法中，查询与修改分支分开。私人记忆接收开关修改仅主人，并受共享记忆总开关限制；不复制工具和文件。 |
| `/预设`、访问权限、能力审批 | 必须已配置主人且真实 user_id 匹配；不可用服务或保存/审批失败保留原因。审批与授权由共享系统持有。 |
| 模型、思考、[表情包](../commands/emotions.py)、缓存 | 当前实现是在 master 已配置时拒绝其他人；不要据帮助 owner_only 声称未配置 master 时也存在同样硬拒绝。表情包提取材料并生成配置片段，自动表情发送归 delivery。 |

[workspace](../commands/workspace.py)只解析材料动作/kind、组织列表与清理回执；清除关注与 delete_storage 删除原文件沿共享服务区分，不按展示名称或材料来源作者猜删除权限。

## 模型连接与管理

- `/模型` 的默认目标来自当前 `engine.llm.resolve_turn_execution_target`，列表/切换探测取 `_settings_view()` 的实际连接。探测异常经配置出口传入本路密钥脱敏，不暴露秘密。成功查询/切换/默认再读取 `vision_target_status`，由 `model_route_reply_details` 显示实际协议、独立/共享视觉及禁用/不可用；这段展示不另发模型测试请求。
- `/模型` 显式会话选择同时用于聊天与原生图片，均走本次选择的聊天服务/模型；不会把新模型名交给旧独立视觉服务。恢复默认后仍使用原视觉配置，不重写 Bot 配置或影响其他会话。视觉主开关及群图片权限仍生效，模型自身是否支持图片由真实请求确认，不按名称推断。切换/默认后同步该会话 MemCore 压缩选模。思考能力检查同样读当前 runtime 与覆盖目标，实际更新委托注入 setter。
- [model_presets](../commands/model_presets.py)消费 Host 注入的 [ModelServiceConfiguration](../../../configuration/README.md)，沿 routes/qq → assembly → handler 接入。当前/列表/名称或序号选择只做 QQ 适配，序号取共享目录顺序。prepare/apply 的保存与真实重载归配置服务，作用于当前 Bot 全渠道，不是单群选择。
- 预设成功后清当前 QQ 会话选模并同步 MemCore；偏好落盘失败保留警告。apply 可能先保存再重载失败，错误回执不能保证“原配置未变”；目录读取失败与 apply 失败也不同。
- [capability_diagnosis](../commands/capability_diagnosis.py)由 Bot lifecycle 注册 `/能力` 宿主命令，读取共同选择、审批、设置和卫星状态，不创建第二个能力目录或修改授权。公开投影限制字段，主人可见细节依真实 QQ 身份；诊断失败给未知/有界回退，不等于已执行能力探测或放权。

## 子代理目标与真实来源

- [subagents](../commands/subagents.py)实现列表/新建/对话/切换/当前/退出/状态/查看/项目/停止/删除；语法不足直接给用法。目标委托 runtime.resolve_target，限定当前 Bot、父会话、角色、qq_text 共享集合，名称歧义列完整 ID，不猜最近对象；状态/公开历史查询不按当前 actor 私有化筛选。
- 只填名字新建调用 runtime.register，可无项目/模型任务；handler 不解析引用或登记附件。带实际正文才经 `prepare_message_references` 复用已有引用查询，`to_turn_payload` 保留真实作者、消息 ID、时间、@、转发；附件先共享登记、observe_images=False，只将真实 handle 和 current_attachment_ids 交子 input_record。
- 子输入不写主回合历史，不启动主会话视觉后续；收到句柄不代表已读像素。`_reference` 由可信 issuer 签发当前来源，失败为空，不自造引用。`_send` 使用当前 runtime 真实模型目标及 AgentMessageScope 中 actor/authorization_profile，发送者是 human，原 QQ 交付上下文单独绑定。
- [AgentMessageService](../../../agent/docs/subagents.md)统一受理：同发起者或主人补充当前运行，其他人排后续；新运行按真实 actor 重算模型/工具准入。只注册、accepted/steered、实际模型答复和 QQ 发送是不同事实。
- 同群同角色共享一个选择；显式命令、定向角色/服务和插件入口优先，普通真实 @ 才分给所选对象，每条仍按发言人授权。背景记录继续但不唤醒子代理，主角色自动观察暂停；退出后按原模式处理新消息。错误/已删除选择明确报错，不暗投主模型。
- preferences 原子保存失败不改变内存选择；旧按成员群选择不自动扩大为整群，需重新切换，旧私聊选择保留。普通持续输入成功时不额外发“已受理”，异步正文由原 delivery 直接发；选择切换只影响新输入，不改既有任务原交付目标，不捕获主角色最终回复转交子代理。

## 项目与停止

- 子代理创建可以读取父会话当前已选项目；显式绑定须项目目录 resolve 到已登记项，runtime.bind_project 使用原调度锁、忙碌拒绝，成功后只更新子代理自身 catalog 选择，不修改父选择。项目查询与修改权限分开。
- 项目修改、删除走 runtime.management_access/delete 的真实 actor/主人检查。停止读取当前 run head 的 `execution_context.actor_stable_id`，沿 `may_control_actor_task` 只准任务发起者或主人；群管理员身份本身不授予任务控制。
- runtime.control 返回 cancelled 才说明尚未开始任务已取消；stopping 只写“已请求停止”，失败保留实际原因。退出只撤渠道选择，不停止任务/删历史；即使 runtime 不可用仍可退出。
- 删除可能被运行未停、报告未消费、后台记忆未收尾或记忆删除失败阻止，照原回执展示。成功删除子会话也保留工程文件、已发报告和独立分享的记忆。

## 养成与商品事实

- [care](../commands/care.py)、[commerce](../commands/commerce.py)由 gateway 构造，使用显式 CareModulePort/共享 [CareFeature](../../../care/README.md)。未启用返回不可用，不创建 QQ 私有养成库；动作映射固定，请求上下文 [QQCareCommandRequest](../commands/care_results.py)仅持当次 actor、会话、商品目录和时间。
- 状态/签到、资产、购买/投喂、库存和关系结算由共享 runtime 持有；角色商品声明、季节目录及 QQ 可用标志在适配层汇合。个人资产/关系仍以真实人区分，不把群共享 profile 当唯一买家；展示快照不授权交易。
- [PokeEventReactor](../commands/poke.py)只选计划，不修改状态/生成模型正文。care 根据真实事件 ID 与个人/群 scope 调共享 apply_poke_plan 去重和冷却后，将实际 mutations/status/reason 形成 PokeOutcome；通知协议分类归 inbound/notices，不能把计划当已完成奖励。
- 图卡与正文只消费已经发生的动作结果；绘图或发送失败不重做交易。成功服装/投喂等按 handler 的动作后聊天分支带事实继续；失败仍是本地回执。图卡边界见[制作与交付](cards.md#制作与交付)。

## 验证入口

- [命令权限](../../../../tests/test_qq_command_authorization.py)：成员 default/builtin 分支零状态写入/零模型；群材料拒绝零共享服务调用；管理员与主人权限差异。
- [子代理对话](../../../../tests/test_qq_subagent_dialogue.py)、[共享选择](../../../../tests/test_qq_subagent_selection.py)：真实 actor/附件、名字歧义、无项目登记、保存失败、已删除目标与停止/项目边界。
- [命令分派](../../../../tests/test_qq_command_dispatch.py)、[单句定向](../../../../tests/test_qq_directed_dialogue.py)：正式命令/插件让行、实际模型连接与服务正式 ID。跨模块测试仍需按改动执行，阅读断言不是执行通过。
