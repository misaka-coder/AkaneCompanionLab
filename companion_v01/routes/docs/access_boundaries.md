# 入口权限与身份边界

[模块地图](../README.md)给出真实装配。本篇区分路由本身、注入的鉴权对象和领域权限；CORS/OPTIONS、能读取目录或通过参数解析均不是写权限。

## 管理凭据与桌面会话

[AdminWriteAuth](../../host/security/deployment.py)在配置 token 时要求 Bearer 或 `x-akane-admin-token` 精确匹配；此分支以凭据授权，不额外套用 tokenless Origin 规则。无 token 的本机兼容模式同时要求 loopback 与可信浏览器来源；跨站、opaque/null、畸形来源不继承本机信任，原生无浏览器来源头调用沿其专门判断。失败保留 401 `admin_auth_required` 或 403 `local_origin_required/local_request_required`。

[desktop_auth](../desktop_auth.py)签发前调用 `auth.admin.authorize`，响应 no-store。[DesktopConversationAuth](../../channels/desktop/auth.py)先尝试 admin，再验证短期桌面凭据；凭据仅覆盖列出的 method/path、当前 Bot 前缀或默认 Bot 别名，过期和跨 Bot 拒绝。WebSocket 可通过指定子协议携带凭据。修改接口路径时联动 `is_desktop_conversation_path` 与受信前端传输；该凭据不升级为通用管理权限。领域身份见[桌面身份与鉴权](../../channels/desktop/README.md#身份与鉴权)。

## 端点判断与解析次序

| 入口 | 实际准入与正文边界 |
|---|---|
| [workbench](../workbench.py) | 端点使用注入的桌面 auth；JSON helper 先 authorize 再解析对象，之后 service.scope/sessions.require 限制会话。类型化 Query/Form 仍可能由 FastAPI 在函数调用前校验。 |
| [model_services](../model_services.py) 写入、预设与探测 | 先管理鉴权，再 `_request_mapping`；该 helper 对坏 JSON/非对象返回空映射，后续由配置服务判错，不能描述成统一 400。GET 脱敏配置快照无此 guard。 |
| [control_center](../control_center.py) | settings-catalog/{key} POST 先管理鉴权再解析；运行快照与目录读取沿只读路径。 |
| [memory_settings](../memory_settings.py)、[activities](../activities.py)、[plugins](../plugins.py) | 各自管理入口包括读取均执行管理鉴权。活动请求拒绝未知字段，正文上限 8 KiB，不能指定 owner/namespace。 |
| [scene](../scene.py) POST | 端点业务前 authorize；typed payload 已由 FastAPI 解析/校验，不能承诺无权限时一定先于所有 JSON 校验。资源 GET 另见下节。 |
| [think](../think.py) 及控制端点 | 先检查 JSON/对象，再 `_stamp_desktop_origin`。它清除调用方 `_memory_desktop_ref/_memory_qq_ref/memory_channel`；有 owner_private_policy 时按鉴权结果 stamp，且仅 policy.enabled 时将未授权强制拒绝。之后才领取公共额度和持久队列。不能把这条条件授权写成统一 admin 拦截。 |
| [capabilities_runtime](../capabilities.py) | 各组从 common 解析 profile/session 并交领域服务；路由组没有统一 admin authorize 注入。配置、审批、发现、工作流等接口不能仅因归在 capabilities 下就声称已由管理 token 保护；具体安全状态须连同实际部署与 owner 校验审查。 |

## 渠道入口

- [Petdesk](../petdesk.py)：`/pet/turn` 无条件先调用注入 auth，再读正文、占准入与运行模型；Bot 装配传入 desktop.auth，未注入时用本机兼容 auth。短期桌面白名单没有 `/pet/turn`，故“共用对象”不表示它接受短期聊天 token。健康、快照和资源清单只读开放；音频由每轮不可猜令牌约束。表现/音频状态归[Petdesk 服务](../../channels/desktop/docs/materials_and_petdesk.md#petdesk)。
- [voice](../voice.py)：实时 WebSocket 使用 admin/桌面 auth；当 owner_private_policy.enabled 且未授权时以 1008 关闭。可信 factory 以宿主 stamp 构造原会话引用，共享私聊恢复在原 coordinator hold 内进行；不能把该条件 guard 推广为所有 ASR/TTS HTTP 路由的统一鉴权。
- [qq](../qq.py)：状态与自检由 diagnostic/admin auth 管理；WebHook 按 channel_config 校验请求原始 body 的凭据/签名后才解析 JSON，再校验事件自身 Bot 身份，最后交同一个 gateway 事件入口。兼容模式是否要求 webhook 凭据由部署配置决定。
- [satellite](../satellite.py)：状态 GET 管理鉴权；两个 WebSocket 委托同一 DesktopSatelliteService，presentation_only 单独标识。连接鉴权、租约与命令/表现 ACK 由[卫星服务](../../channels/desktop/docs/transport_and_delivery.md#连接与租约)持有，路由不把状态可读等同设备执行授权。

## 只读与资源访问

[core](../core.py)、[system](../system.py)、[bots](../bots.py)公开健康/指标/资源清单和登记表的投影，不持有第二套运行状态。资源清单按 Bot 前缀生成。`/scene/assets/{relative}` 不经管理 auth，路径由领域 resources.file 校验；不能据此任意读取磁盘。桌宠材料/产物内容和工作台资源仍走各自身份、资源 token 或会话鉴权与 broker 校验，见[资源交接](workbench_resources.md)。

验证入口：tests.test_instance_channel_security、tests.test_desktop_conversation_auth、tests.test_multi_bot_desktop_routes、tests.test_petdesk_bridge、tests.test_scene_route_auth。重点核对 token/Origin 的不同分支、跨 Bot/角色/会话、失败零业务调用及响应脱敏。
