# 插件调用、宿主服务与结果结算

[宿主生命周期](host_lifecycle.md)负责登记/关闭；[贡献专题](contributions.md)负责声明与事件。执行经父侧活动绑定、IPC 和 worker 同一 PluginHost，宿主服务适配器复用既有执行器、文件、配置和任务服务。

## 实际准入与作用域

[host/invocation.py](../host/invocation.py) 在 invoke lock 下检查 active/degraded、真实能力登记、Typed `InvocationContext` 和工具身份限制，再增加 inflight 计数。`invoke_registered_capability` 先按接纳时规范 tool spec 校验输入；失败不进入 adapter，成功使用规范参数并保存独立参数快照。异常和非 CapabilityResult 返回结构化失败，不制造成功。

[host/scopes.py](../host/scopes.py) 根据已登记能力或事件建立 `ResourceInvocation`，携带插件、generation、连接声明、权限、私有值和父级事件 origin/delivery。初始化在父 scope 仍为 current 时执行，保证嵌套调用继承捕获来源；随后设置 ContextVar，退出先 reset，再清理。即便 factory/initializer 在 handler 前失败，finally 仍释放 admission 并在计数归零时置位 inflight_zero。

事件执行核 generation；订阅声明 request_turn 时可把已成功打开的 scope 交 broker，供请求共享回合并等真实终态。初始化失败不能因 keep_scope_open 泄漏；broker 完成请求后负责最终 aclose。资源工作目录、反向任务和连接的实际 cleanup 沿同一 scope，参见 [resources.py](../host_services/resources.py)、[callbacks/scopes.py](../callbacks/scopes.py)。

## 跨循环取消

[host/consumer.py](../host/consumer.py) 将同步引擎线程的调用投到已激活 adapter 所属 runtime loop；不可用 loop 明确返回 host_unavailable，不另开 loop 执行 adapter。同 loop 直接 invoke，跨 loop 用 run_coroutine_threadsafe 保留真实任务与结果 future。

取消时请求取消 lifecycle-loop 的真实 task，而不是取消会提前确认的 concurrent future；shield 等待真实终态与 scope 清理，重复取消继续排空。adapter 在取消后实际完成可以返回最终成功结果；超时也先排空，不能把已完成副作用伪装成可安全重试的未执行。

## 端口权限与绑定身份

[host/ports.py](../host/ports.py) 在注册前按 manifest 声明绑定 scoped 资源、能力、连接、通知、事件、任务及技能等服务；[host/bindings.py](../host/bindings.py) 负责 created 阶段注入原 provider。端口存在不等于任意会话或全局授权。

父侧 [process/lifecycle.py](../process/lifecycle.py) 对有安装审批收据的 ready permissions 与批准集合做精确相等校验，差异拒绝激活。[process/invocation.py](../process/invocation.py) 的 `_callback_permissions` 被普通调用、service_tick 使用的服务作用域和独立后台服务作用域共同消费：有审批时使用已核验声明；旧的无审批收据进程保留其他声明权限但去掉 `connection.*`。该分支不是所有权限一律求交或全部拒绝。

服务级空 `InvocationContext` 不得到会话连接、工作目录；[连接端口](../host_services/connections.py) 和反向回调入口都核真实 profile/session，缺失时在调用 provider/分配目录前返回 context_required。[事件/观察](contributions.md#事件与持久记录) 同时拒绝借 global scope 或 payload 选择会话身份；global 纯计算与绑定会话资源是不同授权边界。

共享能力、服务依赖与模型连接沿 [host_services/capabilities.py](../host_services/capabilities.py) 的原 admission/ExecutorBroker、审批和取消链，当前选定的 QQ 配音专用内部入口见[模块地图](../README.md)，不能把内部用途例外扩展到 IPC 或普通 call_service。

## 冻结目录与输出授权

[generations/bindings.py](../generations/bindings.py) 的调用租约只保护实际执行或一次组合 service_scope，不延长整轮 Agent、冻结模型声明或排队任务的 worker 寿命。实际调用解析当前实现并验证当前参数；停用后旧排队任务不因再次启用自动复活。

声明快照是目录事实，执行 grant、delivery grant 与 worker lifetime 分别检查。短暂 updating 中已完成结果仍可交付，但新执行被拒绝；显式撤销/停用影响 grant，不能仅凭保存的 descriptor 或旧 scope 把权限续期。输出物化、交付许可和渠道发送分别负责，文件已存在不证明已发送。

## 公共结果与制品落地

[host/artifacts.py](../host/artifacts.py) 的 `_finalize_capability_result` 在 adapter 只执行一次之后结算：

- 已结算依赖结果通过 [forwarding.py](../results/forwarding.py) 关联回执转交，仍校验消费者输出 schema，不重复包装或执行。
- 普通结果由 [host/results.py](../host/results.py) 做公开 JSON/体验投影、保留 canonical value 并校验输出 schema；schema 不符报告 `execution_status=completed`、`retryable=false`。错误结果保留真实业务原因，不以重新执行修复格式。
- ManagedArtifactPayload 只允许成功结果、唯一 generated_file 输出声明、write 权限及真实 sink；带来源/修订还需 resource.read。先校验公开 payload 和全部 draft，总字节预算超限时不写入；缺 sink 或声明返回明确错误。
- 按 draft 逐一物化并规范化引用，失败时保留已经完成的引用，返回 partial/具体失败原因；不会宣称批次原子回滚，也不会重做 adapter。调用取消按真实取消传播，物化超时/失败单独报告。

真正制品登记由 [host_services/artifacts.py](../host_services/artifacts.py) 接到共享材料服务，worker outbox/跨进程搬运由 [process/artifacts.py](../process/artifacts.py) 负责；结果事件只是交付请求，不等于客户端发送完成。

## 验证入口

- [test_plugin_host_invocations.py](../../../tests/test_plugin_host_invocations.py)：scope 初始化失败释放计数、事件 scope 成功交接、跨 loop 取消等真实终态。
- [test_plugin_permission_projection.py](../../../tests/test_plugin_permission_projection.py)：三 lane 同投影，未绑定连接不调用 provider、资源不分配 temporary。
- [test_plugin_host.py](../../../tests/test_plugin_host.py)、[test_plugin_managed_artifacts.py](../../../tests/test_plugin_managed_artifacts.py)：schema 错误不重执行，总预算写前拒绝、第二制品失败保留第一份引用。
- [test_plugin_generation_freeze.py](../../../tests/test_plugin_generation_freeze.py)、[test_plugin_candidate_activation_gate.py](../../../tests/test_plugin_candidate_activation_gate.py)：声明冻结与实际调用/输出 grant 的分离。
