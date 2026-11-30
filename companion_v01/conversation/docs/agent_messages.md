# 工作 Agent 消息、授权与回执

返回[共享会话地图](../README.md)。实现入口 [AgentMessageService](../agent_messages.py) 负责 send/read、可信事件、回复关联与静默分享；运行与输入归 [Agent/Jobs](../../agent/README.md)，正文发送归渠道。本服务只等待受理，不 join 接收者运行，也不登记一个 TaskWork 等待答案。

<a id="authority"></a>
## 共享会话与当前授权

工作会话按 Bot、渠道、父会话、角色限定；群友与主模型可共享查询结果，但每次新输入使用当前调用人的能力选择和真实 actor/actor_profile/authorization_profile。新运行重算授权，活跃运行只接受同发起者或主人补充；主人补充不会升级正在运行的冻结身份，权限变更在新运行生效。

`reply_delivery` 可沿用目标工作会话的人类回复坐标，不沿用旧 sender 权限。Agent 运行输入缺失身份字段显式保空，由当前管理/设备门消费，不能退回创建者身份。材料、正文和来信中的称谓不授予权限。

桌面系统事件在[渠道准入](../../routes/docs/turn_stream.md#后台完成与来信)从已核验会话引用恢复当前 profile 的审批身份，内部 Agent 消息继续传递既有授权字段，遵循同一用户设置的直接允许/询问/禁用；系统事件来源与权限归属分别保留。QQ 的真实发言人身份与共享会话隔离规则不变。

项目绑定区分当前目录与后续默认：同轮追加输入保持原运行目录；封口后的新运行使用该 Agent 最新绑定/选择，不重新继承父角色当前目录。与历史角色活动关联的旧工作会话拒绝后台重启，手动活动提醒沿正常聊天请求准入。

模型偏好在准入时按目标 Agent 的 owner/角色/渠道读取 Jobs 独立记录；空值实时继承默认，非空仅替换有效服务的 model id。每个输入捕获当时路线，忙时只追加邮箱，不覆盖当前 run；未消费输入转交后继时使用其 `next_run` 模型快照。执行及自动恢复不再读取偏好，人工 continue 的明确确认例外见[模型冻结与恢复](../../agent/docs/subagents.md#routing)。

<a id="replies"></a>
## 显式回复、去重与读回执

新消息按稳定 Agent ID 或唯一名称定位，重名返回真实候选。收到对话后，`body + reply_to(message_id)` 足以寻址：服务从已受理输入/主角色来信台账确定原发件人；额外指定的 recipient/agent_id 必须吻合，原来信可消歧同名。来信须属于当前 Agent 或当前父会话/渠道/角色，已删除发件人不转向同名对象，授权仍取本次调用上下文。

read 分别返回受理、入历史、运行状态和对方显式 `reply_to` 答复。入历史不代表已答复；原 run 结束后，迟到显式回复可进入持久工作会话的新运行。普通最终正文属于说话者自己的 assistant/人类出口，不自动转换成内部答复。

[collection](../../agent/completions/collection.py) 与 `record_parent_message` 使用同一台账；QQ/桌面队列在已入历史时跳过重复消息，桌面同时在身份核验后与 turn hold 内检查，避免安全边界和队列双重消费。事件持久为 `event.agent.message`（environment），提供商角色为 user，自己的工具调用/结果仍按自身配对。

<a id="handoff"></a>
## 主角色交接与静默分享

子代理发主角色消息经 HostTurnRequests 进入正常会话队列，使用默认展示意图，QQ 正常分句而不是强制单条通知。`submit_host_turn` 用独立 `Context` 调度，可信身份由意图/引用传递，不继承旧子运行的取消或插件上下文；发送者结束不撤销接收者独立受理的输入。准入等待超时返回 admitting，原准入仍存活；失败若台账显示已经入历史，则按真实受理竞争结果返回。

`memory_only` 双向只向目标历史写事件和材料引用，不唤醒、不标已读。工作 Agent 历史使用独立 namespace，主角色使用角色坐标。静默消息不登记普通来信/答复索引，因此 read 的 not_found 不能解释为历史写入失败，也不能用它作自动回复寻址。

<a id="artifacts"></a>
## 材料与人类交付

send 的 artifact_handles 通过父会话材料服务核验，只交接句柄，不把全文嵌入事件、不自动发给用户。用户交付走 `send_file`；普通正文走 `AgentReplySenders` 已注册渠道端口和 [completion dispatch](../../agent/completions/dispatch.py)。当前生产 QQ 注册工作会话正文发送端口；缺少对应端口时明确渠道不可用，不能假定换道已送达。

<a id="initiative"></a>
## 主动唤醒与历史兼容

`submit_initiative_wake` 经 `send(only_if_idle=True)` 进入原消息/Jobs 准入，保留真实 actor、父子坐标与 `initiative:<decision_id>`。空闲检查与受理原子性归 Jobs submit 锁；duplicate 回执优先于 busy 拒绝，不先查空闲再发。

`initiative_wake_is_waiting` 解释 `initiative-job:<job_id>`（含旧 pending），以父 owner 查询精确输入；未知编码、缺上下文或失败保守视为等待。授权与调度事实见 [initiative 地图](../../initiative/README.md)。

## 验证入口

`tests.test_agent_messages`、`tests.test_agent_message_continuation` 覆盖幂等、权限、静默、双方显式通信、QQ 普通/流式分句、活跃去重及迟到回复；`tests.test_agent_message_reply_routing` 覆盖真实 Jobs 台账、同名/删除、跨作用域、目标冲突及最简回复参数。

`tests.test_agent_message_authority`、`tests.test_subagent_shared_conversation` 验证冻结身份与当前工具循环；`tests.test_initiative_agent_handoff`、`tests.test_initiative_goal_binding` 验证空闲准入、人类竞争、重开与保守状态查询。QQ 专用交付另见 `tests.test_qq_subagent_dialogue`。
