# 公网访问开发地图

这里负责用户公网链接的 URL/地址判定、请求级 HTTP 传输和 QQ 音频链接预检，不下载登记材料、不发送消息。材料接入见 [materials](../materials/README.md)，入站鉴权见 [host/security](../host/security/README.md)。

## 按修改目标找入口

| 要改什么 | 实现与交接 |
| --- | --- |
| URL、地址/peer、来源显示和指纹 | [urls.py](urls.py)：`validate_public_http_url`、`validate_response_peer`；材料层解释拒绝码 |
| Fake-IP 回退、加密解析和缓存 | [dns.py](dns.py)：`resolve_public_dns`；触发条件归 urls |
| IP 绑定、Host/SNI、证书和请求内重试 | [http.py](http.py)：`PinnedPublicAdapter`、`get_pinned_public_response`；响应交给材料下载方 |
| QQ 远端音频小样本预检 | [audio.py](audio.py)：`resolve_public_audio_url`；实际发送归 QQ delivery |
| 浏览器共用主机分类 | [urls.py](urls.py)：`is_private_or_local_host`；不决定访问权限 |

材料 `ingest/links`、`remote_media`、`downloads` 的公网路径先取得 `PublicUrlTarget`，再以已验证地址发起 pinned GET；[ingest/downloads.py](../materials/ingest/downloads.py) 的 `AttachmentPublicDownloadMixin` 校验响应、处理跳转和预算，后续写入/登记仍归材料模块。QQ 音频则走独立的 urllib 预检，再由渠道发送，不经过这套材料 HTTP adapter。

## URL 与连接证明

[urls.py](urls.py) 的 `validate_public_http_url` 拒绝不支持的 scheme、凭据、本地主机和非公网地址；全部解析结果都必须通过检查，不能从混合答案中只挑公网地址。IP 字面量直接检查，不进入 resolver。返回的 `PublicUrlTarget` 保存本次允许连接的地址集合，不授予任意跳转许可；完整 URL 不进入该对象的 repr。

`validate_response_peer` 检查活跃 socket；若零正文或关闭连接的响应已释放 socket，可使用请求内保留、且 origin 匹配的 `ValidatedPublicPeer`。两条分支都经 `validate_public_peer` 确认地址是公网且属于目标集合，不能以任意附加字段绕过校验。来源显示与指纹函数只转换文本，不请求网络，也不证明目标可访问。

## DNS 回退与缓存

[urls.py](urls.py) 的 `_resolve_public_host_addresses` 默认先用系统 DNS。仅当答案含 `198.18.0.0/15`、未混入其他非公网地址且 `PUBLIC_URL_DNS_FALLBACK_ENABLED` 开启，才调用加密解析；普通私网或混合私网答案仍拒绝，IP 字面量不回退。关闭回退与回退失败有独立错误码，不能误报成普通坏链接。

[dns.py](dns.py) 的 `resolve_public_dns` 按域名共享唯一的 TTL/LRU `_CACHE`；`_LOCK` 只覆盖缓存读写，网络查询不持锁。`_query_both_families` 并行取 A/AAAA，不能隐藏失败地址族或非公网答案；结果回到 URL 层统一作公网判断。`_query` 使用数值 TLS endpoint，只传域名/记录类型，不传原 URL、Cookie 或凭据，不接收 HTTP 跳转或环境代理；核验问题记录、CNAME 链、地址族及响应大小/期限。endpoint 顺序、有限重试和 TTL 计算归本模块，解析失败抛 `PublicDnsError`，不替换进程或系统 DNS。

## 请求绑定与下载责任

[http.py](http.py) 的 `PinnedPublicAdapter` 再核验目标，并把 socket 固定到已验证 IP，同时保留原域名的 HTTP Host、TLS SNI 与证书身份。连接建立时先核验 peer，再发送 HTTP 字节；连接证明随响应保留。adapter 拒绝非 GET、目标不符、代理或关闭 TLS 验证的请求。

`get_pinned_public_response` 使用调用方的请求级 Session，替换两个 scheme 的 adapter，关闭环境代理与自动跳转，不创建全局 Session。最多尝试前三个已验证地址，共用同一 deadline；只有连接/超时错误进入重试，HTTP 错误状态原样返回。

