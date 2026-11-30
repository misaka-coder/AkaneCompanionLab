# 主动规则开发地图

本目录维护角色写下的主动规则：验证触发条件、读取宿主事实、准备活动来源、唤醒原会话并按实际交付结算。规则与决定由[宿主 Store](../store/initiative.py)持久化；调度、渠道授权、排队恢复和发送结算见[调度与交付](docs/scheduling_and_delivery.md)。

## 按问题找入口

| 要改什么 | 实现与交接 |
| --- | --- |
| 规则、会话开关、期限、决定备注 | [service.py](service.py)、[工具处理器](../tools/handlers/initiative.py) |
| 事实词汇、比较、到期与边沿 | [rules.py](rules.py)、[facts.py](facts.py)、[evaluation.py](evaluation.py) |
| 活动定义、手动提醒、动态工具契约 | [targets.py](targets.py)、[activities.py](activities.py)、[工具定义](../tools/definitions/initiative.py) |
| 回合开始冻结、软提醒、唤醒简报 | [activity_execution.py](activity_execution.py)、[wake.py](wake.py) |
| 轮询、重试、执行前守卫、交付后结算 | [scheduler.py](scheduler.py)、[outcome.py](outcome.py)；[机制专题](docs/scheduling_and_delivery.md) |

## 规则写入与状态

`InitiativeRuleService` 接收调用方提供的可信 `(profile_user_id, session_id, character_pack_id, channel)`。工具层拒绝未知渠道和 QQ 群聊，验证失败返回 `InitiativeRuleError` 稳定原因码。规则属于 `qq_private` 或 `desktop_pet`，开关按同一作用域隔离，缺行默认关闭；关闭保留规则但停止放行。

工具处理器在同一真实作用域内通过 HostJobStore 持久分配 ruleN，解析 update/remove/decide 的短引用后才读取或修改规则；未知或跨作用域短号拒绝并提示 list/status。规则与决定 DTO 的 rule_id 投影为短号，原始领域 ID、state_updates 和自由文本不改写，旧长 ID 仍可输入。JSON 正文与动作提示一起进入最终模型信封，避免提示只留在兼容 followup_context。

- `trigger/reason/intent` 保存触发条件和写规则时的原话；`target/execution` 保存主题及其选项。公开投影提供触发描述、状态、版本和期限，宿主身份 metadata 从活动选项中剥离。
- 规则状态为 `armed/fired/cancelled/expired`；只有 armed 参与判断。每次编辑递增 `revision`，修改触发条件还重置 armed、边沿与首次到期。只改理由也会使排队中的旧版本失效。期限由分钟转绝对时间，非正数清除，超过 `MINUTE_CEILING` 拒绝。
- update 省略 target/execution 保留原值；同目标提供 execution 替换选项，换目标未给选项则清空。宿主 `__wake_context` 与 `__goal_id` 保留；goal_id 省略保留，空串解绑。
- 关联目标在写入、到期与执行前都按规则自身 scope 读取同一 GoalService：active/blocked 可继续，paused/终态/缺失拒绝，读取失败保守不执行。关联只是定位，不复制目标状态或恢复授权；独立提醒不受其他目标终态影响。
- `decide` 给当前 pending 决定补备注，宿主提供 decision_id 时必须匹配；没有 pending 时可写独立手动沉默备注，不推进规则。实际执行仍由交付回执结算。`due_rules` 只读求值；scheduler 自己分页读取 Store。

[工具装配](../tools/assembly.py)与[Bot 装配](../bots/assembly.py)各构造规则服务，共享同一 Store 和活动目录；[Agent 装配](../agent/assembly.py)把完整目录绑定到引擎和工具。

## 事实与触发

`normalize_trigger` 使用封闭事实词汇，支持 timer/clock/date/condition/any/all；布尔只允许 equals，数值按声明范围校验，组合有数量与嵌套深度上限。新增事实时同步词汇、实际来源和展示投影。

`build_facts` 组合 Care 身体/好感、Store 消息间隔/未回应数与本地时钟；读不到就缺席，布尔/空值不当数值。`work_task_active` 已在词汇中，但目前没有事实来源，相关条件保持不可观测。

