# 插件完整代次、调用准入与退役

返回[插件地图](../README.md)。制品审阅、权限批准与持久选择见[安装管理](installation_and_management.md)。代次是完整活动集合；声明快照不是 worker 保活租约。

<a id="runtime"></a>
## 唯一运行对象与稳定代理

[bots/bindings/plugins.py](../../bots/bindings/plugins.py) 装配根 [PluginGenerationRuntime](../runtime.py)，它持有候选 builder、生命周期锁、当前选择和唯一 [ActivePluginGeneration](../generations/runtime.py)。后者组合 bindings/lifecycle/dispatch，持有活动指针、condition、publication lock、调用 lifetime、能力 grant 及稳定 event/Hook/QQ broker。构造这些对象不启动插件进程。

根 runtime 将候选事件 provider 接到同一个稳定 broker；start/restart/reconfigure 在原锁内构建和发布，不创建第二事件或执行系统。候选构建/激活失败保留具体 plugin_id/reason/schema_errors，活动集合若仍可用则保持它。busy 返回 `published=false`，不更新原选择，未发布候选由 `discard_candidate` 收尾，不自动排队更新。构建成功、已发布、清理完成是不同事实。

<a id="candidate"></a>
## Prepare 完整候选与不可变贡献快照

[candidate.py](../generations/candidate.py) 校验选择与服务绑定，从制品 resolver 获取每个启用插件的真实 site、实现修订和批准权限，创建 worker，绑定既有资源/能力/连接/任务/通知端口，再并发 prepare。builder 当前重建全部启用 worker，没有无关插件增量复用；因此更新某插件时 busy 检查涉及整个实际替换集合，而非请求参数中的一个名字。

prepare 只完成加载/贡献与依赖准备，不执行 health/background activation；插件注册代码已执行，独立进程并非 OS 沙箱。服务依赖解析与 provider 选择沿 [contributions/dependencies.py](../contributions/dependencies.py)，可等待依赖的记录保留 waiting_dependency；不能把尚未满足依赖写成已运行服务。

[snapshot.py](../generations/snapshot.py) 校验完整选择、worker endpoint 和贡献索引，形成不可变集合。按插件 ID 排序的索引不替代依赖顺序；`activation_order` 独立保存 prepared 候选的依赖次序，空顺序表示已经激活的快照。Skill roots 使用共享 [ContributedSkillRoot](../../skills/contracts.py) 与原 provider，包安全及目录/按需加载归 [Skill 模块](../../skills/README.md)，不另建一套技能状态。

<a id="publication"></a>
## 发布门禁、激活与失败恢复

[lifecycle.py](../generations/lifecycle.py) 的 publish 用 publication lock 串行整个切换，并在共同 condition 内检查实际 calls；旧 worker 回调由 `reserve_update/release_update` 与调度共用门禁。流程如下：

1. 校验候选 ready、runtime 未停止、候选未在退役；按实际被替换进程计算 busy。
2. 普通更新若有实际调用则拒绝；再依次 reserve 旧回调入口，后续 reservation 失败须释放已获准部分。
3. 准备所有新 service scope，尚不撤销旧 task/capability authority；将状态置为 `updating`，释放线程 condition 后按 activation_order await activate。
4. 激活通过后重新核对 ready，撤销被替换 task generation，更新能力 grant/撤销待执行任务，标记已移除插件 lifetime withdrawn，再原子切换活动指针和 generation。
5. reconcile 事件订阅，安排旧进程退役，等待已达到安全无调用边界的清理，而非无条件等待长调用。

`updating` 阻止新调用，不排队，也不偷偷使用旧 worker；`plugin_update_in_progress` 是真实不可用状态。它不是撤销已完成输出的 grant。激活失败在发布前恢复 service scopes、reservation 和原状态，旧选择/活动指针保持；根 runtime 清理候选并附真实 cleanup 结果。某个候选后台服务可能已在后续候选失败前执行，stop/回滚不能撤销已经产生的外部副作用。

指针公开之后事件 reconcile 失败只记录 `plugin_event_reconcile_failed`，继续持有已发布 worker，不能把它们当作被拒候选删除。取消发布也须等待内部事务达到终态后才抛取消，不留悬空指针。显式停用/卸载属于 withdrawal，保留撤销通道，不能让普通 busy 门禁使用户无法收束工作。

<a id="bindings"></a>
## 声明冻结、当前 grant 与输出交付

[runtime.py](../generations/runtime.py) 在同一 condition 下捕获 descriptor、声明指纹和 `_CapabilityGrant`；没有活动代次时无可捕获绑定。`PluginCapabilityBinding` 不持有旧 worker。Agent 整轮、后台排队任务与冻结声明均不因持有 handler 而阻塞旧进程退役，声明仍沿原压缩代际刷新，真正调用时使用当前实现。

