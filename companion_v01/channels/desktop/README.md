# 桌宠后端通道开发地图

本目录将受信桌面请求、设备连接、工作台观察和 Petdesk 协议接到共享服务。界面与原生设备实现见 [desktop_pet_next](../../../desktop_pet_next/README.md)；模型循环、材料、养成、音乐、角色包分别由 [Agent](../../agent/README.md)、[materials](../../materials/README.md)、[care](../../care/README.md)、[music](../../music/README.md)、[characters](../../characters/README.md) 持有。

## 入口与状态归属

| 要改什么 | 主要入口 | 状态与交接 |
| --- | --- | --- |
| HTTP 装配与 Bot 身份 | [assembly](assembly.py)、[identity](identity.py)、[contracts](contracts.py) | [bots/http](../../bots/http.py) 构造各 Bot 的路由；bindings 捕获该 Bot 的交付/可用性回调 |
| WS 连接、设备调用与展示 | [satellite/service](satellite/service.py) | 同一服务持有锁、执行连接、展示连接及 pending；详见[传输与交付](docs/transport_and_delivery.md) |
| 普通/后台聊天 | [turns](turns.py)、[delivery/events](delivery/events.py)、[delivery/mirror](delivery/mirror.py) | [routes/think](../../routes/think.py) 与持久队列进入共享 Agent，最终演出由共同交付策略处理；角色会话（`agent_id=""`）与桌宠 `/think` 对齐 `speech_units_v1` 与 `voice_output_enabled`，工作台 `_run_role` 及排队通知经 `DesktopEventMirror` 顺序非阻塞镜像推桌宠，桌宠 `/think`/`/think_once`/`/think/steer` 先冻结 `history_boundary` 再纯落盘同步至工作台事件流（零回环） |
| 工作会话、恢复、编辑和资源 | [workbench/service](workbench/service.py) | 原 Jobs/inbox/Store/project 服务是状态 owner；见[工作台机制](docs/workbench.md)与[HTTP契约](workbench/CONTRACT.md) |
| 附件、屏幕、面板、文件 HTTP | [inbound](inbound/attachments.py)、[delivery/material_files](delivery/material_files.py) | 材料服务管理文件和台账，路由调用 artifact broker；见[材料与Petdesk](docs/materials_and_petdesk.md) |
| 连续屏幕原图与主动静默 | [inbound/screen_frames](inbound/screen_frames.py) → Agent 当轮图片；客户端缓冲/采集在 pet/perception | 见[连续观察指南](../../../docs/desktop_screen_observation_direct_v1.md)；不建立旧屏幕摘要工作区，也不代表图片不离开设备 |
| 播放与 Petdesk 展示/语音 | [music_control](music_control.py)、[petdesk](petdesk/requests.py) | 播放按真实执行回执结算；Petdesk 复用共享 TTS 和角色资源 |

