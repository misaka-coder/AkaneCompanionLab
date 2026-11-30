# 插件宿主端口与共享服务

[模块地图](../README.md)负责绑定服务，worker 通过[反向回调](process_and_callbacks.md#callbacks)消费这些端口。这里适配已有身份、存储和执行链，不把插件参数当作授权来源；文件产出另见[结果与制品](results.md)。

<a id="resources"></a>
## 输入资源、全文与存储

[resources.py](../host_services/resources.py)的 ResourceInvocation 保存宿主身份、权限、已验证参数、预算/策略 ContextVar、连接快照、私有值集合、已授权连接签发的资源及 pending 任务。revoke 立即阻止新操作；aclose 先取消并排空任务，再清依赖回执/连接/签发资源和临时目录。取消信号不是结果：受监督操作实际返回的成功或未确认错误需保留。

ScopedPluginResourcePort 只接受 target 与 original/document 表示，不接受插件自选会话。GeneratedFileResourceProvider 优先使用当前 scope 已签发资源，其余交 GeneratedFileService 唯一输入解析器，按宿主 profile/session 查找；复制到 invocation 私有工作目录，不把原文件交给插件改写。读取不会请求发送或刷新为新的交付事实。work_directory 在 global_scope 或缺 profile/session 时不分配目录；普通插件读资源还需已接纳的 resource.read 权限。

全文 document 表示通过 [materials/reading/document_process.py](../../materials/reading/document_process.py)独立子进程解析，使用现有结构化文档与预算，当前源文件上限50,000,000字节、解析期限60秒。成功 JSON 输出归本 invocation；失败/取消先排空解析进程再删输出，避免迟到写者。公开错误只使用允许原因，不回传私有路径或任意异常。复制原语的尺寸变化与取消收尾见[私有文件](process_and_callbacks.md#skills)。

[storage.py](../host_services/storage.py)的 InstancePluginStorageService 由 worker 构建，使用宿主给定实例根；未给持久实例配置时使用 generation 工作区下的存储。合法实例/插件ID在文件操作前校验，resolve 后检查仍属于 plugins 子树，首次请求才 mkdir，失败向上返回真实激活错误。这是可信插件的命名空间归属，不是文件系统沙箱。

<a id="connections"></a>
## 连接快照与私有授权

[connections.py](../host_services/connections.py)从 manifest 权限提取允许连接；直接 scoped 端口与父侧 callback router 均先校验活跃插件、非 global_scope、完整 profile/session 及连接名。安装审批只授指定权限，不能替代身份。首次解析在 invocation 锁内冻结快照，每次返回独立副本，后续配置变化由新 scope 观察；关闭/撤销后不得继续获得配置。

ModelServicePluginConnectionProvider 优先解析已声明连接配置，旧 rvc/tts/image_generation 通过各自现有配置适配，不新建凭据库。图片端口使用当前 Bot 图片配置及既有密钥回退规则，不导出无关模型设置；RVC 配置投影不自行探测程序或文件。连接结果只走私有 IPC，失败不得携带配置，编码限16KiB；密钥及 private_option_fields 的实际值登记入 scope 私有集合，后续公开结果对照检查，不以字段名猜机密。

图片连接显式设置 allow_loopback_http，实际 [ImageClient](../../../plugins/akane_image_generation/src/akane_image_generation/client.py)只额外允许 literal 127.0.0.1/::1 的 HTTP；公网仍要求 HTTPS，localhost/DNS别名不享此 HTTP 例外，URL凭据/查询及重定向仍拒绝。配置解析和本地 codec 检查不意味着已请求远端图片服务。

<a id="execution"></a>
## 能力与程序调用

[capabilities.py](../host_services/capabilities.py)的 ScopedPluginCapabilityPort 检查活跃插件与 capability.invoke，按原 provider 调能力；API-v1 invoke 文件适配禁止依赖调用自动发送，call_result 则保留完整 typed 结果。依赖链检查环路，继承共享预算/策略，执行取消设置线程事件并排空真实工作；远端未知失败不被改写成已取消。global_scope 仅能消费原准入允许的低风险、无确认、无副作用且无生成文件输出的可组合能力，不能借空身份取得会话资源。

EnginePluginCapabilityProvider 使用当前 handler 与服务选择，service_scope 只保护实际组合服务操作，不持有整轮 Agent 的旧版本。宿主 call_service 建立新服务链并清除调用者插件 ContextVar，不合成插件权限；HostServiceResult 的 origin 来自实际 handler.plugin_id/代次/能力/调用ID，delivery_allowed 来自真实 adapter，而非插件JSON自报。

[program.py](../host_services/program.py)的 ProgramCapabilityCaller 接收引擎原 resolver 和唯一 Broker，音乐准备走普通 handler selection，角色活动显式 selection 保留真实 actor、授权、角色及 execution_allowlist。available 只是发现，不授执行权限；预取消不调 handler，unknown/审批失败保留原结果。execute_program_handler 将已选 handler 交原 execute_server_local，共享 ledger、执行策略、资源预算和结构化失败，不接管业务发送、重试或调度。正常引擎装配复用 engine.executor_broker；capabilities 的 `_execute_scoped` 在该字段缺失时确有初始化并绑定 ExecutorBroker(None) 的分支，ProgramCapabilityCaller 自身只使用注入对象，不创建后备执行器。

<a id="reply-tts"></a>
## 固定 QQ 回复配音

只有宿主 call_reply_tts 构造内部 `_ReplyTTSInvocation`，固定选择 tts/synthesize/1 并经原 Broker 调 handler.execute_reply_tts；已选 QQ 回复不重复索取通用工具批准。result_consumer、intent、request_context 或插件JSON不能构造此免重复审批分支。通用 call_service/模型/插件调用仍走普通审批。服务选择与租约、参数schema、群/会话/actor身份、资源预算、取消及撤销/delivery_allowed仍有效；配音字节准备不证明渠道已发送，见[声音入口](../../voice/docs/synthesis_playback.md#service)。

<a id="tasks"></a>
## 持久 Task 与控制事实

[task_port.py](../host_services/task_port.py)核 scope/请求形状并投影公共载荷，[tasks.py](../host_services/tasks.py)的 HostTaskProvider 使用现有 HostJobStore，无第二任务存储。每次检查 profile/session、角色、plugin_id 与有效 generation，create 的幂等键/参数指纹由原 Store处理。任务默认 completion_mode=silent、memory_mode=current_turn；创建、checkpoint或completed状态不证明模型消费或渠道交付。

checkpoint版本及恢复归 [Jobs](../../jobs/README.md)；跨代次必须显式 open(recover=True) 经 adopt_recovery，拿到checkpoint不等于开始执行，旧代次迟到更新被隔离。scope过期的拒绝回执使用 scope_expired=true、complete=false，不能当作底层任务终态。取消运行任务先是 cancelling/cancel_requested，只有原执行方确认边界才 cancelled；已实际完成可结算完成，不凭取消请求伪造终态。cooperative pause_boundary 需要已保存checkpoint，普通暂停不冒充已停在安全点；恢复、所有权及撤销最终以共享 Store 为准。

<a id="turns"></a>
## 事件、观察与请求回合

[event_port.py](../host_services/event_port.py)按操作分别校验 emit、订阅、context.observe、agent.turn.request 等权限，并投影载荷给既有事件 provider。[turns.py](../host_services/turns.py)校验 reason、stale策略、coalesce与观察版本，再解析宿主签发 conversation_ref，并要求与当前 profile/session/角色一致。当前入口首先拒绝 global_scope 或缺 profile/session；引用本身不提升无身份服务的授权。

请求数据是JSON材料，不是指令；超预览预算先保存同次材料，无法提供完整续读则拒绝请求，随后复验 invocation 活跃。真实 HostTurnIntent 带 generation、epoch、origin request/delivery、观察版本与grant交共享 HostTurnRequests.admit；受理不等于模型已消费，也不等于回复已发送。QQ/桌宠沿原队列执行，此适配器不启动另一个模型循环。

<a id="notifications"></a>
## 固定文本通知

[notifications.py](../host_services/notifications.py)的 scoped 端口先检查宿主可用性与幂等键，再按 plugin_id+idempotency_key 预约 ledger。相同在途请求共享结果；只有 result.ok 才写已交付集合，失败释放预约，重启或历史淘汰后不提供持久 exactly-once 保证。取消仍结算等待者，未绑定端口明确 not_configured。实际发送交 [QQ 通知端口](../../channels/qq/delivery/plugin_notifications.py)，不经模型、不是模型角色回复；Task完成、通知成功和模型消费是不同事实。

## 验证入口

- [权限](../../../tests/test_plugin_permission_projection.py)、[资源](../../../tests/test_plugin_resources.py)、[连接](../../../tests/test_plugin_connections.py)：无身份零provider调用、会话隔离、真实解析子进程清理及 loopback 地址矩阵。
- [程序调用](../../../tests/test_program_capabilities.py)、[固定配音](../../../tests/test_qq_reply_tts_admission.py)、[服务](../../../tests/test_plugin_services.py)：原审批/Broker、业务身份、固定入口与普通调用区别。
- [Task恢复](../../../tests/test_plugin_task_recovery.py)、[回合](../../../tests/test_plugin_turn_requests.py)、[通知](../../../tests/test_plugin_notifications.py)：版本/代次/取消、准入与真实通知回执。外部服务、QQ发送或设备效果另需实机验收。