返回的是流式响应。调用方负责响应关闭、peer 校验、每次跳转的新目标校验及总下载预算；[downloads.py](../materials/ingest/downloads.py) 还负责跳转次数、字节上限、原子写入与 `.part` 清理。HTTP 层的重试期限不能替代整个下载的期限。yt-dlp 仍使用自身网络栈及材料层的提供商规则。

## 音频预检与实际发送

[audio.py](audio.py) 的 `resolve_public_audio_url` 检查初始/最终 URL 与主机，`_PublicAudioRedirectHandler` 在跟随跳转前检查新目标；最多读取 512 字节样本，结合 Content-Type 与格式特征拒绝 HTML 等非音频响应，不下载整首音频。resolver/opener 可由调用者提供，预检返回 `ready` 或具体失败状态。

`_audio_hostname_status` 保留按 `PROVIDER_AUDIO_HOST_SUFFIXES` 的提供商兼容规则：匹配提供商主机时会放行 `private_or_reserved_host`；它不是材料链路的 Fake-IP 回退，也不能描述为仅豁免 `198.18.0.0/15` 地址。修改时核对真实提供商子域、伪装后缀、私网和跳转分支，不把两套策略混用。

[QQToolDeliveryPort.send_audio_url](../channels/qq/delivery/tool_port.py) 只有预检成功后才调用 gateway 的 `send_voice_url`。`ready` 仅允许发送方尝试，既不表示完整读取，也不表示 OneBot 已发送；实际成功/失败以发送回执为准。

## 主机分类与访问授权

[urls.py](urls.py) 的 `is_private_or_local_host` 只分类主机名/字面量，不解析 DNS、不授权访问。[BrowserCandidatesMixin](../browser/managed/candidates.py) 用它过滤候选链接，[BrowserCommonMixin](../tools/handlers/web_browser_runtime/common.py) 为工具入口提供同一分类；是否允许私网仍归各调用方的开关与校验流程，不能用分类结果替代公网 URL/peer 校验。

已配置的 OneBot 本地 API、模型/语音服务、插件和 MCP 保持各自连接实现；用户配置的服务端点不统一套公网下载策略。[浏览器](../browser/README.md) 管页面、会话和下载交接，也不因复用分类函数而改用材料 HTTP adapter。四个 network 实现不保存 Bot/会话业务状态；调用方直接从实际 owner 导入，DNS 缓存由 dns 模块统一持有。

## 修改与验证

按改动选择检查，不因文档列出测试就视为已执行：

| 修改范围 | 验证入口 |
| --- | --- |
| URL、混合私网、peer、来源显示 | [test_public_url_policy.py](../../tests/test_public_url_policy.py) |
| Fake-IP 条件、A/AAAA、TTL/失败、Host/TLS、连接证明、最多三地址重试与跳转 | [test_public_network_compat.py](../../tests/test_public_network_compat.py) |
| 实际下载、预算、失败清理和材料接线 | [test_attachment_ingest.py](../../tests/test_attachment_ingest.py)、[test_attachment_ingest_runtime.py](../../tests/test_attachment_ingest_runtime.py) |
| 音频样本、提供商兼容和真实发送回执契约 | [test_qq_music_share.py](../../tests/test_qq_music_share.py)、[test_onebot_transport.py](../../tests/test_onebot_transport.py) |
| 链接卡/远端连接消费 | [test_qq_miniapp_share.py](../../tests/test_qq_miniapp_share.py)、[test_plugin_connection_settings.py](../../tests/test_plugin_connection_settings.py) |
| Bot 与后端装配 | [test_bot_runtime.py](../../tests/test_bot_runtime.py)、[test_backend_route_modules.py](../../tests/test_backend_route_modules.py)、[smoke_core_backend.py](../../scripts/smoke_core_backend.py) |

在仓库虚拟环境以临时数据根/空配置运行对应 `python -m unittest tests.<名称>`。fixture/回环服务检查不证明实际外网、代理/TUN、DoH、媒体提供商或 OneBot 当前可达，需要时在目标环境单独验收。
