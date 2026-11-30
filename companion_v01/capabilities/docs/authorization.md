# 能力调用许可与一次性确认

返回[能力地图](../README.md)。本专题对应 [permissions.py](../authorization/permissions.py)、[requests.py](../authorization/requests.py)、[approval.py](../configuration/approval.py) 与 [approval_policy.py](../configuration/approval_policy.py)。

## 身份先于审批

`tool_identity_rejection` 在许可/派发前验证 descriptor 的 `owner_only` 必须是布尔值，启用主人限制时使用可信入站 actor，而非共享群的存储 profile。普通 context 未带 actor 字段可回用 profile；显式空 actor 保持空。QQ owner-only 还要求可信入站 `actor_profile_user_id`；`global_scope`、系统唤醒或业务参数不授予主人身份。

QQ 网关将已核验主人映射为 master；桌面/场景/Web 使用宿主 `WEB_OWNER_PROFILE_USER_ID`。审批可以批准原动作，不能把其他调用人变为主人。设备派发、插件管理与托管浏览器都应沿此身份 gate；普通读取若使用主人的共享持久资料，也保留 gate。

Satellite 的 QQ 渠道准入由 [tools/execution/permissions.py](../../tools/execution/permissions.py) 核当前可信 `actor_stable_id` 与数值 `MASTER_QQ` 的关系；共享群 profile、保存的 `qq_delivery_context.user_id`、昵称或群 owner/admin 不授予绑定电脑权限。真实主人可从群或私聊进入后续设备/具体动作许可，缺 actor、非主人或未配主人先拒绝。入站来源、审批、在线 receipt、真实执行和交付分别判断。

## 保存策略与调用时决议

`approval_mode_for_capability` 的优先级为具体 capability 覆盖 → 调用方分类后显式传入的 family → 默认模式。family 不按名称前缀猜测，以免只读 MCP/插件动作被当成有副作用操作。策略仅有 ask_each_time、trusted_auto_allow、disabled；读取异常使用 ask_each_time，能力不可用/禁用、等待确认和身份拒绝分开返回，CapCore 负责许可算法。

用户入口与两组配置见[访问权限分组](../../../docs/access_permission_families_v1.md)。电脑交互在 [desktop dispatch](../../execution/desktop/dispatch.py) 用具体 prepare binding 接续 execute；直接允许仍核该绑定及当前策略，不重复制造审批。禁用或 prepare 期间策略变化阻断旧放行，旧 grant 不能覆盖禁用。

保存的数据在规范化边界兼容版本一的 defaultMode，并转换为 operations/extensions family；工具名用 [protocol/names.py](../../tools/protocol/names.py) 的 canonical 名称，具体当前名称覆盖对应旧名。目录中的审批字段是策略投影，真正执行仍按当前请求重新决议。

## 请求、批准与恢复

[engine 工厂](../../engine_services/service_factories.py) 创建并复用同一个 `CapabilityApprovalStore`；它在实例 RLock 内管理内存请求和 grant，HTTP/QQ 确认入口与执行器使用同一实例。

1. `build_approval_request_fingerprint` 对规范化动作参数生成确定指纹。创建请求绑定存储 profile、session、capability、action、fingerprint、resource、device 及授权 actor；这些字段全相同的 pending 请求去重。
2. 请求默认 TTL 为 300 秒，范围 30–900 秒。仅 pending 可被批准/拒绝，过期或已决议明确返回状态。公开预览使用裁剪/脱敏结果，内部 actor 通过宿主专用 `get_resume_binding` 恢复。
3. 批准产生 grant，其到期时间取请求到期与批准后 120 秒的较早值。批准不表示动作已经执行。
4. `resolve_grant` 必须匹配 profile、session、capability、action；调用方提供的 actor/resource/device/fingerprint 也必须存在并精确匹配。执行器应传入当前动作所有适用绑定，不能把未提供的可选字段当作已核验。成功兑换在同一锁内标记 redeemed，使并发重试不能重复消费。

执行、失败、任务续跑与真实回执归 [execution](../../execution/README.md)、原工具 handler 和渠道；请求库只负责许可状态与绑定。

<a id="verification"></a>
## 验证入口

- `tests.test_computer_use_permissions`、`tests.test_plugin_owner_permissions`：可信 actor、共享存储 profile、owner-only 先于派发。
- `tests.test_capcore_runtime`、`tests.test_capability_approval`：策略与目录投影、请求去重、决议/过期。
- `tests.test_execution_approval_redemption`：绑定不符、跨会话、重放和一次性消费。
- `tests.test_capability_route_modules`、`tests.test_backend_route_modules`：HTTP 宿主鉴权与审批交接。真实 QQ 确认/恢复还需渠道环境验收。
