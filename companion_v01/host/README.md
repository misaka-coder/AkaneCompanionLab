# 宿主开发地图

Host 组织 FastAPI 应用和多个 Bot。单 Bot 装配与清理归 [bots](../bots/README.md)，物理数据根与进程锁归 [instances](../instances/README.md)，入站凭据与准入见 [security](security/README.md)。后端总入口见[后端地图](../README.md)，业务 HTTP 接口归 [routes](../routes/README.md)。

## 修改入口

| 要改什么 | 实现 | 交接 |
| --- | --- | --- |
| 应用、CORS、静态资源、路由与生命周期 | [application.py](application.py) | [app.py](../app.py) 导出同一 ASGI 应用；[bots/http.py](../bots/http.py) 提供每 Bot 路由 |
| 高频工作台轮询访问日志降噪 | [access_log.py](access_log.py) | `application.py` 启动时挂载到 `uvicorn.access`；仅静默 200/204/304 只读轮询 GET，可用 `AKANE_LOG_POLLING_ACCESS=1` 关闭 |
| Windows 接收中断后继续监听 | [windows_event_loop.py](windows_event_loop.py) | [Python 启动器](../../launch_akane_memory_v01.py) 选择 Uvicorn loop 工厂 |
| 单/多 Bot 选择与构造失败 | [bootstrap.py](bootstrap.py) | 工厂创建 Bot；默认 Bot 优先构造并提供共享卫星服务 |
| 登记状态、启停与超时 | [registry.py](registry.py) | 登记表持有状态，真实服务排空由 Bot lifecycle 执行 |
| bots.toml 与默认选择 | [profiles.py](profiles.py) | 复用 [bots/profiles.py](../bots/profiles.py) 字段校验 |
| 凭据、来源验证与请求额度 | [security](security/README.md) | Bot 工厂绑定，HTTP/渠道入口实际执行 |

## 装配与请求交接

`application` 在导入阶段建立 `BotRuntimeFactory` 并调用 `build_host_bot_registry`，把默认运行时对象绑定到 `app.state`。没有 bots.toml 时走单 Bot 兼容路径；存在档案时只构造启用记录，默认 Bot 优先。档案校验要求 Bot ID 和 memory_space_id 各自唯一、至少一个启用 Bot、默认 Bot 已启用；这只证明配置合法，不证明服务就绪。

兄弟 Bot 的构造失败以安全 reason 登记，不阻断其他构造。默认 Bot 不可用时，bootstrap 逆序尝试关闭已构造引擎并释放实例租约后报告失败；该清理捕获异常，不能把失败返回视为所有资源均已成功释放。

application 为各 Bot 挂载 `/api/bots/{bot_id}` 路由，默认 Bot 同时提供无前缀入口。QQ 两个入口复用同一 runtime、队列、`qq_followup_tasks` 监督器和插件回执 owner；模型设置使用该 Bot 的配置存储、视图与 reload。卫星服务共享，各 Bot 提供各自能力 scope。`/assets`、默认及带 Bot 前缀角色包资源由应用挂载；附件和生成文件由材料路由提供。

## 登记与停止期限

registry 持有 entries、物理根身份集合、默认 Bot、登记锁及未结束的停止任务，并拒绝重复 Bot 或物理数据根。Bot 持有自己的引擎、配置和 lifecycle。startup/shutdown 沿同一 registry 调用 `start_all`/`stop_all`；shutdown 随后清理 app.state 的插件 broker 引用。正常停服后物理根租约保持到进程退出，防止最终写者和句柄与替代进程重叠。

`stop_all` 并发给予各 Bot 相同停止期限，总等待不随 Bot 数量串行累加。`stop` 在锁内标记 stopping，锁外等待真实 `runtime.stop()`；超时发出取消并记录 `bot_stop_timeout`，将未结束任务留在集合内收取最终异常。调用者取消同样取消并跟踪子任务，随后传播取消。持有任务引用不代表后台已经清理完毕；stopped/degraded 来自实际结果。受信重启入口也通过该登记表检查可重试的排空，见 [backend_restart.py](../routes/backend_restart.py)。

## Windows 监听与子进程

Windows 启动器选择 `new_event_loop` 的 Proactor 工厂，保留 IOCP 异步子进程与管道能力；非 Windows 使用 Uvicorn `auto`，不改变全局 asyncio policy。接收循环只在监听仍打开时重试 WinError 64；失败和取消释放本次临时连接，其他错误传播到监听器错误出口。实现使用 CPython `IocpProactor` 内部接口，变更时须核对真实监听、取消与异步子进程回归。

## 验证入口

| 修改范围 | 检查 |
| --- | --- |
| 档案、启动模式与构造失败 | test_bot_profile、test_host_bot_bootstrap、test_multi_bot_product_contract |
| Windows 接收、取消与子进程 | test_windows_backend_accept；真实 IOCP 注入接收错误后核对后续 HTTP 响应 |
| 登记状态、兄弟隔离与启停 | test_bot_runtime、test_bot_runtime_boundaries、test_instance_writer_shutdown |
| 路由、默认别名与 QQ 接线 | test_multi_bot_desktop_routes、test_qq_multi_bot_dispatch、test_qq_plugin_runtime_wiring、test_instance_channel_security、test_backend_route_modules |

[后端 smoke](../../scripts/smoke_core_backend.py) 用临时数据与 loopback 模型验收启动、聊天/记忆连续性、本地命令与关闭。真实 QQ、桌宠设备和生产模型需运行环境验收；本地提交不会自动替换运行实例。
