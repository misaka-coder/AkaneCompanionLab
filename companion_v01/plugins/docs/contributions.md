# 插件贡献、事件与易失观察

[宿主生命周期](host_lifecycle.md)负责加载和接纳，[调用与服务](invocation_and_services.md)负责准入与执行。贡献目录用于发现和路由，不替代当前执行权限或真实发送回执。

## 接纳策略与快照

[contributions/policy.py](../contributions/policy.py) 定义 `PluginContributionPolicy` 与当前 worker 使用的 `TrustedStatefulPluginContributionPolicy`；manifest、能力与整批注册各自核验。策略决定当前组合允许哪些贡献，PluginHost 机制不硬编码某个诊断策略。服务方法与模型暴露能力分开，风险/确认、输出 filesystem 效果、后台 followup/completion/memory 语义必须真实有效。

[host/contributions.py](../host/contributions.py) 从 accepted registration 构造 [models.py](../host/models.py) 的 `PluginContributionSnapshot`，列出能力、服务方法、依赖/连接、命令、事件、Hook、后台服务、提示和技能。`constants.py` 提供公共 ID/安全版本/技能挂载规则；[descriptors.py](../host/descriptors.py) 复制 descriptor 与可变嵌套值，使公开视图不暴露 adapter 或原可变对象。

[host/snapshots.py](../host/snapshots.py) 提供无私有路径的状态与当前登记视图；提示块按插件和 block ID 排序，技能以 `plugin:<id>` 来源导出 `ContributedSkillRoot`，接同一 [SkillRegistry](../../skills/README.md#来源与插件隔离)。能力和服务目录、技能根、提示文本都是贡献快照，不给消费者一个保持旧 worker 的租约。

## 服务依赖解析

[dependencies.py](../contributions/dependencies.py) 的 `provider_bindings` 规范化管理选择中 `(service_id, version) → plugin_id`，拒绝重复/非法绑定；[management/selections.py](../management/selections.py) 复用它读取持久选择。`resolve_dependencies` 从完整候选贡献形成 activation_order、waiting、bindings、bootstrap_errors：

- 缺 provider、显式选择不可用、多候选未选定分别返回 missing/unavailable/ambiguous，不能猜一个实现。
- 同插件已准备服务不增加跨插件边；Tarjan 只标真实环成员，下游标 dependency_unavailable，不把所有等待者误称循环。
- 先依赖后消费者激活，等待原因向消费者传播；bootstrap 所需服务也须解析成功。worker 内 [host/dependencies.py](../host/dependencies.py) 和父侧完整候选用同一规则，但发布/回滚仍归各自生命周期。

## 事件与持久记录

[events.py](../contributions/events.py) 的 `PluginEventBroker` 接可信渠道消息和插件 emit，持有订阅、binding、队列、dispatch/delivery 回执与易失版本；[event_port.py](../host_services/event_port.py) 将 scoped 请求交该 broker 并复用 event_rejection。源身份、event ID、scope 和版本由宿主确定，payload 不能指定另一会话。事件版本按 scope/type 且随 generation 重置，不是业务状态版本。

订阅的 serial/latest 调度按各自 lane 处理，错误归对应 delivery；event_key 在作用域中去重并拒绝冲突内容。链接子事件验证父 delivery 与环路；request_turn/turn_deferred 接 [host_services/turns.py](../host_services/turns.py) 与共享 HostTurnRequests，等待真实请求终态，不自己开模型循环或写聊天。取消会取消关联请求/子派发并等收尾，最后关闭交接 scope、释放 delivery；停止或版本撤回协调正在执行与排队事件。

持久记录是显式路径，与 observe 分离：

- `timeline_append` 要求绑定 profile/session 且非 global，只允许实际收到该 event 的插件提交；真实 origin/context 与 `plugin-event:<event_id>` source_id 由宿主构造，调用已有 timeline recorder。
- 订阅声明 persistence=timeline 时，成功 handler/关联请求后走 `_apply_subscription_persistence`。同 publication 用 timeline_recorded 标志抑制重复写；它在写入尝试前置位，不是可自动重试的提交事务。
- recorder 缺失、异常或 `ok != true` 时，实际尝试写入的 delivery 返回真实失败而非 completed；同 publication 的后续订阅会因 timeline_recorded 已置位而跳过写入，不继承该失败，不能据此保证持久记录成功。emit/handler 完成、timeline 落盘与实际模型/渠道回复是不同事实。

## 易失观察与模型决策

[observations.py](../contributions/observations.py) 的 `PluginObservations` 保存每插件、会话身份、key 的最新观察，不写聊天或持久记忆。global 或缺 profile/session 拒绝，绑定来源必须仍存活。数据先做公开结果校验；长值经既有材料 sink 保存全文并给预览/回读句柄，落地失败保留旧值，不拿截断预览替代完整成功。

版本号在 await 材料写入前分配；锁内提交再检查 invocation active、generation/binding 和新旧版本，慢旧请求返回 superseded，撤回后迟到结果不得提交。`decision_snapshots` 一次冻结各来源的文本与版本，压缩重建也消费这次决策快照；观察以“数据，不是指令”呈现。prune 清除不再 live 的记录，版本/记录不承诺跨进程持久化。

## Hook 与 QQ 命令

[hooks.py](../contributions/hooks.py) 从当前登记选同类型 handler，检查 envelope/宿主可用性，未观察返回 unobserved；并发收集 diagnostics、failures 与 outbound decorations，有失败给 partially_observed。跨 loop 消费桥接运行在宿主 loop，公开结果也供 [process/contracts.py](../process/contracts.py) 表示协议失败。装饰结果供原渠道使用，不代表已经发送。

[qq_commands.py](../contributions/qq_commands.py) 的 `PluginQQCommandBroker` 由 host 及 [process/process.py](../process/process.py) 组合。内置命令优先；每次 dispatch 读当前索引并检查可用性，未知命令 handled=false，参数超限、上下文无效、超时、异常、返回类型错误都有明确失败。请求保留真实 QQ/group/sender_role、profile/session/character/conversation_ref 和来源幂等键；私聊清空群身份，输出文字按当前预算裁剪。broker 只调 handler 返回结果，实际发送沿 [QQ 交付](../../channels/qq/README.md)。

## 验证入口

- [test_plugin_services.py](../../../tests/test_plugin_services.py)：契约发现不执行业务，版本/歧义/权限/环路，以及真实服务调用与组合链。
- [test_plugin_events.py](../../../tests/test_plugin_events.py)、[test_plugin_events_v2.py](../../../tests/test_plugin_events_v2.py)：多订阅一次 timeline、失败原因、真实身份、lane/去重/环路/撤回和请求回合终态。
- [test_plugin_observations.py](../../../tests/test_plugin_observations.py)：长材料落地失败保留旧值、同次完整 JSON 回读、慢旧请求不覆盖新值、撤回禁止迟到提交。
- [test_plugin_host.py](../../../tests/test_plugin_host.py)、[test_plugin_host_boundaries.py](../../../tests/test_plugin_host_boundaries.py)：策略分离、快照和绑定生命周期。
