# Bot 装配开发地图

本模块创建并连接一个 Bot 的服务，管理运行状态与启停。多 Bot 登记与 URL 挂载归 [host](../host/README.md)，物理数据根身份和进程锁归 [instances](../instances/README.md)。

## 按问题找入口

| 要改什么 | 入口 | 状态归属与交接 |
|---|---|---|
| 身份、记忆域、角色、渠道与插件选择 | [profiles.py](profiles.py) | 不可变 BotConfig、解析校验与安全公开快照；Host 负责组合与默认选择 |
| 设置生效顺序、构造失败、共享对象 | [assembly.py](assembly.py) | BotRuntimeFactory；配置规则归 [configuration](../configuration/README.md) |
| 重复启停、降级、停止期间写库与取消 | [lifecycle.py](lifecycle.py) | 同一 lifecycle 锁与启停回执，见下节 |
| 任务控制、思考模式、模型重载、app.state | [runtime.py](runtime.py) | BotRuntime 持有服务引用/指标/运行状态；实际模型重载交 engine |
| 插件资源、能力、连接与执行策略 | [bindings/plugins.py](bindings/plugins.py) | 接线；代次/安装/进程归 [plugins](../plugins/README.md) |
| QQ、引用、请求、队列与记忆策略 | [bindings/conversation.py](bindings/conversation.py) | 共享会话对象；规则归 [conversation](../conversation/README.md) 与 [private](../conversation/private/README.md) |
| 任务库、工具、命令、子代理与工作流 | [bindings/jobs.py](bindings/jobs.py) | 任务事实归 [jobs](../jobs/README.md)，活跃回合归 [Agent](../agent/README.md) |
| HTTP 依赖与渠道端口 | [http.py](http.py) | 捕获当前 Bot 的依赖；业务归 [routes](../routes/README.md)，挂载归 host |

## 构造与共享服务

1. `BotRuntimeFactory.create` 接收明确 BotConfig，或从实例上下文只读适配；显式 BotConfig 与 selected_instance_id 互斥，命名实例要求显式根目录。
2. [实例绑定](../instances/binding.py) 在服务/数据库打开前建立数据根身份与进程锁。`_load_runtime_settings` 读取保存覆盖及模型配置；显式 Bot 使用自己的 config/view，隐式单 Bot 使用默认配置读者。
3. 工厂通过 `charpack_core.character_resources` / `resource_manifest` 建立资源与清单，核验 [部署凭据与 QQ 档案](../host/security/README.md)，创建或复用卫星、会话引用签发器和请求登记表，再创建插件服务和唯一引擎、连接插件宿主端口。
4. conversation/jobs 接线复用该引擎、后台执行器与任务库。只有 `engine.store` 存在时才创建 [InitiativeScheduler](../initiative/README.md)，规则服务接同一 GoalService、活动目录和 `activities.rule_adapter`；构造后将共同任务控制入口交给活动服务。
5. 生成 BotRuntime 后绑定 [语音服务](../voice/README.md)。构造异常先尝试关闭已创建的 engine，再释放已取得的实例租约；清理异常仅记日志，保留原构造错误。此处是清理尝试，不保证引擎已完整排空。

多个 Bot 各持自己的配置、引擎与服务；共享卫星由显式注入决定，其连接 authority 属于 [satellite/service](../channels/desktop/satellite/service.py)。共享 OneBot 数据根启用时，QQ local_data_root 绑定当前实例数据根。每 Bot 的 PublicThinkGuard 是入口额度状态，不替代 QQ 事件准入、会话排队或工具授权。

`ConversationServices`、`HostJobServices` 和 `PluginServices` 返回本次创建的引用，业务对象仍由领域服务持有。模型 apply 的保存与视图归 configuration，`BotRuntime.reload_model_services` 负责连接实际重载，保存成功与重载成功分别报告。模型配置的 default 思考模式从部署设置重新解析；聊天 provider 的 protocol/base URL/key 变化后清理 QQ 模型覆盖，持久化失败另报 persist_failed。

## 会话与任务接线

