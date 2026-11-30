# 浏览器与搜索工具接入

工具层负责参数、权限接线、领域服务委托与模型结果；页面、线程、下载和个人 Chrome 连接的状态归 [browser](../../browser/README.md)，搜索选型与 REST 协议归[搜索提供商](../../docs/search_providers.md)。工具入口见[模块地图](../README.md)。

<a id="assembly"></a>
## 构造与打开入口

[web_browser.py](../handlers/web_browser.py) 构造页面、搜索、公开网页打开和音乐搜索 handler；[运行接口](../handlers/web_browser_runtime/__init__.py)只组合 mixin，不创建第二份页面或搜索状态。`WebSearchToolHandler` 在构造时捕获 `search_provider_selection`，显示名、支持动作、原因前缀及 REST 工厂消费同一描述符快照；后续登记变化不替换已选工厂。公共小函数在 [common.py](../handlers/web_browser_runtime/common.py)。

`BrowserPageToolHandler` 默认注入实例数据目录下的独立 managed 资料目录；不复用系统浏览器或个人 Chrome 的资料目录，也不把宿主路径开放为模型参数。注入 runner 时保留其原生命周期。[browser_lifecycle.py](../handlers/web_browser_runtime/browser_lifecycle.py) 在每次托管读写和续读选 runner 时，以 `tool_identity_rejection` 核验真实主人；符合共享配置与主人身份才选共享登录实例，否则仍用隔离会话，审批不改变 actor。

[public_pages.py](../handlers/web_browser_runtime/public_pages.py) 的 `OpenBrowserMixin` 只准备公开 URL，实际打开经既有 ExecutorBroker；直接 `execute` 明确拒绝旁路。[music_search.py](../handlers/web_browser_runtime/music_search.py) 将已知平台和查询转换为搜索 URL，委托原桌面打开通道；打开不证明读到页面、播放、登录或下载。

<a id="authorization"></a>

托管 `navigate.project_path` 由 [project_preview.py](../handlers/web_browser_runtime/project_preview.py) 使用与文件工具共用的项目作用域和默认坐标；只交给 runner 受限的解析器，不接收绝对路径、其他项目 ID 或个人 Chrome 目标。
## 参数、授权与请求身份

[browser_inputs.py](../handlers/web_browser_runtime/browser_inputs.py) 按 managed/personal 协议规范化动作，保留输入文字；批次子动作走单步规则。HTTP(S)、用户信息、敏感 query 与私网开关在 URL 边界检查，主机分类复用 [network](../../network/README.md)。这些检查不是所有子资源或重定向的网络沙箱，也不代替执行授权。

[browser_execution.py](../handlers/web_browser_runtime/browser_execution.py) 的顺序是能力查询、个人后端分流、托管 cursor 续读、控制授权、材料准备、真实 runner 调用、结果结算。托管控制动作、批次及接受对话框先经 [browser_authorization.py](../handlers/web_browser_runtime/browser_authorization.py) 的原能力策略或精确审批；未获准不派发。审批预览只给必要目标及文字长度。上传用当前作用域的精确材料句柄解析已有文件，不把任意宿主路径作为输入。

`_run_browser_action` 将父会话 `session_identity` 和可信 `agent_session.agent_id` 随请求交给 [ManagedBrowserPageRunner](../../browser/managed/runner.py)；`run` 在单一 owner thread 内调用 `_bind_request_identity`，避免调用线程竞争覆盖共享归属。Agent ID 只选择自己的任务页，下载、材料与权限仍归真实父会话。runner 异常保留动作 unknown 与观察 failed，不把缺失观察当作未执行或许可重放。

托管 `press` 支持 Space、可选 `hold_ms` 及中点的 `tap_key`；沿用 press 授权，不把按住状态留给下一次调用。宿主取消检查随有时长的动作交给 owner thread，已开始的失败不自动重放。个人后端仍是独立的短按协议。

个人模式由 [PersonalBrowserBackend](../../browser/personal/backend.py) 持有连接、epoch 和标签台账；`new_tab` 用稳定 request_key，未知结果用原 key 查询，`close_tab` 只关闭本会话确认创建的页。点击后发现的标签不自动变成 owned 或 selected。托管动作与个人建页/关页参数分别校验，不互相套用。

