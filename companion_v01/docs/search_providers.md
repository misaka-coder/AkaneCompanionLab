# 搜索选型与 REST 协议

[后端地图](../README.md)列根文件入口；工具参数、就绪缓存、MCP/REST 调用选择、证据渲染和分页归 [tools](../tools/README.md)。这里维护选型快照、协议客户端和共同错误契约，不负责实际消息发送。

<a id="selection"></a>
## 提供商选型快照

[web_search_provider.py](../web_search_provider.py) 的 `SearchProviderDescriptor` 描述 ID/别名、显示名、支持动作、uses_mcp、瞬时错误集合与 REST 工厂。`resolve_web_search_provider_selection` 产出单一 `WebSearchProviderSelection`，由 [WebSearchToolHandler](../tools/handlers/web_browser.py) 保存并构造客户端；显示、支持动作、就绪与执行经 [common.py](../tools/handlers/web_browser_runtime/common.py) 消费同一描述符。

配置/ID/别名使用同一归一化规则；登记表在 RLock 内整体登记或注销主 ID 与别名。空名、auto 和任一冲突使整次登记失败，替换需先注销。登记/注销只影响后续选型，已经捕获的 descriptor 和 rest_client_factory 不再次按 ID 查表；这是进程内选择快照，不是插件 generation 租约。

`auto` 仅在专用 `DEEPSEEK_SEARCH_API_KEY` 非空时选 DeepSeek，否则选 AnySearch；选中默认实现已注销返回 unavailable，未知显式值返回 unknown，均不因另一家有 Key 而改选。工厂缺失或选型失败明确抛错，不默认创建 AnySearch。DeepSeek 凭据优先专用 Key，之后依次检查 CHAT、TEXT 成对配置，只有同一对 URL host 属于 api.deepseek.com 或其子域时才复用该对 Key，不能跨配置混配。

<a id="errors"></a>
## 错误、就绪与重试归属

[search_provider_contract.py](../search_provider_contract.py) 定义 `SearchRestClient` 的最小接口及 `SearchRestError(reason, retryable)`；AnySearch 保留 `AnySearchRestError` 历史别名。客户端原因使用短标识，但 Error 构造器只转字符串并截断至 120 字，不校验标识正则。`retryable` 描述错误性质，客户端自身不自动重试；[search_feedback](../tools/handlers/web_browser_runtime/search_feedback.py) 依描述符的瞬时集合投影工具状态，不原样照搬这个布尔值。

[search_readiness](../tools/handlers/web_browser_runtime/search_readiness.py) 的 REST 探测会真实访问服务，不是纯本地字段检查。传输和回退由 [search_transport](../tools/handlers/web_browser_runtime/search_transport.py) 控制：AnySearch 未配置可用 MCP 时直走 REST；已调用 MCP 后出现传输失败或工具错误结果时，仅 search/batch_search 可回退 REST，其余动作保留 MCP 失败。DeepSeek 跳过 MCP；provider 支持动作集合不表示每个传输都实现全部动作。身份、原因和选型更改须核对路由健康/能力展示，避免与执行分离。

<a id="anysearch"></a>
## AnySearch REST

[AnySearchRestClient](../anysearch_rest_client.py) 默认 POST `/v1/search`，支持 search/batch_search；REST 不实现 extract/get_sub_domains。单次 query 规范空白并截至 240 字，结果数限制 1–10，传递 domain；批次最多四个查询串行执行，按 URL（缺 URL 用条目稳定表示）去重并保留 search_query。

请求可带 Bearer，响应限制 2 MiB；读取多一字节以辨认超限。HTTP 认证拒绝、限流、网络失败、无效响应与上游业务码分开映射，不把全部异常解释成同一错误。`api_key()` 供渲染前屏蔽，不写入结果正文。协议验证：[anysearch_rest_client](../../tests/test_anysearch_rest_client.py)。

<a id="deepseek"></a>
## DeepSeek Search 与 Fetch

[DeepSeekSearchClient](../deepseek_search_client.py) 构造 `/v1/tools/search` 与 `/v1/tools/fetch`；支持 search/batch_search/extract，get_sub_domains 明确不支持。批次最多四个查询串行且按 URL 去重；源码没有账号级限速器，批次串行不构成跨请求 QPS 保证。当前 api_host 接受 http/https 前缀，不应把可配置实现写成强制 HTTPS。

搜索完整 query 限 128 字。domain/sub_domain 同时给出时取合法更窄 host，互不包含或非法 host 报错；已有 site: 与指定 host 冲突也拒绝，不静默丢筛选。`_fit_query` 优先保留完整站点条件，自由文本按空格边界截断；站点本身过长或截断破坏 site: 词有独立错误。结果 source 可由 site_name 补充；字段更改须联动 [search_evidence](../tools/handlers/web_browser_runtime/search_evidence.py) 实际消费的 snippet/summary/source/date。

Fetch 空正文失败，Markdown 按返回保留，不反转义原文反斜线/行内代码。`_post` 要求 Key，通过 Authorization 发送、限制响应字节预算；HTTP 认证、余额、抓取拒绝/页面不可用、请求过大、超时与限流按 action 分类。协议验证：[deepseek_search_client](../../tests/test_deepseek_search_client.py)、[web_search_boundaries](../../tests/test_web_search_boundaries.py)。

## 修改与验证

选型、别名、未知值/缺凭据、注册表快照及第三方描述符扩展见 [web_search_provider_contract](../../tests/test_web_search_provider_contract.py)。工具结果与分页联动见 [web_search_paged_results](../../tests/test_web_search_paged_results.py)、[native_web_search_tooling](../../tests/test_native_web_search_tooling.py)。这些隔离测试不代替外部服务计费、账号配额或线上协议验收。
