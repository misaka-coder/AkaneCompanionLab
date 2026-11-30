# 共享分页、观测与纯函数边界

[后端地图](../README.md)列出根文件入口。本篇描述跨模块共用原语；调用方继续负责身份权限、领域状态、错误形状和实际发送。

<a id="paging"></a>
## 长结果分页

[paged_reading.py](../paged_reading.py) 提供 `make_paged_cursor` / `parse_paged_cursor`、`slice_page` 与进度/失败反馈。`p1` 游标格式进入历史后须保持兼容，包含工具标签、绑定材料的 hash 标签及编码后的读取位置；不携带原正文、主机绝对路径或凭据。hash 是匹配标签而非授权签名，生产者必须提供 owner、来源与指纹并执行真实访问校验。错版本/工具/绑定或畸形 payload 解码返回 None，具体 owner mismatch、stale 等错误由调用方解释。

浏览器观察、附件章节、工作台文件/条目、生成文件、项目检查及搜索长文共用此原语。主要消费入口：[附件分页](../materials/reading/attachment_paging.py)、[工作台分页](../materials/reading/workspace_paging.py)、[条目分页](../materials/workspace/listing_paging.py)、[项目检查 handler](../tools/handlers/project_workspace.py)、[浏览器快照](../tools/handlers/web_browser_runtime/browser_snapshots.py)、[搜索游标](../tools/handlers/web_browser_runtime/search_cursors.py)。游标恢复原冻结来源；观察更新/内容变化的判定与重读选择留在生产者，不能拼一个游标取得新来源权限。

`slice_page` 偏移是 Python 字符索引，同时遵守字符与行预算；窗口有换行时优先完整行，不为填满比例丢掉短行。超长单行分段前进并保持 CRLF 配对，连续 next_offset 能无遗漏无重叠拼回正文。可选 `budget_bytes` 必须为至少 4 的整数，限制 UTF-8 字节且去掉不完整尾编码，实际 offset 仍是字符位置；省略保留字符分页。失败反馈明确本次续读未执行、既有内容只是此前观察，未返回部分仍未读取。

验证：[tool_followup_paging_contract](../../tests/test_tool_followup_paging_contract.py) 覆盖完整行、超长行、字节预算/Unicode/CRLF 与重建；[workspace_paged_reading](../../tests/test_workspace_paged_reading.py) 覆盖材料绑定。

<a id="cache"></a>
## 缓存使用量

[cache_usage.py](../cache_usage.py) 以 profile/session/character 的 hash 过滤会话；读取 UTC 日日志后按 UTC+8 日期过滤，并可按 instance_id 隔离。仅接受 QQ/QQ text 的 usage 记录；缺新 cache_usage 日文件时读旧 prompt audit 文件。旧请求模型名仅在 `(instance_id, prompt_cache_key)` 对应的记录路由唯一时补全，不按上游别名猜测。

只有 cache_read_reported 为 True、input 大于 0 且 cached 在合法范围内才计命中比例；未知记录独立计数，无有效输入 ratio 为 None，不用零命中冒充未知。QQ parser 解析日期，handler 调读取器，图卡按同一 UTC+8 绘制；实际发送仍归渠道。验证：[cache_usage_reporting](../../tests/test_cache_usage_reporting.py)。

<a id="timings"></a>
## 本地计时

[LocalTimings](../local_timings.py) 被回合准备、提示组装、QQ 入队转交及被动记忆写入复用。`mark` 累加相邻阶段，`measure` 在 finally 记录异常退出耗时；同名阶段相加。snapshot 的 total_ms 是实例创建至观察的总经过时间，不能直接归因到某个远端服务。timing_scope 散列身份，不保存请求正文或持久领域状态。验证入口：[turn_mainline_contract](../../tests/test_turn_mainline_contract.py)；此入口不等于计时器每个边界已有单测，改计时器时应另核验累计、异常退出与匿名 scope。

<a id="redaction"></a>
## 文本凭据屏蔽

[credential_redaction.py](../credential_redaction.py) 在原文本上收集已知字面量及 Bearer、具名 key/Authorization（含 Basic）、sk 前缀等模式的敏感区间，合并重叠后一次替换；短密钥不会损坏别的规则或替换标记。已知密钥不设最小长度，空值忽略。

该纯函数不读取配置、不截断、不承担 URL/MCP/结构化协议专属清理。[配置错误出口](../configuration/models/views.py) 保留 `<redacted>` 与 600 字上限，[runtime 错误出口](../model_runtime/redaction.py) 保留 `[redacted]` 与 1000 字/省略号规则，二者共用匹配而不是合并结果契约。验证：[credential_redaction](../../tests/test_credential_redaction.py)、[model_service_config](../../tests/test_model_service_config.py)、[qq_command_dispatch](../../tests/test_qq_command_dispatch.py)。

证据正文另用同文件的 `redact_evidence_credentials`：调用方传入实时配置视图，仅替换原 trace 契约内具名配置的真实凭据字面值（至少 8 字符、排除占位值）与 `Authorization: Bearer` 头；不根据自由文本里的 token/password/api_key 赋值猜密。adapter 模型正文、公开短说明与 ToolTrace 复用此纯函数，避免模型回执与历史回读口径漂移；程序消费者的原始业务值不在此改写，结构化字段及 MCP transport 清理仍归原边界。验证：`tests.test_adapter_evidence_redaction` 及 `test_memcore_integration` 的 tool_trace 用例。

<a id="text"></a>
## 文本、时间与估算

[text_utils.py](../text_utils.py) 提供 token 粗估、分词/语义标签、时间解析和聊天行格式。token 统计按中文字符与其他字符估算，不是供应商 usage；短文本缓存计数，大提示不入缓存。`hashed_embedding` 按维度复用散列 provider，不创建语义模型；[HashedEmbeddingProvider](../embeddings/providers/hashed.py) 反向复用 tokenize。基础 speaker 名来自现有 PERSONA，不重新加载整个角色包。

提醒时间优先相对间隔，再解析明确日期/钟点；模糊或明确已过去的日期可返回 None。只有钟点而无日期、且今天该钟点已过时可滚到明天；解析函数本身不登记提醒。验证：[text_utils](../../tests/test_text_utils.py)。

<a id="artifacts"></a>
## 安装产物来源审计

[distribution_artifacts.py](../distribution_artifacts.py) 的 `audit_distribution_artifact` 在 entry point.load 之前检查 distribution 名称/版本和 direct_url 元数据；缺失/异常元数据、editable 与源目录安装返回具体失败。没有 direct_url 的已安装 distribution 可通过；存在时检查对象/URL/dir_info 形状，不应把它说成完整供应链签名或代码安全验证。

[插件加载](../plugins/host/loading.py) 与[安装检查](../plugins/installation/storage.py) 复用此 gate。结果只保名称、版本、状态和原因，不返回原路径或 direct_url；通过不等于导入、启动或权限审批成功。验证：[plugin_host](../../tests/test_plugin_host.py) 中 wheel/archive、editable/无效元数据及失败前不加载 entry point 的用例。