`evaluate_trigger` 为纯函数，按节点路径保存 `edge_state.latched` 和 timer/clock 的 `edge_state.due`。条件在假→真边沿触发；定时按已存到期时间触发，不要求中间轮询看到假。any/all 各子节点保留自己的新边沿，避免根节点一直为真遮住另一条件或新一期定时。未知事实不清该节点锁存，整体未知则丢弃本次观察。历史仅有根锁存时，缺失子节点先继承它，观察到假后再武装。

每日 clock 使用本地时间的下一次时刻；date 检查指定月日与当日是否已触发，不写 due map。persistent 唤醒在提交时计算下一期 timer/clock 快照，成功交付或正常沉默后才提交；timer 以这次唤醒时刻起算，daily clock 取其后下一次本地时刻。

## 活动目录与手动提醒

`ActivityTargets` 在装配时复制 schema 和显式只读工具集合，以不可增量注册的目录共同供应规则验证、工具契约和执行。chat 仅接受空选项；其他目标用自己的 schema/可用性/来源准备/说明，未知或停用目标明确失败。定义不把运行句柄或凭据写入工具契约，只读名单来自明示语义。

活动主题限真实主人 QQ 私聊。定时来源准备在已建立的决定下运行，空来源复核当前授权后静默结算，不请求模型；非空来源进入原会话。具体通知来源与历史兼容见[活动模块](../activities/README.md)。

`InitiativeActivities.start` 同时核对可信 actor 和主人私聊坐标，合并活动手动默认设置与显式覆盖，以签名会话引用和幂等 request_id 调用 `AgentMessageService.submit_host_turn`。手动 run 是一次原会话提醒，不预消费定时通知，也不自动开启会话开关或周期；返回实际受理状态/item_id，而非完成或发送确认。

## 回合策略与简报

[input_memory](../agent/turns/input_memory.py)在排队回合实际开始时调用 `prepare_activity_context`，重新校验目录与可用性，将显式只读名单、文案、提醒时间冻结到 `request_projection_state._initiative_activity`。排队耗时不计入提醒；[工具曝光](../prompts/context/tool_context.py)把只读集合与既有权限上限取交集。

[model_round](../agent/loop/model_round.py)在下一次实际模型请求前调用 `append_wrap_up_reminder`：原 MemCore 坐标保存 `activity.wrap_up`，再 append-only 投影到请求尾部，两步成功才标记已提醒。原 system、输入、工具声明和工具调用/结果配对保持；到时仅给一次收尾机会，不取消工作、不撤销权限，也不为已经静默终结的回合追加模型请求。

`render_initiative_brief` 纯渲染理由、打算、可用事实和最近三次决定，文本就是唤醒回合 message。空 utterances 是正常沉默，会消耗本次触发。关联目标只引导读取当前状态；scheduler 仅对简报 clone 转换真实 scope 的 goalN，原记录、fire payload、队列身份和守卫保持原 ID，无引用存储时展示原 ID。

## 验证入口

| 改动范围 | 测试 |
| --- | --- |
| 词汇、边沿、日期与周期、规则与备注 | [规则](../../tests/test_initiative_rules.py)、[规则工具](../../tests/test_initiative_rule_tool.py)、[生命周期](../../tests/test_initiative_lifecycle.py) |
| 分页、开关、pending、关闭排空 | [调度](../../tests/test_initiative_scheduler.py)、[Bot](../../tests/test_bot_runtime.py)、[Bot 边界](../../tests/test_bot_runtime_boundaries.py)、[活动](../../tests/test_role_activities.py) |
| 活动来源、第二目录目标、只读与冻结 | [主动活动](../../tests/test_initiative_activities.py)、[扩展活动](../../tests/test_initiative_activity_extensions.py)、[活动运行](../../tests/test_role_activities.py) |
| 目标绑定、工作 Agent 竞争与原队列 | [目标绑定](../../tests/test_initiative_goal_binding.py)、[Agent 交接](../../tests/test_initiative_agent_handoff.py)、[目标短引用](../../tests/test_goal_reference_outlets.py) |
| 真实交付与历史数据 | [QQ 主动交付](../../tests/test_qq_initiative_delivery.py)、[交付事实](../../tests/test_qq_delivery_outcomes.py)、[语音交付](../../tests/test_qq_voice_delivery.py)、[库升级](../../tests/test_initiative_upgrade.py) |

真实验收需在授权会话打开开关、写 timer 并等候唤醒，检查原会话排队、实际送达/失败、正常沉默和无空白气泡；结构检查与离线测试不能替代实际渠道验收。