<a id="observations"></a>
## 观察、冻结续读与制品

[browser_result.py](../handlers/web_browser_runtime/browser_result.py) 把实际动作、观察状态、页面版本、下载、对话框和逐步结果写入正文及 envelope；[browser_feedback.py](../handlers/web_browser_runtime/browser_feedback.py) 组织失败与下一步提示，[browser_events.py](../handlers/web_browser_runtime/browser_events.py) 产生工作/结果事件。候选控件不代表已操作，动作执行与后续观察成功是两个事实。

托管初页不完整时，`_browser_result_continuation` 返回公开 schema 可执行的 `action=snapshot` 与 cursor。[browser_snapshots.py](../handlers/web_browser_runtime/browser_snapshots.py) 验证用户/会话绑定后只 `read_snapshot` 原冻结记录，按行和字符预算继续；保留原 kind、来源与版本，不调用 `runner.run`，不重滚动、点击或重新捕获。缺失/失效分别报告 page_closed、snapshot_expired、stale_cursor。续页仍不完整时继续返回带 action 的调用。

[正式输出契约](../../browser/result_contract.py) 同时供原生返回说明与编排校验。初页、冻结续页、失败、capabilities 及个人 Chrome 发布 `CapabilityResult`，`.data.text` 与模型页头/恢复教学隔离；续读保留原 observation_id，不以新观察替换旧引用。安全候选与个人 AX 行分别进入 candidates/elements，失败保留 action_state 与 observation_state；未知动作不能被纯文本兜底为成功。browser_page 绑定完整 [browser-automation](../../../skills/browser-automation/SKILL.md)，其 references/scripts 按需读取；真实 V8 多页/过滤和隔离浏览器见 [test_browser_program_results](../../../tests/test_browser_program_results.py)。

个人模式在托管 cursor 分支前委托 backend，续读保留原 snapshot/elements/read_text view、session 和 epoch。snapshot 提供 AX 结构，elements 提供控件，read_text 提供可读文字；screenshot/visual 直接采像素，不产生新 AX refs，hybrid 可附图。

[browser_artifacts.py](../handlers/web_browser_runtime/browser_artifacts.py) 为托管 screenshot 分配并登记 PNG，失败清理临时输出；登记 `send_to_user=False`，像素加载失败与文件生成分别说明。其他直接 model_image 可作为当次视觉证据。截图登记和下载入材料均不等于交付给人，实际发送沿[材料与交付](materials_and_delivery.md)。

<a id="search-readiness"></a>
## 搜索就绪与配置边界

[search_readiness.py](../handlers/web_browser_runtime/search_readiness.py) 的 `capability_status` 先消费选型错误；AnySearch 再经 `resolve_mcp_server_runtime_config` 分开读取有效连接与诊断。非法登记明确 invalid_config 且零 REST/MCP 派发；有效但禁用返回 disabled；缺登记或缺必要 MCP 入口保留 REST。DeepSeek 跳过 MCP 配置，直接 REST。配置归 [capabilities](../../capabilities/README.md)，MCP 传输归 [mcp](../../mcp/README.md)。

默认后台探测会真实调用搜索（`query=OpenAI,max_results=1`），不是仅检查字符串。并发查询按运行 profile 与连接指纹/REST endpoint 指纹共享在途探测；先返回 checking，不能写成 ready。默认成功缓存 30 分钟、失败 60 秒，构造器允许调整且有下限，缓存最多 32 项。公开 checking 的短 TTL 与 MCP 结果内的 cache_ttl_seconds 提示不取代实际缓存期限。

`_stable_configured_status` 保持已配置能力 offered/enabled，另以 status、healthy 和 reason 表达探测健康；因此 enabled 不证明网络可用。`_remember_probe_readiness` 比较探测开始时的缓存对象，迟到探测不能覆盖真实执行或另一探测的新证据。

<a id="search-transport"></a>
## 搜索执行与回退

