# 插件进程、协议与反向回调

[模块地图](../README.md)负责装配与版本发布；本专题说明一个 worker 的父侧状态、控制通道及回调生命期。公开插件接口见 [SDK](../../../akane_plugin/README.md)，结果文件交接见[结果专题](results.md#artifacts)。

<a id="process"></a>
## 进程状态与启动

[PluginGenerationProcess](../process/process.py)组合 lifecycle、transport、invocation、dispatch，持有独立 generation ID、请求队列、读线程、写锁、真实在途计数、回调 router、outbox 与技能导出根；worker 内另有自己的 PluginHost。安装器 `_probe` 和 generation 候选均使用此进程入口。QQ command broker 先匹配宿主命令，再交对应 worker；它不是第二个渠道发送器。

[lifecycle.py](../process/lifecycle.py)启动 `python -m companion_v01.plugins.process.worker`。父侧先校验 ready 的协议、代次、插件身份、prepared/active 状态、贡献形状；approved_permissions 非 None 时，ready 权限集合必须与其精确相等，再发布脱离可变对象的声明快照。prepare 只准备登记，activate 才进入健康检查与后台服务启动；不能以 ready/prepared 推断运行依赖可用。启动失败终止已创建子进程；stop 请求后等待实际调用退出，默认停止等待不设期限，最终关闭管道/reader、撤销回调并清理本代次 outbox/技能副本。已关闭进程再次 stop 仍会重试尚未确认结束的回调清理。

[worker.py](../process/worker.py)从指定 site 查插件 entry point、构建 PluginHost、绑定资源/能力/连接/事件/任务/通知回调及 outbox sink，按 prepare 或 start 输出 ready。服务回调使用宿主给定 service_scope_id；worker 内 ResourceInvocation 和 request ContextVar 只关联父侧已登记 scope，不自行授权。worker 保存原 stdout 给协议，插件 print 转往 stderr；父侧状态快照不公开私有目录。进程隔离和插件私有目录是生命周期/命名空间边界，不是操作系统文件沙箱。

<a id="protocol"></a>
## 请求关联与编码

[protocol.py](../process/protocol.py)定义版本与响应基础字段；[transport.py](../process/transport.py)通过逐行 JSON 控制通道关联 request_id，并验证响应 generation_id/type。发送前完整检查 JSON、有限数值和 UTF-8，成功编码后才登记 waiter、改变停止准入与写管道；失败不会遗留等待者。EOF 使所有等待者收到退出事实，未知响应不冒充另一请求。回调返回不可编码时发送同 callback_id 的 `callback_result_invalid`，不把内部对象或异常路径塞进公共响应。

控制管道不随 Windows 代码页或 `PYTHONIOENCODING` 改变：worker 在入口只把协议 stdin/stdout 设为严格 UTF-8；父侧按字节分行，再严格解码每一帧。收到非 UTF-8 帧时无法信任 request_id，因此本次握手或当前等待中的请求得到 `plugin_generation_protocol_invalid`，不尝试 GBK、不替换字符、不回显原始行。此约束不适用于[普通命令的显示输出](../../execution/docs/process_and_output.md)。

[codec.py](../process/codec.py)投影 descriptor、InvocationContext、Result、通知、Hook 和 QQ 命令。宿主捕获的会话/角色/授权 actor 与 global_scope 形状接受明确校验；Result 的 value（包括 None/False/0）及 followup 保留。JSON snapshot 不附加业务大小上限，预算由消费者与资源策略拥有。[contracts.py](../process/contracts.py)校验 ready 声明并构造公共失败；[dispatch.py](../process/dispatch.py)经同一通道派发 Hook/QQ 指令，编码/进程失败按各自结果类型返回。其取消发送 cancel 并释放本地等待，与能力调用的终态等待不是同一种保证。

[event_payload.py](../process/event_payload.py)仅对内置容器和白名单 channelcore 类型做可逆投影，解码不按输入类名任意导入；当前仓库直接消费者是[冷导入回归](../../../tests/test_voice_runtime_imports.py)，实际 worker 的事件载荷走 codec/JSON 路径，不能据该辅助模块认定 IPC 已使用可逆类型投影。

<a id="invocation"></a>
## 实际调用与取消终态

[invocation.py](../process/invocation.py)先在父侧登记 ResourceInvocation 再发送实际 invoke/event.invoke，保存已验证参数、权限、连接声明、事件来源和能力身份。普通调用、begin_service_invocation 与后台服务工厂共用 `_callback_permissions`：没有安装审批回执时只剥除 connection.*，保留其它声明权限，而非每次做简单权限交集；长期服务沿同一投影。未绑定 profile/session 的服务不会因此获得连接或会话临时目录。

能力调用取消先撤销父侧 grant，再发送 cancel；即使 worker 捕获取消也不能恢复 grant。父侧 shield 等待真实终态，重复取消不提前删除 worker 正在使用的输入副本。真实 cancelled 才抛取消；实际成功或远端完成未知的错误保持原事实，已确认成功的制品交接仍完成一次。finally 排空 scope 并平衡实际在途计数。event.invoke 沿其事件结算路径返回，不额外套普通能力制品物化。

<a id="callbacks"></a>
## 回调权限、更新预约与排空

[router.py](../callbacks/router.py)组合 [scopes.py](../callbacks/scopes.py)、[scheduling.py](../callbacks/scheduling.py)、[host_ports.py](../callbacks/host_ports.py)。请求必须匹配协议、generation、callback ID；资源/能力/事件/任务/连接使用父侧登记的活跃 invocation，而非 worker 提交的身份。连接回调在调 provider 前拒绝 global_scope 或缺少 profile/session；事件 emit、bind、observe、request_turn 分别检查对应授权。通知走已绑定 scoped 通知端口，未配置明确不可用。

作用域 finish 先 revoke 再 aclose，清理失败保留已撤销对象以供重试；旧 scope 的迟到清理只移除仍为同一对象的登记。scope 文件在真实 pending 操作退出后才删除。router 的 reserve_update、调度提交及真实 `_host_call` 计数共用锁；Future 已取消不代表底层连接/资源/通知退出，计数直到 finally 才释放。已预约更新明确拒绝新回调，不默默排队；重复 callback ID 不重复提交。

[worker_ports.py](../callbacks/worker_ports.py)负责关联回调及结果编解码，发送异常也清 pending。能力/事件/任务取消会发送 callback_cancel 并继续等父侧真实结算；资源/连接/通知取消则释放 worker waiter 并传取消信号，真实宿主操作仍由父侧 scope/更新门禁收束。必要的 fallback loop 由 router 独占，关闭先取消/排空任务再关 loop；线程超时保留句柄并报告 `callback_cleanup_incomplete`，后续 close 可重试，不把超时写成成功。

<a id="skills"></a>
## 技能根与私有文件

[skills.py](../process/skills.py)将已核验技能复制到 generation 私有 staging，复验名称/指令摘要后原子替换；ready 只发布技能名和不透明 mount alias。父侧从自己持有的导出根重建路径，检查相对归属、alias格式、名称去重和声明集合，再复验技能包；路径不由 worker 公共字段直接指定。活动根沿原 [SkillRegistry](../../skills/README.md)发现/加载，进程停止后不再提供这些根。

[file_io.py](../process/file_io.py)按块复制并核对实际尺寸；取消通知复制线程，等待其真实结束后再让调用者清理临时文件。输入资源副本和 outbox 均复用此原语，不能只取消 asyncio Future 就删除仍在写入的文件。

## 验证入口

- [进程边界](../../../tests/test_plugin_generation_boundaries.py)：非法 JSON/UTF-8 不登记 waiter、无效回调回相关失败、启动/作用域失败清理。
- [终态](../../../tests/test_plugin_generation_terminal.py)：真实 worker 捕获取消后的成功、失败、取消及制品；[回调边界](../../../tests/test_plugin_callback_boundaries.py)：重复提交、反复取消、迟到清理、fallback 排空。
- [权限投影](../../../tests/test_plugin_permission_projection.py)、[更新忙碌](../../../tests/test_plugin_busy_switch.py)：三入口权限一致、无身份不调 provider、取消 Future 后真实端口仍阻止更新。
- [技能](../../../tests/test_plugin_skills.py)、[资源](../../../tests/test_plugin_resources.py)：原 registry 与 scope 副本、真实解析子进程取消清理。修改协议还需核对两端 codec、worker 与实际调用方，不以文档链接检查替代运行验收。
