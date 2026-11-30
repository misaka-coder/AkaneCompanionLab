# OneBot 传输、动作授权与小程序卡片

[模块地图](../README.md)管理Bot装配，OneBot客户端不拥有会话身份。输入准入沿当前QQ作用域与owner检查，真实发送及回执消费见[交付](delivery.md)。

<a id="transport"></a>
## 网络调用与副作用分类

[transport.py](../onebot/transport.py) 绑定原Bot配置，每线程 requests.Session 禁用环境代理继承、不跟随重定向；受管API地址与凭据来自配置，不把token、原始诊断路径写入公开回执。连接建立前 ConnectTimeout 可确认未发送；read timeout、广义连接异常、不明确HTTP错误和无效JSON记unknown，保留安全原因码而不猜执行结果。HTTP401/403或本地缺配置/撤销是failed，但不授权媒体格式回退。

媒体动作必须有明确OneBot status=failed、非零retcode与ENOENT/ENOTDIR/open前置拒绝证据才获得 media_fallback_allowed；泛failed媒体响应仍可能是副作用未知。纯文本/只读动作沿各自SDK规则，不能把媒体保守分类套成所有操作的统一成功判断。[media.py](../delivery/media.py) 仅凭该标志尝试同动作另一种路径表示，unknown不重试此媒体动作。图卡失败后另发文字说明是独立展示策略，不等同换格式再发送原媒体，见[图卡回退](delivery.md#presentation)。

<a id="actions"></a>
## 目的地与引用来源分别授权

[model_actions.py](../onebot/model_actions.py) 在实际execute前校验action白名单、参数和owner-only动作。普通用户可访问当前会话消息、可信引用及当前目标近期Bot消息（最多64条）；主人跨会话权限仍经原owner判断，不由目标坐标或模型自报身份赋予。目标检查通过不代表引用的来源消息也可读。

`get_forward_msg` 的forward资源ID与message ID分开，只在专用白名单范围用；普通get_msg不能用转发ID代替授权。单条forward与四类send/forward都遍历 message/messages、数组、嵌套node.content和CQ中的原消息引用，越域拒绝时零transport调用。结构化text段正文不重解析；auto_escape仅对普通send顶层message字符串豁免解析，forward仍核引用。跨会话来源必须有原owner权限或已核可信来源，不能靠套一层node逃逸。

[delivery/actions.py](../delivery/actions.py) 的前后hook只观察/处理原动作，不扩大授权；成功当前会话纯文字/reply才形成可抵扣流正文的回执，媒体/提及/卡片不推断成角色正文。Bot自检未发送测试消息时明确not_tested。

<a id="miniapp"></a>
## Ark小程序数据与一次发送凭据

[miniapp.py](../onebot/miniapp.py) 走NapCat真实模板/签名接口，不手工伪造平台已验证卡片。参数白名单及公有URL格式校验不等于宿主下载URL；返回Ark结构与大小上限256KiB仍需核验。B站等需原生卡片转发的情况保留 native_card_forward_required，不用猜测JSON兜底成功。

`MiniappCardStore` 为每Bot进程内暂存，键绑定actor、会话、角色作用域；TTL900秒、最多128项，重启全部过期。send在锁内一次claim具体目标，网络异常也消耗，防止未知副作用被重复触发；同目标重入返回原receipt，不同目标拒绝，不重新发送。scope匹配不替代原目标授权，这不是持久跨进程投递台账。

正常生成在 delivery/actions 中收起签名 JSON，仅返回 `stage=generated`、`card_ref` 和有效期；发送用既有 send 动作携带句柄，与 `message` 二选一。raw Ark 只供按需读取，不是 send-ready；生成不算可见交付或结束回合。B站 `source`、`type=bili` 和自定义同 AppID 路径结构化拒绝，不尝试元数据抓取或普通链接兜底；已有原生卡片仍按原消息与目标分别授权后转发。历史同视频富预览对照不构成任意 BV 生成支持，见[阶段验收](../../../../docs/archive/qq_cards_media_202609/qq_miniapp_link_handles_20260908.md)。

## 验证入口

- [转发授权](../../../../tests/test_qq_forward_authorization.py)：嵌套node/CQ、text字面与auto_escape差异、主人和普通用户、拒绝零调用。
- [媒体安全](../../../../tests/test_qq_media_retry_safety.py)、[文字未知](../../../../tests/test_qq_text_unknown_delivery.py)：连接前失败、unknown、明确路径拒绝与有限回退。
- [模型动作](../../../../tests/test_onebot_action_tool.py)、[来源绑定](../../../../tests/test_qq_forward_source_binding.py)：准入、目标和可信引用来源。
- 小程序调用还需实际NapCat版本与账号模板支持，测试替身不能证明远端签名/客户端展示成功；失败保持原原因，不模拟平台卡片。
- [小程序契约](../../../../tests/test_qq_miniapp_share.py)：真实 handler/port/HTTP 边界配合外部响应替身，覆盖生成非交付、一次claim、过期/容量/作用域、并发及未知发送不重放，不代替客户端播放验收。