[bindings.py](../generations/bindings.py) 区分：

- `_binding_live`：必须 active、grant 是当前未撤销对象、当前 process 存在且 running，才允许新执行。
- `_grant_current` / `delivery_allowed`：只核对已完成输出的 authority 仍有效，在 active/updating 均可成立，不给新 invoke 授权。

同一 capability 更换 owner、被删除或明确撤销会作废旧 grant；重新启用不复活旧 handler/旧任务。暂时 updating 后失败恢复不应伪造撤销已完成输出。

<a id="leases"></a>
## 实际调用计数与短组合服务作用域

`_ProcessLifetime` 保存 process、calls、withdrawn、retirement 和 service-scope 状态。capability 准入、event/Hook/QQ 调用及 `service_scope` 在 condition 下增加实际使用计数，finally `_release` 减计数并唤醒退役检查。

`service_scope` 仅保护一次 before/wrap/after 等组合服务操作，期间普通更新 busy；不覆盖整轮模型工作、Agent 等待或排队任务。它与发布时建立的进程服务回调 scope 属不同层次，不应笼统表述为“整个对话一直持有旧插件”。`retained_site_dirs` 只供安装清理保留活跃/未确认退役文件，私有路径不进入公共状态。

<a id="dispatch"></a>
## 调用当前实现、参数验证与撤销

[dispatch.py](../generations/dispatch.py) 在共同锁内验证当前 grant，解析当前 process/descriptor，检查真实 InvocationContext 的身份限制并按当前 schema 归一化参数。旧声明参数不兼容返回 `plugin_contract_changed`，在执行前拒绝；只有验证通过才租用进程、登记 pending task 并调用 worker。调用 finally 释放租约与 pending；grant 撤销触发取消，实际 worker/回调收束沿原执行链。

event 订阅要求当前 plugin_id/generation_id 匹配，不能把旧 emitter 的 scope 继承给新 handler；Hook 和 QQ 也只在 active 状态取对应租约，返回真实 unavailable/失败，不以稳定 broker 对象存在推断底层 worker 可用。模型工具 handler、服务与程序调用继续经各自既有审批、预算和执行器；此层版本绑定不创建另一套授权。

<a id="retirement"></a>
## 撤销、取消与可观察清理

显式 stop 撤回活动指针、撤销 generation task 和 capability grant、取消 pending 并将所有 lifetime 标记 withdrawn；事件 reconcile 与退役完成后才转 stopped。普通替换让退出调用归还计数；`_retire_lifetime` 等到 calls 为零，再调用 process.stop 和关闭服务 scope。

stop 返回 ok 仍必须确认 status=stopped 且 process 不再 running；否则记录 stop_incomplete。scope 关闭失败、stop 失败均保留在 `_cleanup_failures` 与 lifetime 台账，不删掉未确认资源，也不把原激活错误覆盖成清理错误。`discard_candidate` 仅处理未成为当前活动集合的 worker，并等待其实际退役。公开状态区分 cleanup_status=draining/failed/completed、retiring_process_count、cleanup_failures；活动集合健康不等于旧资源全部已清理。

## 验证入口与断言

- `tests.test_plugin_candidate_activation_gate`：busy prepare 后不启动后台、回调 busy、激活窗口拒绝调用但允许旧输出、依赖顺序、部分激活失败保留旧指针、stop 失败可见、取消等终态。
- `tests.test_plugin_busy_switch`：共同准入、reservation 释放、切换期间调用只入当前 worker、旧参数在执行前拒绝。
- `tests.test_plugin_generation_freeze`：排队 job 不持有旧 worker、使用当前兼容实现；多次空闲升级不积压进程；同步/流式模型等待不 pin worker；停用再启用不恢复旧 grant；reconcile 失败保留已发布候选。
- `tests.test_plugin_generation_boundaries`、`test_plugin_active_generation` 及相关服务/安装消费者：发布、撤销、真实停止与 retained files。

测试断言是局部机制依据，不替代真实外部依赖/通知/后台服务验收；普通更新目前仍是完整集合重建，不能把 busy 门禁写成增量更新已实现。

2026-10-31 移除整轮旧 worker 持有、保留实际调用/回调与短组合服务的取舍，见[原执行单](../../../docs/archive/plugin_busy_switch_20261031/plugin_busy_switch_simplification_execution_20261031.md)和[本地交付报告](../../../docs/archive/plugin_busy_switch_20261031/plugin_busy_switch_simplification_report_20261031.md)。它们保留当时旧夹具失败、受控安装和后端尚未加载的边界，不是今日安装或重启指令。