包 `__init__.py` 用于包标识。`DesktopChannelBindings` 是构造期回调引用；实例创建及跨 Bot 共用由 BotRuntimeFactory/host bootstrap 负责。PCUse、个人 Chrome 共用 [execution/desktop](../../execution/docs/broker_and_desktop.md#设备结果与像素) 的作用域、派发和结果清洗；窗口、标签、AX 与输入状态在原生执行器，通道仅持连接/请求/回执。

## 身份与鉴权

[DesktopConversationAuth](auth.py) 使用每次实例生成的签名密钥签发 600 秒受限 token，核对签名、有效期、Bot 前缀、明确路径和方法。书桌自定义提示仅开放精确的 `GET/POST /workbench/custom-prompts`，不开放任意 prompt 或系统设置端点。管理员授权仍走 [AdminWriteAuth](../../host/security/README.md)；token 只允许会话/工作台声明端点，不获得设置管理或任意路径访问。默认 Bot 的无前缀 URL 按现有兼容入口处理；其他 Bot 前缀不匹配直接拒绝，重启后旧 token 失效。

签发先检查管理授权：配置 admin token 时以凭据精确匹配授权；无 admin token 的本机兼容分支才同时检查 loopback 与 Origin。该分支中 Tauri 原生无 Origin 请求、开发 Vite 1420 与打包 Tauri 来源按 host policy 准入，外站及 `null` 拒绝。合法桌面短 token 按其签名/范围访问；语音通过 `sec-websocket-protocol` 传凭据，避免放入 URL。各端点是否强制拒绝未授权仍按[路由准入](../../routes/docs/access_boundaries.md#渠道入口)执行，尤其 think/实时语音存在主人私人策略启用条件；不能由鉴权对象的存在推定全路由保护。入口见 [desktop_auth](../../routes/desktop_auth.py)、[语音路由](../../routes/voice.py)。Satellite 独立使用配置的设备凭据，见[连接与租约](docs/transport_and_delivery.md#连接与租约)。

[identity](identity.py) 解析会话、实际用户、角色选择；工作台要求受信桌面传来的 profile/session/character，并签发内部 conversation ref。物理桌面身份用于 inbox、展示、控制；启用主人私聊共享时，角色记忆/材料使用 [private policy](../../conversation/private/README.md) 的映射，工作 Agent 的材料与执行用物理父坐标，记忆用 Agent namespace。显示名、当前窗口选择和短文件编号不能重新定义这些身份。

## 状态与资源视图

[views/status](views/status.py) 从实际服务生成健康、依赖、能力与材料统计；[views/resources](views/resources.py) 从角色包清单解析默认服装/表情和资源概览。[contracts](contracts.py) 声明客户端协议版本、端点和普通错误 payload，声明具备能力不等于一次调用已经执行。

桌面文本/活动时间归 [inbound/context](inbound/context.py) 规范化；[prompts/context/desktop](../../prompts/context/desktop.py) 与 [activity](../../prompts/context/activity.py) 渲染已有观察、养成和媒体材料。养成事实解释归 [care/snapshot_context](../../care/snapshot_context.py)，歌曲/歌词/共听和时间线归音乐服务，TTS 准入归 [voice/tts](../../voice/tts/service.py)。提示同轮冻结位置仍在共享 Agent。

## 验证入口

| 机制 | 主要检查 |
| --- | --- |
| token、Origin、Bot 隔离 | [desktop_conversation_auth](../../../tests/test_desktop_conversation_auth.py)、[local_admin_origin](../../../tests/test_local_admin_origin.py)、[multi_bot_desktop_routes](../../../tests/test_multi_bot_desktop_routes.py)、[owner_private_session](../../../tests/test_owner_private_session.py) |
| 连接/租约/取消/真实执行 | [satellite_receipt_renewal](../../../tests/test_satellite_receipt_renewal.py)、[completion_satellite_cancellation](../../../tests/test_completion_satellite_cancellation.py)、[desktop_satellite_local_capabilities](../../../tests/test_desktop_satellite_local_capabilities.py)、[computer_use_transport](../../../tests/test_computer_use_transport.py) |
| 进度与交付作用域 | [desktop_background_progress](../../../tests/test_desktop_background_progress.py)、[desktop_completion_file_scope](../../../tests/test_desktop_completion_file_scope.py)、[local_music_control](../../../tests/test_local_music_control.py) |
| 工作台/恢复/分支 | [工作台专题验证](docs/workbench.md#验证) |
| 材料、屏幕、Petdesk | [材料专题验证](docs/materials_and_petdesk.md#验证) |
| 跨模块入口 | [backend_route_modules](../../../tests/test_backend_route_modules.py)、[smoke_core_backend](../../../scripts/smoke_core_backend.py) |

静态引用和模拟服务测试不能证明原生桌宠已显示、音频已播放、生产模型/QQ 已交付。修改对应边界时另验断连、旧 epoch、重复输入、停止、缺失材料、切换 Bot/角色及真实原生设备。
