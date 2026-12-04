# HTTP 路由开发地图

这里把 HTTP/WebSocket 请求接到既有服务：解析传输字段、沿端点执行鉴权与身份解析、调用业务并投影响应。状态和规则由对应领域持有；实际渠道交付见 [channels](../channels/README.md)，共享实例见 [engine_services](../engine_services/README.md)。

## 装配与作用域

[host/application](../host/application.py)装配 Host 级入口；[bots/http](../bots/http.py)为每个 Bot 注入同一 engine、配置、鉴权、队列、插件和语音服务，注册 `/api/bots/{bot_id}` 前缀与默认 Bot 无前缀别名。QQ 使用对应 Bot gateway，卫星使用 Host 共享服务。新增接口需接入真实 builder，保持 Bot、会话、角色和产物身份一致。

[capabilities](capabilities.py)用不可变 [CapabilityRouteContext](capabilities_runtime/context.py)绑定依赖，按现有顺序注册目录、审批、MCP、provider、工作流与音乐组。通用 JSON、身份和 callback 适配在 [common](capabilities_runtime/common.py)，HTTP 类型与字段限制在 [definitions](capabilities_runtime/definitions.py)；配置根由 [capabilities](../capabilities/README.md#storage)持有。

## 按改动定位

| 要改什么 | 实现与机制 |
|---|---|
| 公开状态、凭据和鉴权 | [core](core.py) 健康/诊断/清单/OPTIONS；[system](system.py) 只读指标；[bots](bots.py) Host 登记表；[desktop_auth](desktop_auth.py) 短期凭据；见[入口权限](docs/access_boundaries.md) |
| 桌面对话、控制和迟到结果 | [think](think.py)、[think_stream](think_stream.py)；见[准入与流式收尾](docs/turn_stream.md) |
| 工作台会话、正文、资源、项目、目标与问题 | [workbench](workbench.py)；[工作台机制](docs/workbench_resources.md)，领域契约见 [CONTRACT](../channels/desktop/workbench/CONTRACT.md) |
| 书桌协作房间与 P2P 总览 | [workbench_collaboration](workbench_collaboration.py)；[书桌协作 HTTP](#书桌协作-http) |
| 桌宠养成、材料及音乐时间线 | [desktop_pet](desktop_pet.py)；[资源和时间线](docs/workbench_resources.md#桌宠资源与时间线) |
| Petdesk、语音、QQ 和卫星 | [petdesk](petdesk.py)、[voice](voice.py)、[qq](qq.py)、[satellite](satellite.py)；[入口差异](docs/access_boundaries.md#渠道入口)，真实处理归渠道/voice |
| 设置、模型、重启准备 | [control_center](control_center.py)、[model_services](model_services.py)、[memory_settings](memory_settings.py)、[qq_groups](qq_groups.py)、[backend_restart](backend_restart.py)；[配置与任务](docs/configuration_tasks.md) |
| 执行节律设置与命中日志 | [execution_rhythm](execution_rhythm.py)（GET/POST `/control-center/execution-rhythm`）；领域实现归 [agent/execution_rhythm](../agent/execution_rhythm/service.py) |
| 插件及活动 | [plugins](plugins.py)、[activities](activities.py)；[管理服务](docs/configuration_tasks.md#插件活动与场景) |
| 场景、剧本、导入和商品 | [scene](scene.py)委托 [scene](../scene/README.md)；[场景边界](docs/configuration_tasks.md#插件活动与场景) |
| 能力目录、展示与审批 | [catalog](capabilities_runtime/catalog.py)、[approval](capabilities_runtime/approval.py)；[能力配置](docs/configuration_tasks.md#能力目录与审批) |
| MCP、provider、声音测试 | [mcp](capabilities_runtime/mcp.py)、[providers](capabilities_runtime/providers.py)、[tts_probe](capabilities_runtime/tts_probe.py)、[voice_payloads](capabilities_runtime/voice_payloads.py)；[发现与测试](docs/configuration_tasks.md#发现与声音测试) |
| 工作流提交与产物读取 | [workflows](capabilities_runtime/workflows.py)、[workflow_support](capabilities_runtime/workflow_support.py)；[持久工作流](docs/configuration_tasks.md#持久工作流) |
| 歌词、共听与控制偏好 | [music](capabilities_runtime/music.py)；[音乐请求](docs/configuration_tasks.md#音乐请求) |

## 书桌协作 HTTP

同 Bot 的 `DesktopConversationAuth` 在解析业务请求前执行准入；[后端短 token](../channels/desktop/auth.py) 仅允许下表精确 method/path。以 `/api/bots/{bot_id}/workbench/collaboration` 为基址，默认 Bot 另有无 Bot 前缀的别名。`user_id`、`character_pack_id` 是书桌物理会话选择器，GET 走 query、POST 走 JSON；`real_user_id` 可省略，显式值必须为 `master`。授权主体来自已验证的 Bot 桌面凭据/管理员准入，不取自请求参数；仅以固定主人和经过验证的选择器构造 `DesktopWorkbench.scope`，再由 Bot 的协作服务解析 principal。在首次尚未 bootstrap 的桌面会话也可使用；不接受客户端声明 `space_key`、参与主体、通道或 ConversationRef 来替换执行范围。

| 方法与相对路径 | 业务字段（身份字段之外） |
|---|---|
| `GET /participants`、`GET /rooms` | 可选 `include_archived=false`、`cursor`、`limit` |
| `POST /rooms` | `request_id`、`title`；可选 `announcement`、`participants`（`participant_ref[]`） |
| `GET /rooms/{room_id}` | 返回 `ok/room/members`；房卡附 `revision/last_seq/my_membership_id/permissions`（含 `wake`） |
| `POST /rooms/{room_id}/action` | `request_id`、`expected_revision`、`action`；`set_announcement` 必传 `announcement`（可清空），`archive` 和 `dissolve` 不接收 `announcement` |
| `POST /rooms/{room_id}/members` | `request_id`、`expected_revision`、`participants`（`participant_ref[]`） |
| `POST /rooms/{room_id}/members/{membership_id}/remove` | `request_id`、`expected_revision` |
| `GET /rooms/{room_id}/messages` | 可选 `after_seq`（从 `0` 开始）或 `cursor`，两者互斥；可选 `limit` |
| `POST /rooms/{room_id}/messages` | `request_id`、`body`；可选 `wake_policy`（主人默认 `all`，只同步传 `sync`）、`mentions`（非空则只点名这些 `membership_id`）、`reply_to_seq`、`artifact_handles`（精确句柄数组） |
| `POST /rooms/{room_id}/wake` | `request_id`、`membership_ids`；可选 `order`（`"parallel" \| "serial"`）、`body`；房主/管理员显式唤醒，返回含 `wakes` 的统一写回执 |
| `GET /rooms/{room_id}/wakes` | 可选 `after_seq`、`limit`；返回 `ok/room_id/wakes`（含 `wake_id/event_seq/membership_id/participant_ref/display_name/state/depends_on_wake_id/reason/updated_at`） |
| `GET /rooms/{room_id}/resources/{grant_ref}/content` | 仅身份 query；按调用者 `[joined_seq, left_seq)` 校验后经 `ArtifactBroker` 返回文件流，附 `Cache-Control: no-store`、`X-Content-Type-Options: nosniff`、`Content-Security-Policy: sandbox; default-src 'none'` |
| `GET /p2p/threads` | 可选 `cursor`、`limit`；返回 `ok/threads/next_cursor` |
| `GET /p2p/messages` | 可选 `thread_ref`、`limit`，及 `before_id` 或 `after_id`（互斥，`after_id=0` 合法）；返回 `ok/messages/has_more/next_before_id/next_after_id`，本页按 `id` 升序 |
| `GET /p2p/messages/{message_ref}` | 返回 `ok/message`，不存在或不可见为 404；P2P 不设写接口 |

列表 `limit` 默认 50、有效范围 1–100；游标原样续页。房间事件读取返回 `ok/room_id/events/next_after_seq/high_water_seq/has_more/next_cursor`，已有游标时续读同一快照，不混用 `after_seq`。成功为 HTTP 200，写返回 `ok/status='committed'/room_id/event_id/seq/revision/duplicate/wakes`（发帖含 `artifacts`）；有目标的全组发帖、显式 `@` 与 `/wake` 在同写事务内写入 `room_wakes` Outbox 并由 [RoomWakeDispatcher](../collaboration/wakes.py) 异步推进。

注册端点的成功、资源下载、鉴权、业务和请求校验响应都带 `Cache-Control: no-store`，错误为 `{"detail":"<reason>"}`：422 请求无效，403 越权或区间外附件（`room_artifact_forbidden`），409 业务冲突（如 CAS 或幂等键异参），404 对象不存在或不在授权范围，503 服务没有接入。仅静默房间列表、房间消息、房间唤醒状态及 P2P 线程的 GET 200 [访问日志](../host/access_log.py)，保留其他请求、资源下载、写入和错误日志。

## 修改与验证

接口存在、配置保存、运行就绪、任务完成和用户收到是不同事实。保持真实 unavailable/failed/queued/running 与原因；返回句柄或 HTTP 202 不代表执行完成。鉴权按具体端点核对，不能从“只读”“本机调用”或 router 名称推导权限。同步 I/O、慢 callback 和生成器推进使用各入口已有 worker 边界。

| 范围 | 相关验证入口 |
|---|---|
| HTTP/能力/工作流 | tests.test_backend_route_modules、tests.test_capability_route_modules、tests.test_host_workflow_jobs |
| Host/Bot、凭据/Origin | tests.test_multi_bot_desktop_routes、tests.test_instance_channel_security、tests.test_desktop_conversation_auth、tests.test_petdesk_bridge、tests.test_scene_route_auth |
| 准入/心跳/断开 | tests.test_desktop_turn_admission、tests.test_desktop_chat_waits、tests.test_desktop_pet_backend_contract |
| 后台通知、去重、取消 | tests.test_desktop_background_progress、tests.test_completion_model_cancellation、tests.test_host_completion_batch、tests.test_desktop_completion_file_scope、tests.test_desktop_agent_message_dedup |
| 工作台资源、恢复、回答与自定义提示 | tests.test_workbench_sessions、tests.test_workbench_resources、tests.test_workbench_bootstrap、tests.test_question_handoff、tests.test_workbench_custom_prompts |
| 书桌协作 HTTP、鉴权与轮询日志 | tests.test_workbench_collaboration_routes、tests.test_desktop_conversation_auth、tests.test_multi_bot_desktop_routes、tests.test_access_log_filter |
| 配置与重启 | tests.test_model_service_config、tests.test_model_service_presets、tests.test_settings_overrides、tests.test_settings_catalog、tests.test_memory_settings、tests.test_qq_group_settings、tests.test_execution_rhythm、tests.test_launcher_restart_preparation |
| 语音/插件/活动/场景 | tests.test_file_asr_consumers、tests.test_tts_provider_selection、tests.test_voice_realtime_route、tests.test_plugin_tts_service、tests.test_role_activity_routes、tests.test_scene_shop_write |

以临时目录/ASGI fixture 核对缺输入、权限、失败/慢请求、重复、切换对象及旧请求隔离。真实接线可用[隔离 smoke](../../scripts/smoke_core_backend.py)，携带 user_id、real_user_id、character_pack_id 和 desktop_pet 模式并保持同一角色域；真实 QQ、原生桌宠、外部服务和设备需对应环境验收。
