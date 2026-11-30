# 宿主安全入口开发地图

这里保存部署凭据绑定、入站鉴权和模型请求准入实现。服务装配归 [bots](../../bots/README.md)，应用挂载归 [host](../README.md)，出站公网请求归 [network](../../network/README.md)。

## 按修改目标找入口

| 要改什么 | 实现 | 实际使用方 |
| --- | --- | --- |
| 部署配置缺失、QQ 档案不匹配或启动前失败 | deployment.resolve_instance_deployment_security | bots/assembly 在创建引擎前解析并绑定 |
| 管理端令牌或本机兼容模式 | deployment.AdminWriteAuth | 管理路由；桌宠会话鉴权也先调用管理授权 |
| QQ webhook 令牌/HMAC、self_id、OneBot header 或共享路径投影 | deployment.QQChannelRuntimeConfig | routes/qq、QQ gateway/onebot/transport、QQ 附件接入 |
| 桌面设备凭据来自哪里 | deployment.DesktopSatelliteAuth | Bot 装配将凭据绑定到 satellite 服务；实际连接/校验归渠道 |
| 请求忙碌、每日额度、计数和释放 | admission.PublicThinkGuard | /think、/think_once、Petdesk presentation 与 scene；状态由 HTTP/控制中心消费 |
| 桌宠短时会话凭据、路径作用域或跨 Bot | [channels/desktop/auth.py](../../channels/desktop/auth.py) | HTTP 路由与 WebSocket，保持渠道专属授权 |
| 工具调用权限、排队或主人身份 | [capabilities](../../capabilities/README.md)、[conversation](../../conversation/README.md)、[私人会话](../../conversation/private/README.md) | 它们有自己的 authority，这里不新增调用权限或消息队列 |

## 实际部署与请求链

```text
BotConfig / 实例上下文 + 已加载的部署配置 + QQ 档案
    → bots/assembly
    → deployment.resolve_instance_deployment_security（引擎打开数据库前）
    → 不可变 InstanceDeploymentSecurity：qq / admin / satellite
    → BotRuntime 与 QQ、路由、satellite 接线复用这些凭据

HTTP 管理请求 → AdminWriteAuth.authorize → 管理令牌，或无令牌本机连接 + 浏览器来源校验
QQ 事件 → QQChannelRuntimeConfig 的 webhook 与身份核验 → 事件入口
桌宠会话请求 → channels/desktop/auth → 管理授权或受限会话凭据

bots/assembly 创建每 Bot 唯一 PublicThinkGuard
    → /think、Petdesk、scene 的领取/释放边界
    → public_guard snapshot、metrics 与控制中心
```

Bot 工厂按启动顺序完成安全解析；存在 OneBot 共享根时仍按既有方式将当前 Bot 数据根写入绑定值，然后创建和连接服务。部署配置不会在每条消息重读。QQ webhook 与 OneBot 出站凭据、管理令牌和桌面设备令牌分别保留各自用途；签名、令牌比较和身份校验由各自入口执行。

无令牌默认实例要求实际连接来自本机；带 `Origin` 的浏览器请求只接受 Tauri 的 `http://tauri.localhost`、`https://tauri.localhost`、`tauri://localhost`，当前 Vite 的 `http://127.0.0.1:1420` / `http://localhost:1420`，或请求目标本身的 HTTP(S) loopback 同源（供本机 Swagger 使用）。不接受 `null`、外站、任意本机开发端口或任意 Host 声称的同源；来源失败返回 403 / `local_origin_required`。来源校验先于管理副作用，不以 CORS 是否允许读取响应代替 CSRF 防护。

无 `Origin` 时检查已有 `Referer`；两者都没有时仅保留无浏览器来源头的原生 Rust/plugin-http/CLI 请求，以及 loopback 目标的 `Sec-Fetch-Site: same-origin/none`。显式 cross-site/same-site 不降级为原生请求。原生本机兼容不是对恶意本地进程的隔离；非本机仍为 403 / `local_request_required`。管理员令牌与桌宠受限 token 仍按原凭据验证，不对白名单外但持合法令牌的跨设备请求加来源限制。