[search_inputs.py](../handlers/web_browser_runtime/search_inputs.py) 规范化动作及参数；[search_execution.py](../handlers/web_browser_runtime/search_execution.py) 先恢复 cursor，再核当前配置与支持动作，构造请求、脱敏词并委托 [search_transport.py](../handlers/web_browser_runtime/search_transport.py)。调用与 readiness 使用同一选型；非法配置不被降级掩盖。

合法且启用、有入口的 MCP 优先；实际 MCP 工具错误或调用异常后，仅 search/batch_search 在同次执行回退 REST，并保留 providers_attempted/fallback_used。extract/get_sub_domains 的 MCP 失败返回原失败，不概括为所有动作都可回退。直接 REST 失败保留 SearchRestError 原因；retryable 分类不代表已重试。MCP 的 awaitable 桥接不另建业务客户端或授权状态。

<a id="search-evidence"></a>
## 搜索证据与续读

[search_payloads.py](../handlers/web_browser_runtime/search_payloads.py) 解包载荷，[search_results.py](../handlers/web_browser_runtime/search_results.py) 区分结构化条目、原始文档与明确空结果；[search_evidence.py](../handlers/web_browser_runtime/search_evidence.py) 保留来源、URL、日期字段和摘要。抓取时间不等于事实日期，日期字段仍需结合正文判断；coverage 的 unverified 提示不证明已经广泛覆盖。[search_feedback.py](../handlers/web_browser_runtime/search_feedback.py) 保留业务失败，不从结果文字猜测成功。

[search_redaction.py](../handlers/web_browser_runtime/search_redaction.py) 在展示和内容指纹前清理已知凭据值与敏感字段；不将私有连接字段当公开证据。[search_cursors.py](../handlers/web_browser_runtime/search_cursors.py) 签名绑定运行 profile/会话、原动作与参数、偏移和指纹。与浏览器冻结观察不同，搜索续读会重发原查询/提取并比较内容指纹；跨会话或损坏 cursor 拒绝，结果变化报告 content_changed/stale_cursor，不拼接不同版本证据。

[search_identity.py](../handlers/web_browser_runtime/search_identity.py) 统一解析运行 profile：普通渠道用当前 profile，QQ 按原 QQ_WEB_SEARCH_PROFILE_USER_ID/主人配置；conversation/context/current 显式采用当前值，非法值回 master。配置读取、redaction、cursor 与服务调用沿这份真实运行身份，不以显示名称另建授权域。

[search_document_paging.py](../handlers/web_browser_runtime/search_document_paging.py) 对原始 Markdown 或超长条目无损切页，[search_documents.py](../handlers/web_browser_runtime/search_documents.py) 处理提取正文和子域名结果，按首屏/续屏预算返回完整性与 continuation。它们整理提供商返回的文档，不新增一份材料登记台账。

<a id="validation"></a>
## 修改与验证

- 构造、URL/参数与输入保真：`tests.test_web_browser_boundaries`、`tests.test_browser_input_fidelity`、`tests.test_browser_extended_actions`；共享主人/任务页与个人台账：`tests.test_managed_browser_profiles`、`tests.test_personal_browser_tabs`。
- 冻结页和公开调用：`tests.test_browser_page_paged_snapshots` 的 lossless/never_retrigger 与 elements 用例逐页通过公开 schema、normalize/execute，断言原动作仅运行一次；`tests.test_personal_browser` 核原 view/session/epoch；`tests.test_browser_resource_loop` 核材料交接。
- 选型与默认后台探测：`tests.test_web_search_provider_contract` 覆盖未知配置零请求、捕获工厂、checking 去重及成功/失败缓存；`tests.test_mcp_search_and_tool_exposure` 覆盖实际坏登记零派发和缺入口 REST。
- 分页与回退：`tests.test_web_search_paged_results` 核原请求重发、内容变化拒绝、跨会话拒绝和提取无损；`tests.test_native_web_search_tooling`、`tests.test_anysearch_rest_client` 核真实契约。静态链接校验不代替这些行为测试；真实网页、设备和外部网络需单独验收。
