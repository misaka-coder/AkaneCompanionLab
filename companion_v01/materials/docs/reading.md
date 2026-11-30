# 来源绑定、分页与文档读取

[模块地图](../README.md)给出接入、登记和读取的交接；[工作区专题](workspace.md)负责路径与目录。附件、产物、工作区和插件文档表示各有调用协议、预算及失败状态，共用解析能力不改变这些边界。

## 读取入口与状态归属

| 入口 | 实现与状态 | 返回事实 |
|---|---|---|
| 附件分段 | [attachment_sections](../reading/attachment_sections.py)、[attachment_paging](../reading/attachment_paging.py) 组合进 AttachmentInboxService；唯一 `_section_cache` | 指定材料/区段的正文或明确不可用；分页区分提取窗口结束与完整读取 |
| 工作区内容 | [workspace](../reading/workspace.py)、[workspace_documents](../reading/workspace_documents.py)、[workspace_paging](../reading/workspace_paging.py) 组合进 WorkspaceFileService；唯一 `_read_cache` | 授权文件的文本/文档窗口或 ZIP 清单；不是附件摘要读取 |
| 生成文件 | [generated](../reading/generated.py) 组合进 GeneratedFileService | summary 元数据、content/head/tail、ZIP 列表/指定成员；不修改、发送或删除 |
| 接入预览 | [document_previews](../reading/document_previews.py) 组合进 AttachmentIngestService | DOCX/XLSX/PDF 的已有材料卡信息；缺依赖/不支持/缺文本层保留实际原因 |
| 插件文档表示 | [document_process](../reading/document_process.py) 由插件资源端口启动 | 私有结构化 JSON、limitations 或安全失败；不是以上入口的统一解析服务 |

附件/生成文件入口使用 `private_asset_scope`，私人账户映射归[conversation/private](../../conversation/private/README.md)。工作区分页 owner/session 由调用方传入并绑定游标；跨身份不得沿用快照或把材料摘要当原文件权限。工具层 [attachments](../../tools/handlers/attachments.py) 和 [generated_media](../../tools/handlers/generated_media.py)负责续读参数、结果封装及事件。

## 附件选择与原始内容

`_prepare_section_request` 先按当前账户、会话、target/kind 解析记录，歧义返回候选而不任选；成功只触碰 last_used/updated 时间。分段正文不默认写入长期记忆。

- `_extract_section_result` 优先读经 inbox storage 定位的原文件。原始返回有正文，或明确 `section_empty/section_out_of_range/source_text_unavailable` 时直接保留该事实，不拿预览伪装指定深层行/页。
- 原文件不可用/不支持等情况下才沿 detail 的 sheets、tables、text/content_preview 回退，保留 source、truncated、reason/error_type。表格回退明确为 preview；文本预览沿记录的 `preview_is_truncated`。有记录不等于有原文，无文本层不等于 OCR 已完成。
- [section_selection](../reading/section_selection.py)持有行范围、段落/表格序号、sheet/page 选择；[section_content](../reading/section_content.py) 的 `SectionContent` 携带正文与来源/截断/不可用原因，而不是把失败说明塞进正文。
- [attachment_text](../reading/attachment_text.py)按流读取前缀、显式深层行或 CSV 记录；CSV 内嵌换行仍按记录计数。编码兼容与半个 UTF-8 字符预算须保留，显式范围不受默认预览行数替代。
- [attachment_documents](../reading/attachment_documents.py)读取 Word 段落/指定表格、Excel sheet/行与 PDF 页。命名 sheet 优先于名字中的数字；默认 Excel 预览与 PDF 前五页须报告截断，显式范围与全文按真实选择读取。越界不退到最后一页；PDF 没有可提取文本返回 source_text_unavailable。Excel reader 在 finally 关闭。

## 附件快照与真实截断

[attachment_cache](../reading/attachment_cache.py)按 profile/session/attachment/section 存快照，默认 8 项、8M 字符、300 秒，RLock 保护 LRU/过期和总字符数，正文与 source stamp 不进入 repr。清理材料可按 attachment 丢弃全部 section；缓存仅省解析，不授予继续读取已移除材料的权限。

每次 `read_section_page` 重新解析目标并校验来源：stamp 包含 storage/status/detail 及原文件路径、全量流式字节哈希，排除仅 touch 的时间。提取前后再比一次；相同大小且恢复 mtime 的改字节也会失效。来源变化/原文件不可读取/预期内容指纹不符分别给出真实失败，不继续输出旧缓存。

提取上限来自 [inbox/contracts](../inbox/contracts.py) 的 `SECTION_EXTRACTION_CHAR_LIMIT`（4M），多探测一个字符证明真实截断；`slice_page` 只分页当前提取文本。`window_done` 不是 complete：complete 需窗口结束且 `source_truncated=False`；截断窗口可无 continuation 但仍 incomplete。缓存淘汰/进程重启可重提取并校验同一内容指纹，不靠持久缓存维持游标。

## 工作区来源快照

