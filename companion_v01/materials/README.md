# 共享材料与文件开发地图

这里负责会话附件、现有文件工作台、工具/插件产物及其模型视图。按任务进入专题；文档创作、转换、转录和语音合成归对应服务或插件，材料服务负责已存在文件的接入、引用、读取与交付准备。

## 按任务定位

| 要改什么 | 机制说明 | 实际入口 |
|---|---|---|
| 本地/远程文件接入、下载与重试 | [接入](docs/ingest.md) | ingest/service、sources、requests、downloads、processing、retry |
| 附件状态、选择、观察完成与清理 | [台账](docs/inbox.md) | inbox/service、lifecycle、selection、image_observations、cleanup |
| 附件/产物/工作台正文、分页与解析 | [读取](docs/reading.md) | reading 下各来源入口；缓存和来源验证随各协议维护 |
| 工作台 URI、目录分页与关注 | [工作台](docs/workspace.md) | workspace/paths、listing_paging、targets、focus |
| 产物分配、来源链、管理和交付观察 | [产物与交付](docs/generated_and_delivery.md) | generated、delivery_preparation、management；实际发送归渠道 |
| 材料凭据、图片原始字节和传输 | [引用](docs/references.md) | references/files、images、attachment_images、image_normalize、transfer |
| 模型材料索引、关注内容与预算 | [上下文](docs/context.md) | context；装入请求见 prompts/context/materials |
| 公网 URL、DNS、IP/Host/SNI 与 peer | [网络地图](../network/README.md) | network 负责公共策略与连接；ingest/downloads 负责重定向、预算与文件清理 |
| 共享服务创建和复用 | [宿主接线](../engine_services/materials.py) | engine 启动与 `_get_*` 懒创建沿同一入口 |

## 状态归属与交接

```text
通道/工具来源 → ingest → inbox 台账
插件/处理服务产物 → generated 登记
inbox / generated / workspace → references → reading
材料记录 → context → prompts
可交付引用 → delivery_preparation → 通道上传/发送 → 实际回执
```

- [Store](../store/README.md) 持有附件、产物和工作台关注记录；各材料服务持有现有存储根/历史根。附件 `_section_cache` 与工作台 `_read_cache` 分别属于自己的服务，不能把不同读取协议合成一套分页状态。
- [宿主工厂](../engine_services/materials.py) 复用已有服务；workspace/inbox 先于视觉接线，ingest 在视觉服务就绪后装配。接入后台工作使用已有 BackgroundTaskRunner 的 attachment lane，ArtifactBroker 负责传输文件事实和 SHA 缓存，不另建存储或任务池。
- 主人私人文件的账户映射归 [私人会话](../conversation/private/README.md)。材料准入捕获规范化账户后沿既有台账处理；群记忆镜像仅复制对话文本，不复制私人文件或授予文件访问权。当前消息附件绑定与历史材料索引分别保留来源语义。
- [QQ 接入](../channels/qq/inbound/attachment_ingest.py) 在共享服务上接入 [来源获取](../channels/qq/inbound/attachment_sources.py)，复用已绑定 OneBot transport、可信缓存和来源鉴权；共享 sources 通过 source_fetcher 消费结果。[桌宠接入](../channels/desktop/inbound/attachments.py) 处理明确本地路径/当轮附件 ID。
- 生成物分配独占输出目录；句柄分配在 Store 写锁与 SQLite `BEGIN IMMEDIATE` 下进行。重试仅复用该记录经托管根校验的原副本。清理后的 `cleared` 为 Store 写入条件保障的终态，后台观察不能复活记录；真实删除失败仍可重试。
- `send_file()` 只生成待交付清单，不重置既有观察。QQ 的最近交付观察 token、原渠道/Jobs 的重试回执、桌面 `stored_for_display` 各有范围；准备、模型执行完成和用户实际收到不能互相替代，详见产物与交付专题。
- [视觉](../vision/README.md) 分析图片，inbox/image_observations 接收结果；GIF/模型图片协议归 model_runtime。[桌宠面板](../channels/desktop/views/materials.py) 是渠道 JSON 视图，[材料动作](../channels/desktop/material_actions.py) 调共享管理。context 的材料卡是模型摘要，并非桌面 UI 卡。
- 图片送入模型前统一经 [image_normalize](references/image_normalize.py)：`optimize_image`/`optimize_set` 决定字节与失真账本，`image_load_notice` 生成“送入了什么、丢了什么”的一句提示。QQ 当轮、延迟识图补轮与 load_images 都从这里取限额和文案，各路径不另写阈值；GIF 动画首帧与模型侧协议仍归 model_runtime。
- [开发项目](../project_workspaces/README.md) 管归属、选择与源码读写；文件经 file_registration 或 [执行资源](../execution/README.md) 登记后才成为材料凭据。宿主绝对路径用于复制和交付，模型使用安全摘要字段。
- [插件资源](../plugins/host_services/resources.py)/[产物](../plugins/host_services/artifacts.py) 负责插件作用域与托管复制；[记忆写入](../memcore_integration/writes/materials.py) 记录材料证据，不接管文件生命周期。[音乐](../music/README.md) 消费已登记来源/产物，本地 ASR 模型缓存归 [voice/asr](../voice/docs/asr.md)。

## 验证入口

| 改动范围 | 相关测试模块（`tests.` 前缀） |
|---|---|
| 接入、来源与清理 | test_attachment_inbox、test_attachment_inbox_runtime、test_attachment_ingest、test_attachment_ingest_runtime、test_attachment_retry_ownership、test_vision_inbox_completion、test_public_network_compat |
| QQ/桌宠权限与当轮材料 | test_qq_media_cache_cleanup、test_qq_rich_materials、test_instance_channel_security、test_desktop_current_attachments、test_desktop_workspace_panel |
| 产物、交付及插件 | test_generated_files、test_generated_allocation_boundaries、test_generated_file_delivery_boundaries、test_material_delivery_projection、test_file_delivery_paths、test_plugin_resources、test_plugin_artifact_lineage、test_plugin_managed_artifacts、test_plugin_artifact_delivery |
| 阅读与工作台 | test_attachment_section_paging、test_workspace_files、test_workspace_paged_reading、test_workspace_read_snapshots、test_workspace_focus_context |
| 模型视图与装配 | test_attachment_fallback_budget、test_resource_visibility_contract、test_tool_turn_prompt_snapshot、test_backend_route_modules |
| 图片体积归一化与缺失反馈 | test_image_normalize、test_model_image_inputs、test_tool_image_retention、test_qq_vision_followup_notice |

覆盖空列表、缺失/同名文件、失败重试、重复导入、读取预算、文件变化、身份切换和迟到回执。装配变更再跑 `scripts/smoke_core_backend.py`（临时数据和模拟模型）；真实 QQ 上传、桌宠、设备与外部服务另做验收。源码在后端重启后加载，文档修改不替换运行进程。实施历史见 [材料执行单](../../docs/archive/responsibility_reorganization_20261014/materials_responsibility_execution_plan_v1.md)。