- `bindings/conversation` 共用 ConversationReferenceAuthority、HostTurnRequests、TurnCoordinator、SessionInboxStore 与 DurableSessionWorkQueue。QQ 与桌宠沿这些对象交接；主人 policy、跨会话读取策略与可用时的群镜像见 [私人记忆](../conversation/private/README.md)。
- [协作](../collaboration/README.md)复用同一 Bot 的物理会话引用校验和宿主库；`engine.collaboration` 与 `BotRuntime.collaboration` 指向同一对象，`assembly.py` 通过 `collaboration.bind_runtime` 注入桌面主队列、协调器、工作台与子代理运行时。HTTP 和 P2P 投影只使用当前 Bot 实例，启动不回填；普通无 `@` 消息与入群/退群不唤醒成员，仅显式 `room_wakes` 经 `lifecycle.py` 在 `start` 绑定事件循环并幂等 `recover()`、在 `stop` 前 `wakes.stop()` 停止派发。
- 商店 read/edit handler 绑定同一 `master_qq` 与 `conversation_refs.resolve`，不从记忆读取策略推导商店权限；缺少 handler 的隔离 Bot 可省略，未绑定时保守拒绝，重复绑定替换旧 authority。具体鉴权归 [商店 handler](../tools/handlers/character_shop.py)。
- 群媒体保留期通过当前 Bot 配置读者绑定到附件接入服务，通用设置更新在下一次群媒体接收时生效；缓存准入/后台任务归 QQ，文件清理与状态事件归材料服务。
- 实际 coordinator/queue 创建后构造一份 [GoalContinuationService](../goals/continuation.py)，交给 engine、请求登记表与目标 handler；jobs 再将同一实例传给工作 Agent。重启的执行 grants 为空，active 目标本身不授予续跑资格。
- `bindings/jobs` 把同一 `engine.job_store` 接到插件 Task、工具、命令、子代理与工作流；完成通知沿共享发布入口。目标、问题、initiative 与记忆读取 handler 的 reference_store、MemCore 新记录展示及目标快照共用此库；HTTP/工作台对象 ID 与完整身份信封保持各自契约。
- 命令运行器接同一 GoalService，以任务真实 scope 捕获目标关联；项目工具接源码版本、分页与搜索服务。工作流注入 [ComfyUiWorkflowRunner](../capabilities/README.md#workflows)，资产、恢复与实际交付仍归 jobs。

## 插件与 HTTP 接线

插件接线创建选择存储、制品存储、候选构建器、代次运行时、管理服务和工具桥，随后连接引擎资源、能力、审批、模型连接及执行策略。`default_plugin_selections` 仅对安装了准确 entry point 的正式 `akane-lyrics-syncedlyrics` 分发补默认启用；实例明确选择及持久覆盖优先，安装归依赖/启动准备，缺失时歌词明确不可用。

`build_bot_runtime_routers` 为每组路由捕获当前 Bot 的 engine、配置、授权与服务，绑定桌宠渠道并装配场景。工作台发送器注册为 `desktop_workbench` 与 `desktop_pet` 工作 Agent 输出端口。同 Bot 的管理 auth 与活动服务交给管理路由，`/pet/turn` 使用 `desktop.auth`；路径前缀与 Host 默认 Bot 选择归 host/application。

## 启停与失败重试

`start` 在 lifecycle 锁内检查状态：stopping/stopped 后拒绝重启，已启动时回报保存的真实状态。启动顺序为插件及制品协调、建立 command/event/hook broker、恢复会话队列和遗留任务 claim、绑定完成回调并恢复工作流/命令/子代理/工具任务、绑定 Hook、启动私人镜像与主动调度器。子代理 Jobs 先绑定同一 host loop 再 recover，以支持 available_at 重挂；未知路线不会因此自动重试。完成发布将 coroutine 送入该 loop，等待失败会取消相应 future。任务恢复不等于重新授予目标执行权限。

`stop` 先不可逆设置 stopping，再进入同一锁：

1. 请求关闭 Agent 准入，排空会话队列，再关主动调度器、私人镜像与 Agent 请求。队列、镜像、Agent 未排空时返回 deferred，不提前关闭仍被使用的 engine。调度器明确返回非 stopped 也延后关闭；其 close 抛异常时则记录失败并继续后续清理。
2. 解绑任务完成回调、发出 engine shutdown 信号，关闭 QQ followup supervisor 与插件，清空 broker/解绑 QQ hook，再关闭语音和 engine。阻塞 close 在线程执行；失败以 degraded 原因保留，不映射为成功。
3. 只有 engine 已 stopped 时才尝试 `HostExecutionJobRuntime.close(timeout=2.0)`；它必须观察命令真实终态才释放 tracking/guard。False 记录 `execution_jobs_shutdown_pending`，引擎 stopped 不证明命令退出。
4. 保存 stop_status 后，重复 stop 只在 engine 标 retryable 或命令观察仍 pending 时重试对应部分，不重复已完成的插件/语音关闭，也不抹掉其他失败。无可重试项则返回现有回执。

正常停止继续持有实例根锁直到进程退出。引擎自身的排空/可重试判断归 [engine.py](../engine.py)，后台 lane 与 QQ 跟踪任务分别归 [BackgroundTaskRunner](../background_tasks.py) 和 [AsyncTaskSupervisor](../async_task_supervisor.py)。

## 验证入口

| 修改范围 | 检查 |
|---|---|
| 工厂、保存设置、失败清理、共享对象与生命周期 | test_bot_runtime、test_bot_runtime_boundaries、test_bot_settings_assembly、test_instance_writer_shutdown |
| 多 Bot/HTTP/QQ 隔离与接线 | test_multi_bot_desktop_routes、test_multi_bot_product_contract、test_qq_multi_bot_dispatch、test_qq_plugin_runtime_wiring、test_backend_route_modules |
| 插件、执行、任务与完成通知 | test_plugin_generation_candidate、test_plugin_turn_requests、test_execution_policies、test_execution_resource_policy、test_host_completion_batch |
| 主人记忆、语音与模型服务 | test_owner_private_group_memory、test_voice_production_boundaries、test_model_service_config |
| 默认歌词插件 | test_lyrics_plugin_service、test_bundled_lyrics_installation |

[后端 smoke](../../scripts/smoke_core_backend.py) 使用临时数据与 loopback 模型。真实 QQ、原生桌宠、外部服务和设备需要对应环境验收；修改接线时同步本地图及实际业务模块地图。
