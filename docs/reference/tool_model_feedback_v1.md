# 模型工具与反馈用法

本文说明工具治理后的当前接口；实现入口见 [工具地图](../../companion_v01/tools/README.md)，2026-10-20当时的验收和未做范围见 [历史执行单](../archive/project_tool_usability_202610/tool_usability_governance_execution_plan_v1.md)，不作当前全矩阵或生产验收声明。

## 按对象选择工具

| 需求 | 工具 |
| --- | --- |
| 列出材料存储中的目录 | `list_material_directory`，路径来自 `workspace:/` 材料库 |
| 读取或登记材料 | `read_material_files`、`register_material_files` |
| 将图片送入模型视觉输入 | `load_images` |
| 项目源码列目录、查找、按行读取 | `project_inspect` |
| 创建或替换整个源码文件 | `write_file` |
| 按字面替换修改单个源码文件 | `edit`（默认唯一匹配，`replace_all` 可选） |
| 按上下文修改、新建、删除或移动源码 | `apply_patch` |
| 执行命令、读取结果、写 stdin、取消 | `run_command`、`read_task_output`、`write_command_input`、`cancel_task` |

原名称和字段只在输入/恢复边界兼容。当前公开目录只发布当前接口；已经冻结的历史、声明和原生配对 ID 保留。

## 长结果如何读取

默认命令视图为首尾 `head_tail`；它方便先看到启动和最后输出，不判断哪一段包含业务结论。模型可按需要选择：

```json
{"task_ref":"cmd1","output_view":"tail","line_count":30}
{"task_ref":"cmd1","output_view":"range","start_line":120,"line_count":40}
{"task_ref":"cmd1","output_view":"search","query":"FAILED","context_lines":2}
{"task_ref":"cmd1","cursor":"page1","output_view":"since"}
```

输出包括实际任务状态、退出码、显示行范围、扫描/显示是否完整、长行片段及可执行回读调用。普通工具后台任务也能用 `task1` 查询，明确标记来源是 `tool_result`；命令日志来源是 `command_log`。任务运行期间 cursor 可以继续前进，终态也允许读取剩余正文。

原文保留在原任务/日志 owner 中。标准页面优先完整行或完整列表条目，超长单行明确给出片段和续读位置；不会为了给模型一句结论而再调用模型，也不将退出码自动解释成“测试全部通过”。

`cmd1/task1/page1` 是同库持久映射。作用域包括会话、角色、渠道及真实执行成员/工作 Agent；重开后不重排，不把别人的引用当成当前任务。

## 源码定位与版本

```json
{"action":"search","query":"handle_message","file_glob":"*.py","match_mode":"literal","result_mode":"files"}
{"action":"search","query":"handle_message","file_glob":"*.py","result_mode":"lines","context_lines":2}
{"action":"read","path":"src/app.py","start_line":120,"line_count":50}
```

`result_mode=count` 返回每个文件中匹配的行数。返回正文带实际行号，搜索还带列号；扫描达到预算或预览截短会明确说明。搜索默认不读取隐藏文件、不递归标准依赖/缓存/构建目录，不应用 `.gitignore`；结果注明 `python_literal` 或 `python_regex`。

`file_glob` 与列表的 `pattern` 使用路径 glob：`*.py` 按 basename 覆盖任意深度，`src/*.py` 仅覆盖 src 直接子文件，`src/**/*.py` 同时包含 src 的直接与深层子文件。搜索必须给 query，读取必须给 path；line_count/start_line 仅适用于读取。不适用字段会返回具体诊断。

项目页面按 UTF-8 字节控制容量，普通结果保留完整行/条目；超长单行和超大上下文条目明确给片段及连续位置。64 KiB 上限计入页头和续读选择参数。complete 仅表示请求行范围读完；reached_eof 才表示到了文件尾。范围外仍有行时返回可选 next_range_call，与本范围的 cursor 续读区分；两种后续调用都绑定原项目或实际 cwd。

读到的版本如 `rev1` 可用于后续写入：

```json
{"path":"src/app.py","content":"完整新内容","expected_revision":"rev1"}
{"patch":"*** Begin Patch\n*** Update File: src/app.py\n@@\n-old\n+new\n*** End Patch","expected_files":{"src/app.py":"rev1"}}
```

这里的内容和编号为用法示意。SHA256 是文件内容指纹；系统把 rev 引用还原为实际路径和哈希，再用原版本前置条件校验，文件发生变化就拒绝覆盖。回执给出实际修改的旧/新起始行及行数；超大或二进制来源明确标记范围不可用。不会因为写文件成功而自动声称测试已通过，也不默认运行测试。

补丁在预检成功后提交；提交失败时尝试回滚。若返回 rollback_failed，先检查 failed_paths 指定的文件，按实际状态恢复或重试。

## 压缩卡片

新工具记录的紧凑卡片含 `memory_ref`、配对记录的 `related_ref`、工具名、实际状态、时间、已有保留锚点、精确原文预览和回读方式，例如：

```json
{"memory_id":"mem2","view":"content","detail":"full"}
```

mem 引用按实际记忆 namespace 解析，继续经过原记忆权限检查。原 source ID、调用 ID 与旧冻结记录保持；卡片不提取“失败项”“测试结论”等无法由宿主可靠判断的语义。没有返回正文也只记为“没有可展示内容”，不补成执行成功。

## 搜索候选与历史微基准

2026-10-20的[阶段审计](../archive/project_tool_usability_202610/tool_usability_governance_audit_v1.md)曾在80文件、约14 MB样本比较rg 15.2.0预筛选原型与原搜索，观察到额外启动开销，彼时未接入；这不是当前机制或通用性能结论。

当前[源码搜索专题](../../companion_v01/project_workspaces/docs/source_operations.md#search)允许区分大小写的literal查询从PATH发现rg，只用它筛候选；最终UTF-8、二进制分类、逻辑行列与匹配仍由Python判定，regex或ignorecase继续原引擎。`search_backend`和`candidate_backend`分别报告匹配与候选路径；缺rg或启动/输出失败按明确原因回退，不把失败当作完整无命中。工具不会为此自动安装rg。需要专门的仓库级查询时可用`run_command`调用环境中已有rg，但自行选择的过滤语义不等于`project_inspect`契约，也不替代其作用域和权限。
