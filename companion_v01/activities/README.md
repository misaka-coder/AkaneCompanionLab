# 角色日常活动开发地图

这里负责 B 站目标定义、账号/通知来源、站点文案及历史后台记录的兼容。通用目录、周期调度、会话队列和交付结算归 [initiative](../initiative/README.md)；平台协议归 [B 站插件](../../plugins/akane_bilibili/README.md)。

| 修改入口 | 职责 |
| --- | --- |
| [service.py](service.py) | 主人账号元数据、程序插件调用、原会话手动提醒、本机诊断与历史任务控制。 |
| [rules.py](rules.py) | 准备真实通知来源，保存游标并绑定决定；清理历史独立活动决定。 |
| [targets.py](targets.py) | B 站目标定义：说明、只读名单、来源准备、可用性与手动默认值。 |
| [context.py](context.py) | 站点机会便条和显式只读工具集合。 |

## 装配与身份

[agent 装配](../agent/assembly.py) 注入同一 Jobs Store、会话引用签发器及 engine 的 [ProgramCapabilityCaller](../plugins/host_services/program.py)。`RoleActivityService` 构造本实例的 `ActivityTargets`，工具、scheduler 与本轮策略消费同一目录。`BotRuntime.control_job` 由 [bots 装配](../bots/assembly.py) 注入，用于历史 Jobs 的公共控制。

程序账号/通知调用的 `ToolExecutionContext` 使用 `master/master`、宿主绑定的实际 QQ actor、角色及授权坐标，沿共同能力选择和执行白名单。缺少主人 QQ、能力不可用、Broker 策略拒绝及插件错误均保留失败原因。`check_available` 检查能力选择；实际账号请求由 `ensure/call_plugin` 发起。账号配置保存 UID、游标和会话引用，凭据由插件管理。

## 原会话入队与策略

- 定时：initiative rule → scheduler → 持久决定 → 来源准备 → QQ 私聊队列 → 角色原模型、原人设和原 MemCore → 平台插件。
- 手动：规则 `run` 或本机 admin run → `service.start` → [InitiativeActivities.start](../initiative/activities.py) → `AgentMessageService.submit_host_turn` → 同一私聊队列。返回真实队列受理状态及 `item_id`；手动入队与周期规则启用分别管理。
- `bilibili_browse/bilibili_notifications` 由 `bilibili_targets` 贡献到目录；浏览目标只生成机会便条，通知目标附带来源准备。管理限主人 QQ 私聊，作用域由宿主绑定。
- 手动执行继承已保存设置，显式选项覆盖；定时规则使用自己的 `execution`。`read_only` 默认 false，`wrap_up_after_minutes` 默认 5。从实际回合开始计时，收尾提醒在后续请求尾部追加一次；这是软提醒，现有任务及工具继续可用。
- 本轮开始后冻结文案和只读名单，由 [activity_execution](../initiative/activity_execution.py) 与已授权工具取交集。只读名单是显式能力语义，修改时须核对平台插件真实副作用。通用只读/收尾说明由目录生成，站点便条提供浏览、聊天或静默的选择。
- 入队不抢占聊天。关闭、修改、删除、过期后的唤醒在执行前复核；失败沿 scheduler 退避。普通最终正文按 QQ 分句投递，明确静默也按 once/persistent 规则成功结算。
- 工具事实与 `remember_experience` 使用原会话/角色记忆，经历在终局后发布。是否浏览、回复或留下经历由模型结合当前聊天决定；实际来源工具提供证据，工具摘要不替代角色感想。

## 通知来源与结算

`prepare_notifications` 检查当前账号仍为绑定 UID，分别轮询 replies/mentions；返回必须包含 `source_ids/unread_source_ids/next_cursor`。程序保存来源及游标，再由 [Jobs 活动存储](../jobs/store/activities.py) 将未处理来源绑定该次 `decision_id`。账号变更、协议缺失、调用失败均作为错误，不当作无通知。

空来源以 `silent` 结算，不请求模型。非空来源通过真实引用提供，正文由模型调用 `bilibili_notifications open` 读取。待处理或已成功交接的来源去重，失败/撤销/丢失可在后续真实触发时重交。来源受理不证明已经回复平台；最终交付或静默由 [initiative outcome](../initiative/outcome.py) 结算。

## 管理与历史兼容

[HTTP 路由](../routes/activities.py) 的 GET/POST `/admin/activities/bilibili` 使用 admin 鉴权，提供 run/status/configure/stop。当前聊天停止使用普通会话停止入口；这里的 `stop` 只处理历史后台 Jobs 的准入撤销与实际任务控制，保留已有成功终态。

历史绑定的 Agent ID、Jobs 和记忆域用于回查；新账号绑定的 `agent_id` 为空。`reconcile/withdraw` 查询历史 pending 决定，撤销对应任务并将决定记为 `superseded`；存储查询排除 `mode=conversation`，保护当前排队唤醒。消息路由依据持久绑定拒绝重启历史活动 Agent。迟到结果和旧待发布笔记仍回到各自原目标，已发布经历保留。

旧 `max_duration_minutes` 设置按原值读取为 `wrap_up_after_minutes`。兼容读取与账号绑定沿现有存储完成。

## 验证

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_initiative_activity_extensions tests.test_initiative_activities tests.test_role_activities tests.test_role_activity_routes tests.test_initiative_upgrade -q
.\.venv\Scripts\python.exe -m unittest tests.test_initiative_scheduler tests.test_initiative_lifecycle tests.test_qq_initiative_delivery tests.test_experience_memory tests.test_agent_session_runtime -q
python scripts/check_backend_documentation.py
git diff --check
```

这些用例检查同域聊天/工具/经历、原生配对、前缀冻结、静默成功、通知去重和失败重交、历史任务退出及普通子代理。真实 QQ 调度和自然聊天召回需部署验收；离线测试不证明自动规则已启用。
