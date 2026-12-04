# 源码搜索、补丁提交与只读差异

返回[项目工作区地图](../README.md)。路径和身份由服务共用的 paths/scopes 解释；本专题覆盖 [inspection.py](../inspection.py)、[search_candidates.py](../search_candidates.py)、[writing.py](../writing.py)、[patching.py](../patching.py) 的非显然约束。

2026-10-20的[跨项目工具对照](../../../docs/archive/agent_tool_source_research/tool_prompt_source_comparison_20261020.md)与[DSH补充](../../../docs/archive/agent_tool_source_research/dsh_tool_prompt_source_review_20261020.md)保留当时基线、探针和候选建议；glob、字节页、参数诊断与回滚的当前契约以本专题及对应handler为准，不能由旧研究直接推定仍有缺口或全部建议已实施。外部源码未在本轮运行或联网复验。

[10-31补丁匹配调整](../../../docs/archive/project_tool_usability_202610/dsh_patch_alignment_20261031.md)另有较新固定快照与当时确定性对照；23次旧轨迹重放及125项历史成绩不等真实模型拒绝率或当前生产验收，不能与10-20字面编辑观察混为同一机制。

[同日轨迹核查](../../../docs/archive/project_tool_usability_202610/tool_trace_usability_review_20261031.md)保留16次失败、13份真实相似区域与终态日志回读观察；相似建议不是自动修复，早期唯一匹配规则不覆盖后继四级匹配。中途汇报投影修正和当时177项检查不等当前模型不再出错或生产已部署。

<a id="search"></a>
## 搜索、候选与分页

- list/search 共用 glob：无分隔符按 basename 任意深度匹配；带分隔符相对项目根，`*` 不跨目录，整段 `**` 可匹配零层或多层；接受 Windows 分隔符，保持大小写敏感。搜索跳过标准依赖/缓存/构建目录，hidden 由参数决定，不应用 `.gitignore`。
- list/read/search 返回实际源码结果及指纹；handler 负责动作字段校验、模型分页和 revision。搜索的 lines/files/count、相邻行和长行 preview 均保留位置语义。同文件重叠上下文在分页前按源行共享，不按相同文字删除不同位置命中；投影版本变化使旧游标明确失效。交接见[工具 handler](../../tools/handlers/project_workspace.py)。
- 目录枚举、scandir 迭代、排序取键、候选筛选及逐行判定共用截止时间；没有文件的目录树也受预算约束。预算/编码/二进制/文件变化有明确诊断，不能把扫描中止当成完整无命中。
- 遍历按当前祖先链 `(st_dev, st_ino)`（缺 inode 时真实路径）剪除回环，不全局去重；正常内外部 junction 及同目标不同别名各保留逻辑路径。回环和目录读取失败分别计 `skipped_directory_cycles/skipped_traversal_errors`，令 `scan_complete=False`。
- `cancel_requested` 在预算检查点最多每 50ms 查询一次；取消抛 `search_cancelled`，handler 映射工具取消。取消源异常原样传播；这是协作式检查，不能中断阻塞的文件系统 syscall。scandir 与子进程资源均有释放路径。

### 可选 rg 只筛候选

区分大小写的 literal 查询可从 PATH 发现 rg；regex/ignorecase 使用 Python regex 语义。rg 用原始字节查询加非 ASCII/控制字节表达式筛选，只有可证明无命中的 ASCII 文件才能省去 Python 读取；其他文件仍由 Python 作 UTF-8、binary、逻辑行和列号判定。`search_backend` 表示最终匹配引擎，`candidate_backend` 表示实际候选路径，两者不可混同。

独立临时 manifest 精确列出选定文件及祖先，转义 glob/ignore 元字符；`--no-config --no-ignore` 隔离环境配置与用户 ignore，显式白名单仍生效，NUL 分隔输出。无法表示的文件名明确降级。root 以下 symlink、reparse/junction 或元数据失败的目录及后代留给 Python，root 本身作为 rg cwd；混合路径仍可能显示 candidate_backend=rg。

缺 rg、启动/输出/退出失败返回非空 fallback reason 并用 Python；退出码 1 仅表示无候选。超时抛 `search_timeout`。rg 等待按 50ms 切片复用取消检查，取消/异常后 finally 终止并回收进程、清理 manifest；不把回调异常吞成候选无命中，不修改项目或安装工具。

<a id="mutation"></a>
## 版本、预检和提交

单文件 write 在同一服务锁内检查模式、现有字节与预期 SHA-256，再以临时文件 flush/fsync/replace 更新。工具 revision 是长哈希的短引用，handler 先校验来源/会话/路径绑定；服务仍验证真实哈希。`base_hash_mismatch` 返回冲突 `path`、`actual_sha256`（以及不同 `expected_files` 键名时的 `guard_path`）和存在时绑定原操作定位（`workspace_id` 或已授权 `cwd`）的 `suggested_read`（不含臆造 `revision`），冲突应重读当前源码及 revision 后重新生成变更。

