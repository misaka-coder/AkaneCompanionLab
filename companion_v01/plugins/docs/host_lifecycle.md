# Worker 宿主的启动、监督与收尾

[模块地图](../README.md)区分父侧版本运行时、worker 和共享宿主服务。本篇负责 worker 内 `PluginHost`；[调用专题](invocation_and_services.md)描述执行作用域，[贡献专题](contributions.md)描述公开目录与事件。

## 一个宿主的状态与锁

[process/worker.py](../process/worker.py) 创建 [host/runtime.py](../host/runtime.py) 的 `PluginHost`，各 mixin 共用同一登记表、端口、锁和生命周期状态。[initialization.py](../host/initialization.py) 只建立配置、空表、通知 ledger 和同步对象，不发现或加载插件；禁用选择不触发加载。生命周期所在 loop 由真实启动捕获，adapter 的异步资源属于该 loop。

[lifecycle.py](../host/lifecycle.py) 用 management lock 串行 start/prepare/activate/restart/stop，内部 lifecycle lock 保护状态转换；invoke lock 协调准入、计数和 stopping/active 发布。`created` 可绑定端口，启动后 [bindings.py](../host/bindings.py) 拒绝更换资源、能力、连接、制品、任务与事件服务；broker 从当前 generation 的登记快照构建，宿主开始停止即拒绝新派发。

## 从加载到接纳

1. [startup.py](../host/startup.py) 发现已安装 entry point，把本次状态、adapter 与能力集中放入 `StartupPlan`；发布使用同一批接纳结果构建贡献快照。
2. [loading.py](../host/loading.py) 在 `entry_point.load()` 前调用 [分发制品审计](../../docs/shared_primitives.md#artifacts)，检查唯一分发、名称和版本；工厂须零参数，manifest 类型、插件 ID、API/制品版本、权限和服务/连接声明必须有效。加载不是任意源码目录旁路。
3. [activation.py](../host/activation.py) 建 `_StagedRegistrar`，先绑定 scoped 端口再同步调用 register。`storage.write` 的私有目录在 register 前注入；需要的资源/能力/连接/通知 provider 未接好返回明确失败。
4. [registrar.py](../host/registrar.py) 执行声明权限和贡献契约，注册结束 seal；[registration.py](../host/registration.py) 要求 register 同步返回 None，拒绝 awaitable、重复 adapter、命令/技能冲突和空贡献。插件可只提供服务、命令、事件、Hook、后台服务、提示或技能，不强制有模型工具。技能根核验沿 [Skills 来源隔离](../../skills/README.md#来源与插件隔离)。
5. [capabilities.py](../host/capabilities.py) 枚举 adapter 能力，调用 [contracts.py](../host/contracts.py) 校验接口、descriptor、输出声明和贡献策略，编译规范 schema 快照。[timing.py](../host/timing.py) 对激活调用执行既有可选超时与取消区分；业务调用超时是显式配置，不由声明目录强加。
6. 接纳后 [dependencies.py](../host/dependencies.py) 在正常启动中计算服务顺序、检查依赖健康并撤回失败/等待依赖的插件及其能力，关闭所属 adapter；prepared 路径把跨 worker 依赖检查交父侧完整候选处理。

## 准备与激活的交接

`prepare()` 完成加载、注册和声明核验，状态为 prepared，不做 health 和后台启动；`activate_prepared()` 在父侧依赖/准入门控后检查真实 adapter health，再启动服务。health 失败保持真实失败状态，由候选生命周期收尾；下一次启动会先清掉残存接纳对象。

父侧 [generations/lifecycle.py](../generations/lifecycle.py) 的普通更新检查实际替换集合；当前 builder 重建全部启用 worker，因此 busy 不能仅按一个插件判断。它与 worker 回调 reservation 共用准入边界；busy 不发布、不自动排队，候选要清理。通过 reservation 与 service scope 准备后才进入 updating 并激活；期间新调用不可用，但已完成输出的 grant 不因这个短窗口撤销。失败回滚旧活动指针、scope/reservation 和选择，保留候选清理结果。prepare 会执行注册代码，已获准启动的服务也可能已有外部副作用，清理不撤销这些事实。

worker 内 `restart()` 排空、关闭后按现有选择重建实例，推进 generation；它不声称 Python 模块热重载。真正换代码由父侧替换 worker，部署生效仍按模块地图操作。

## 后台服务监督

[background.py](../host/background.py) 按 `(plugin_id, service_id)` 建独立 task 和 controller，[jobs.py](../host/jobs.py) 的 `run_supervised_job` 每次仅 await 一次 `job.start(controller)`；这不是持久任务 Store，也没有自动重跑业务。启动让所有任务获得一次调度机会，即时退出会进入快照而非假 ready。

所有任务结局都被消费；回调核 controller 与 task 对象仍为当前登记，旧服务迟到完成不能覆盖重启后的状态。非关闭期取消、异常、自然退出分别报告 job_cancelled/job_failed/job_exited，并使宿主 degraded，兄弟服务继续运行。关闭先通知全部 controller，再逆序调用 stop，等待既有预算后取消剩余 task，记录 stop 失败/超时。重试激活会先清理旧登记，不把监督当作可重放副作用的重试器。

## 取消与清理

[cleanup.py](../host/cleanup.py) 先在 invoke lock 下标 stopping、协调事件撤回，再等 inflight_zero，停止后台服务、逆序关闭 adapter、清空登记并解除 runtime loop。配置了调用与制品组合期限时，inflight 等待超时后仍继续后续清理，不能把此 stop 快照解释成所有外部操作一定已撤销。

`complete_cleanup` 使用共享 drain 抵抗重复取消，在清理结算后按调用要求重新传播取消。激活失败封存 registrar、逆序关闭暂存 adapter；按对象身份避免重复 close，单个 close 受期限约束并累积失败计数，不用清理失败覆盖原激活原因。[models.py](../host/models.py) 保存内部接纳/失败与公开状态结构，[constants.py](../host/constants.py) 集中现有限额和安全公共标识；状态快照不暴露私有目录。

## 验证入口

- [test_plugin_host.py](../../../tests/test_plugin_host.py)：惰性初始化、审计先于导入、schema 接纳、幂等生命周期、逆序关闭和重启。
- [test_plugin_host_boundaries.py](../../../tests/test_plugin_host_boundaries.py)：失败 prepare 重试前清理、重复取消排空、旧 job 不能覆盖新状态、启动后不可重绑。
- [test_plugin_candidate_activation_gate.py](../../../tests/test_plugin_candidate_activation_gate.py)：busy 不调用 health/start，失败保留旧授权和指针，updating 拒绝新执行但允许已完成输出，候选清理失败如实报告。
