# 配置应用、任务与管理响应

[模块地图](../README.md)列实现入口，[权限专题](access_boundaries.md)列实际授权差异。HTTP 成功码与业务状态需一起读取，配置保存、运行重载、任务登记与完成分别报告。

## 设置与模型

[control_center](../control_center.py)从 runtime providers 读取健康/诊断/资源/策略/指标事实；实际动作通过专门桥接或端点执行。`POST /control-center/settings-catalog/{key}` 先管理鉴权，再调 configuration.set_override；配置依赖不可用返回 503，类型/键错误 400，实际写失败 500。restart-editable 返回 saved/current/desired/pendingRestart，即时项返回 applied，不把落盘写成已经切换运行状态。

[model_services](../model_services.py)委托 ModelServiceConfiguration 与 presets：应用先 prepare 再 apply，返回 runtime 重载结果；失败给 invalid_config 与脱敏原因。候选 models/test 在 worker 试候选而不写当前配置；预设 save/delete 仅更新预设目录，当前运行配置不随之切换。读取为脱敏公共快照；日志/错误清理当前和候选密钥，不输出原凭据。

[memory_settings](../memory_settings.py)读取重启设置的 current/desired/pendingRestart、角色/工作会话 MemCore 上下文档位（`contextProfiles`，`memory_profiles.json`）和已知群接收偏好，不扫描或展示对话正文。群名可暂用有期限缓存，已知群由可信会话索引、现有接收设置与可得群名组成；读取失败保留 503，未配置 QQ 503，未知群 404，偏好保存失败 500。全局重启项通过控制中心设置目录保存，角色/工作会话 MemCore 档位通过 `POST /control-center/memory-settings/context-profiles` 原子校验落盘并在重启后端后生效，群 enabled 保存成功后返回真实 generation。

## 重启准备

[backend_restart](../backend_restart.py)由 Host 注册并先管理鉴权。初次检查所有原队列空闲与 coordinator pause；忙碌返回 busy，并恢复本次已暂停的检查对象。进入排空后调用 registry.stop_all，只有真实 stopped 才返回 ready，实际替换进程归启动器。

45 秒是单次 HTTP 观察预算，不是强制结束期限。存在明确可重试 writer 时继续观察，耗尽返回 preparing/writer_shutdown_in_progress；内部 draining 允许下一请求恢复观察，取消请求也不永久卡在旧 preparing。ready 可复用；failed 后下一请求重新排空，但不自动恢复已经关闭的准入或强制杀进程。detail 只投影 Bot、engine 状态、失败名与 retryable，不含路径/正文/密钥；原引擎关闭见[shutdown](../../docs/runtime_lifecycle.md#shutdown)。启动器仅显式 ForceRestart 可越过未排空状态。

## 能力目录与审批

[capabilities](../capabilities.py)组合 [catalog](../capabilities_runtime/catalog.py)、[approval](../capabilities_runtime/approval.py)和其它注册函数，不转发内部 helper。common 的 `_resolve_identity/_read_json_object/_maybe_thread`负责原请求适配；CapabilityRouteContext 固定同一 Bot 依赖，definitions 保留工作流 ID 格式与 TTS 字段限制。

catalog 投影真实 provider/workflow/MCP/Skill 状态与配置诊断；local-environment-check 发起显式环境检查，失败保留原因且不自动启用。目录构建本身仍可能触发其 owner 定义的有限健康探测，例如 local_media_executor 的本地回环检查与短缓存，见[能力地图](../../capabilities/README.md)。工具展示 GET/POST 将 client_mode 交同一 exposure 服务，缺省 desktop_pet，非法值不静默回退；展示不授予能力。

approval-policy 按 profile 保存 ops/extensions 模式；确认请求的创建、查询、决议走原 approval_store，一次授权消费在 [authorization](../../capabilities/README.md#authorization)。重复决议 409，非法请求 400，未知请求 404；不能把目录可读或确认记录存在当作操作已经执行。

## 发现与声音测试

[mcp](../capabilities_runtime/mcp.py)读取有效配置/加载诊断后调用原管理或发现 callback；坏配置拒绝派发并保留准确原因，同步发现在线程执行，不再建第二连接管理器。[providers](../capabilities_runtime/providers.py)保存 provider/voice profile，健康检查、参考目录和试听各调用原服务。

[tts_probe](../capabilities_runtime/tts_probe.py)按 `lookup_voice_profile_id` 查已保存 voiceProfileId；合法 ID 如 secret_garden 不能按凭据清洗成缺失。[voice_payloads](../capabilities_runtime/voice_payloads.py)的 `_safe_provider_token`仅规范化 textLang/promptLang/mediaType/textSplitMethod 等短参数；数值/布尔转换复用 capabilities.configuration.common。实际单次 TTS 调原同步/异步 runner，端点、文本、参考字段和音频响应按 definitions 边界规范化，生成与播放事实分开。

## 持久工作流

[workflows](../capabilities_runtime/workflows.py)先配置 preflight，再由 workflow_support 合并真实 runner/jobs/broker 绑定状态；仅 ready 才调用原 workflow_job_runtime.start。登记后由 [Jobs](../../jobs/README.md)持有输入/输出资产与恢复，经 execution broker 和 ComfyUI adapter 执行。目录有条目或配置已保存不证明 canRun；HTTP 返回 jobId 不证明完成。

查询和输出都用合法 job ID、输出 handle 与 HostJobOwner(profile, session)查原任务。未知任务/产物 404，任务未 succeeded 的输出 409 not-ready；成功返回已解析资产字节、no-store/nosniff，不允许任意路径读取。输入图像契约直接用依赖包，路由不复制执行协议。

## 音乐请求

[music](../capabilities_runtime/music.py)调用原 preferences、共听 summary 和 OnlineLyricsService。`POST /capabilities/music/lyrics` 将本次解析的 profile/session 作为 program 消费上下文传给 resolve_lyrics_async；capabilities 构造时把 LyricsPluginCaller 绑定到原 engine 插件 source。缓存/LRC 和旧响应契约归 [music](../../music/docs/lyrics_and_timeline.md#在线歌词与缓存)，具体在线查询库留在独立插件，播放控制偏好不另建数据库。

## 插件活动与场景

[plugins](../plugins.py)将状态/市场、stage/install/rollback、连接、任务和能力调用交各自原服务，管理授权不是安装成功或执行完成回执。[activities](../activities.py)经 normalize_management_call 转 RoleActivityService：run 交原会话队列，status/configure 管理元数据，stop 清理历史后台；复用 initiative 规范化而不复制周期或另跑 Agent。

[scene](../scene.py)把 turn/cancel/receipt、快照、剧本和导入交 scene/composition。添加商品经原管理授权，在 worker 调 CarePort.add_shop_item；仅成功才重读快照，修订冲突 409、其它写失败明确结束。公开原因限制在 SHOP_ERROR_REASONS 等安全列表，任意 ValueError/OSError 正文不泄漏。场景模型取消/失败及剧本写入/flush_events 保持原领域结果，不把失败当成功快照。

验证：tests.test_settings_overrides、tests.test_model_service_config、tests.test_model_service_presets、tests.test_memory_settings、tests.test_memcore_context_profiles、tests.test_launcher_restart_preparation、tests.test_capability_route_modules、tests.test_mcp_search_and_tool_exposure、tests.test_host_workflow_jobs、tests.test_lyrics_plugin_service、tests.test_bundled_lyrics_installation、tests.test_scene_shop_write、tests.test_role_activity_routes。