非兼容实例的部署必填项及 QQ profile 核验保持。共享目录仅投影本 Bot 根下能实际解析的文件；越界或解析失败保留原路径，由后续传输选择发送方式。完整凭据只在部署对象与实际传输链使用，repr 隐藏敏感字段，错误保留安全 reason/field，不新增凭据快照或日志。OneBot 可以是明确配置的本地端点，不套用公网媒体 URL 的规则。

## 实现与类型

| 文件/类型 | 职责 |
| --- | --- |
| [__init__.py](__init__.py) | 包说明。 |
| [deployment.py](deployment.py) | 部署解析与凭据实现；管理端无令牌本机分支集中校验浏览器来源，调用者直接导入所需类型。 |
| DeploymentSecurityError / AuthorizationDecision | 启动错误和请求授权结果；状态码与 reason 按调用路径返回。 |
| QQChannelRuntimeConfig | 绑定账号/端点/凭据、webhook 令牌或 SHA1 HMAC、OneBot self_id 核验、出站 header 和 Bot 文件到共享目录的投影。 |
| AdminWriteAuth | Bearer/替代 header 令牌校验，或带来源边界的本机兼容授权。 |
| DesktopSatelliteAuth / InstanceDeploymentSecurity | 独立设备凭据与本次部署三种绑定的不可变组合；设备连接由渠道服务执行。 |
| [admission.py](admission.py) | GuardDecision 与 PublicThinkGuard，持有一把 RLock、活跃数、当日使用数和时区日键。 |

## 准入状态与边界

`PUBLIC_GUARD_ENABLED` 是配置开关，默认关闭；`MAX_CONCURRENT_THINKS`、`DAILY_THINK_LIMIT` 和忙碌/额度文案由 Bot 工厂的配置视图读取。开启时先检查日额度，再检查并发，成功领取增加活跃数及当日使用数；释放只减少活跃数，不退还日额度。翻日仍按指定时区在领取或 snapshot 时重置使用数，额度不是数据库持久账本。

关闭保护时 `allowed=True, acquired=False`，调用者按 acquired 决定是否释放。失败、取消、流式结束和 scene 工作线程排空都沿调用点处理，计数器不参与工具运行和会话队列。QQ 的事件准入、是否唤醒、排队与主人插话不使用这个 PublicThinkGuard，仍见 [QQ](../../channels/qq/README.md) 与 [会话地图](../../conversation/README.md)。

`runtime.public_guard` 与 `runtime.deployment_security` 由同一 Bot 的入口共享，快照与 metrics 读取该实例状态。桌宠短时会话 token 仍由渠道签发，不能当作管理端授权或其他 Bot 凭据。

## 修改与验证

| 修改范围 | 现有检查 |
| --- | --- |
| 凭据、启动前绑定、QQ 身份与目录投影 | test_instance_channel_security、test_onebot_transport |
| 并发/日额度与关闭行为 | test_public_guard；真实领取/释放由相关路由用例验证 |
| 桌宠/场景 HTTP、WebSocket 与作用域 | test_desktop_conversation_auth、test_scene_route_auth、test_desktop_satellite_local_capabilities |
| 无令牌浏览器来源、简单写入副作用、凭据签发与 WS | test_local_admin_origin（隔离实际控制中心/凭据/语音路由，复用实际 CORS 配置） |
| Bot 隔离、失败清理与 HTTP 接线 | test_bot_runtime、test_bot_runtime_boundaries、test_host_bot_bootstrap、test_multi_bot_desktop_routes、test_backend_route_modules |
| QQ 准入/队列与插件入口 | test_qq_channelcore_admission、test_plugin_qq_inbound_turns、test_plugin_channel_events_v2 |

使用仓库虚拟环境和临时数据/空配置运行对应测试；相关用例覆盖错误令牌/签名/self_id、配置缺失、空态、失败、忙碌、流式取消、重复操作、跨 Bot 和关闭清理。隔离后端 smoke 使用回环模型验收真实启动、聊天和记忆连续性。外部部署、真实 NapCat/桌宠设备与公网入口另需运行环境验收。

本地提交不自动切换运行版本。