多文件 patch 在同一 `RLock` 内先解析全部目标、版本和 hunk，全部准备完成才提交；预检拒绝不改文件。`expected_files` 的键与目标碰撞检查都使用真实宿主 Path 身份，Windows 大小写、斜杠、`./` 别名不能绕过 guard。相同身份冲突 hash 返回 `expected_file_conflict`，未消费的 guard 返回 `expected_file_not_in_patch`。rename 的源 guard 和兼容目的路径 guard 均验证原源字节；同时传入不能互相遮挡，handler 的 revision 路径绑定仍适用。

提交是逐文件原子替换加补偿回滚，外部进程可能看到中间态，不是目录级事务。提交失败按保存字节恢复，回滚失败保留 `rollback_failed`、`original_reason` 和 `failed_paths`；应核对这些路径后再操作，不能把失败回执当作全部恢复。

### 补丁匹配与字节约定

- 使用 Begin/End Patch 和每文件一个 Add/Update/Delete 段；新增文件每行 `+`。首个 hunk 可省 `@@`，裸空行是空白 context；锚点 `@@ ` 只移除一个语法空格。普通 Update 至少一处增删，Move to 可只改路径。
- hunk 按原文顺序推进；纯上下文段可定位后续纯新增段，未定位的纯新增追加 EOF。`*** End of File` 限定文件尾，不能退回覆盖已处理区域。
- 匹配依次尝试精确、去尾空白、去两端空白、常见 Unicode 标点归一；每一级搜完整个当前范围再放宽，重复内容取游标后首个匹配。需要后面的同文位置时增加锚点/上下文。
- 容错只用于定位：未改 context 保留实际源码，新增行按补丁正文写入。`hunk_not_applicable` 失败优先在 `search_start` 范围内筛选匹配与近似回退（无强匹配时才跨边界召回并标记 `before_search_start`），返回至多 2 处真实相似源码（各最多 12 行/每行 160 字符）；长块（超过 12 行）会在首处真实分歧附近截取有界窗口，`first_mismatch` 标出 1-based `expected_line`/`actual_line` 与分歧列居中的有界预览。`substring_candidates` 优先范围后命中并在长行匹配处居中截取，`suggested_read` 提供绑定原操作定位（`workspace_id` 或已授权 `cwd`）的有界 `project_inspect(action="read", ...)` 参数；多 hunk/多文件仍保持原子预检，存在未检后续块或文件时标注 `remaining_hunks_unchecked`/`remaining_files_unchecked`。相似建议不自动替代词句或提交。
- 更新继承非空原文 EOF 有无终止符约定，空源使用补丁正文换行、空结果为空。逻辑行之间必须保留分隔，显式新增空末行也不能被吞掉（如 `tail` 加一条空记录得到 `tail\n`）。未改 context 的终止符保持原样，新增/补齐分隔在源含 CRLF 时用 CRLF，否则 LF。
- BOM 是 UTF-8 字面字符；纯重命名保留字节。需要主动更改 EOF 约定时使用受 revision 保护的完整 write。

<a id="observations"></a>
## 提交后的只读差异

`_observe_file_change` 仅在成功提交后且存在观察接收方时，从已持有的前后字节产生 file_change；不重读磁盘，不向模型工具结果追加差异。准备/提交/回滚失败不发布成功事件，观察失败不改变已提交结果，也不构成重试写入的理由。

Jobs 观察保留真实源码行号；非 UTF-8、超过 1 MiB、`.env` 配置只发布省略原因。可统计的文本另发完整的单次增删行数，不从预览猜测；差异正文最多 128Ki 字符，列表预览 2500 字，其余走 content 分页。Shell 直接写文件不在此捕获。普通源码回执包含真实增删范围，二进制/大文件范围不可用时明示；材料登记与交付使用各自服务。

<a id="validation"></a>
## 验证入口

| 范围 | `tests.` 模块 |
| --- | --- |
| glob/参数反馈与上下文分页 | test_project_tool_feedback、test_project_search_context_noise |
| 可选 rg、manifest、UTF-8/binary 分类、失败降级与预算 | test_project_search_rg |
| junction 回环、双别名、目录失败、取消与资源释放 | test_project_search_traversal |
| 四级匹配、隐式 hunk/EOF、CRLF/BOM、guard 别名、revision 与多文件预检 | test_project_patch_correctness |
| 模式/数值拒绝、写入及回滚失败 | test_project_workspace、test_project_workspace_boundaries |
| 成功差异、失败无成功事件、敏感省略和观察错误 | test_workbench_feedback |
| 写文件与产物登记分界 | test_workspace_artifact_handoff |

可用 `python scripts/run_tests.py tests.test_project_patch_correctness` 按改动范围执行。真实 junction 测试使用临时目录并在 finally 清理链接，依赖宿主权限；测试的超时护栏不能替代生产环境的协作式取消边界。