[workspace_source](../reading/workspace_source.py)按 profile/session/URI/max_read_bytes 隔离提取缓存，复用前总要 `_workspace_source_stamp`：`to_uri` 校验根内路径，检查大小并流式哈希，读取前后比较 size/mtime_ns/ctime_ns/inode，再校验路径。提取前后 stamp 不同、删除、超字节限或验证异常均丢弃缓存并保留 stale_cursor/source_missing/too_large/read_failed；不能回退旧正文。

[workspace_cache](../reading/workspace_cache.py)默认同样是 8 项、8M 字符、300 秒的 RLock/LRU 快照；快照超缓存容量仍可读，只是不留缓存。缓存保存提取文本、内容指纹、source kind 与 extraction_capped；不是文件授权快照。

工作区内容游标先验证 `read_material_files` owner/session 再碰文件，内部携带目标顺序、文件索引、偏移、文本指纹和累计 capped 标记。续页使用内嵌目标而不是冲突的新 targets；旧缺可选 `c` 字段游标仍可续读。每页按当前文件核验，文本变化/缩短拒绝旧偏移，多文件剩余预算不足时停在完整页边界。

[workspace](../reading/workspace.py)区分有界预览与分页：纯文本分页在 max_read_bytes 内读全后分页（默认文件预算 64MiB）；文档和 ZIP 清单受 `DOCUMENT_EXTRACTION_CHAR_LIMIT` 窗口限制。[workspace_documents.render_window](../reading/workspace_documents.py)多探测一字符区分刚好到界与真截断。缺库、无 PDF 文本层、未知二进制均保留不可读状态；工作簿读完/异常关闭。完整行页、首续页预算归[paged_reading](../../docs/shared_primitives.md#paging)；累计 extraction_capped 跨文件保留，不能把读完窗口说成读完源文件。

## 生成文件检查

`inspect_generated_file` 在既有 owner scope 定位后，summary 可在本体缺失时读取记录；其余 section 必须存在真实文件。读失败返回 `generated_file_read_failed`，不是成功正文，不暴露解析异常的路径/内容。当前 max_chars 规范化为 500–40000，正文和展示通知分开，分页偏移只计源字符。

- 普通文本与 ZIP 文本成员用有界前缀读取；文档迭代支持精确预算探针，tail 到真实末尾而不是前缀的末尾。工作簿/PDF 输入资源随 reader 退出关闭。
- PNG 只读取本地排版图卡的 Description 元数据，不声称看过任意图片像素或完成 OCR。
- ZIP `manifest` 映射 manifest.json，默认优先 manifest/README，否则文件清单；清单现限制前400项并提示剩余。成员精确名优先，模糊匹配必须唯一；缺失、歧义、损坏 ZIP 是失败。读取成员不解包写磁盘；二进制成员只返回类型/大小说明。
- 工具层组织 content 的续读：`gf` 游标先绑定 owner/session，再按内嵌 target/section/offset 重读；当前来源指纹是文件 size/mtime_ns，变化返回 stale_cursor，读取窗口随 offset 加本页预算推进。它不是附件 section cache 或工作区字节哈希协议，不能宣称能发现恢复相同元数据的改字节。

## 插件解析进程

[GeneratedFileResourceProvider._document](../../plugins/host_services/resources.py)通过 PluginProcessRunner 启动 document_process，独立 JSON 输出路径由本次调用拥有，60秒超时属于该端口。只接受退出码成功、精确 `{ok: true}` 回执且输出文件存在；失败原因限定 MATERIAL_REASONS，未知错误统一安全原因。取消/失败先 drain runner.aclose 再清理输出，避免晚到子进程重新发布。

`read_document_material` 提取全部可提取块或失败，不用 preview 替代：当前源文件上限50M字节、归档最多10000项/解压声明100M字节、字符/JSON/单元格预算分别由 MAX_CHARACTERS/MAX_JSON_BYTES/MAX_CELLS 控制。重复归档名、加密、不支持编码/格式、缺依赖、内容超限返回专门失败。成功表示 schema 为 akane.document-material.v1，`complete` 取决于真实 limitations；可交付的私有表示不等于用户已收到文件。

## 验证入口

- [test_attachment_section_paging](../../../tests/test_attachment_section_paging.py)：深层范围、同元数据改字节、清理/删除、跨会话、提取竞态、4M恰好/超界、无文本层。
- [test_workspace_read_snapshots](../../../tests/test_workspace_read_snapshots.py)、[test_workspace_paged_reading](../../../tests/test_workspace_paged_reading.py)：外来游标开文件前拒绝、缓存过期/淘汰/重启、同元数据改字节、源验证失败无旧正文、旧游标与跨文件截断。
- [test_generated_file_delivery_boundaries](../../../tests/test_generated_file_delivery_boundaries.py)：ZIP缺失/歧义、缺parser、真实tail、精确提取边界、资源关闭；[test_plugin_resources](../../../tests/test_plugin_resources.py)覆盖插件资源端口。
