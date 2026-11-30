# 工具耗时日志分析器（analyze_tool_timings.py）

[工具批次调度](../companion_v01/tools/scheduling/batch.py)在每次工具调用返回后写一行 `tool_execution_timing` 日志。本脚本汇总这些记录，查看工具调用耗时、同批重叠和最慢调用。纯标准库实现，不需要新增依赖。

这里统计的是工具调用本身：调用返回后台任务 ID 后的实际任务耗时不包含在内，也没有模型服务商的等待时间。不能仅凭本报告把整轮剩余时间归因于模型。

## 快速使用

在这份工作区根目录执行：

```text
python scripts/analyze_tool_timings.py <日志文件> [<日志文件> ...]
```

参数：

| 参数 | 说明 |
| --- | --- |
| `--scope SCOPE_ID` | 只统计该 scope，可重复传入表示匹配任意一个；不传则统计全部 |
| `--top N` | 最慢调用列表条数，默认 5；设为 0 表示不输出该列表 |
| `--json` | 输出结构化 JSON，便于二次处理 |

示例：

```text
python scripts/analyze_tool_timings.py logs\akane.log
python scripts/analyze_tool_timings.py logs\akane.log --scope scope-A --top 10
python scripts/analyze_tool_timings.py logs\akane.log --json > timing.json
```

退出码：`0` 表示分析完成（即使文件里一条计时记录都没有），`2` 表示文件不存在、无法读取或参数非法。

## 报告内容

文本模式输出以下字段：

- `lines read`：读取的行数。
- `timing records`：带 `tool_execution_timing` 标记的行数；等于 `malformed`、`invalid`、`valid` 与 `excluded by scope filter` 之和。
- `valid calls`：字段完整、通过 scope 筛选的有效调用数。
- `malformed records`：标记后内容无法解析成 JSON 对象的记录数。
- `invalid records`：能解析但缺少必要字段（如 `tool_type` 为空、`duration_ms` 不是有限非负数）的记录数。
- `excluded by scope filter`：字段有效但被 `--scope` 排除的调用数。
- `peak concurrency`：峰值并发数，见下节。
- `By tool`：每种工具的调用数、总耗时、平均、最小、最大耗时。
- `Scopes seen (before filter)`：日志中出现过的 scope 及其调用数（筛选前统计，便于确认该用哪个 scope）。
- `Slowest N call(s)`：最慢的几条调用，含耗时、工具名、scope 与 call id。

## 峰值并发数

按时间重叠计算：把每次调用视为半开区间 `[started_at, finished_at)`，前一调用结束的时刻恰好是下一个调用开始时不算重叠。同一时刻先结算结束、再累计开始，取过程中的最大同时打开数。统计在 `--scope` 筛选之后进行。

因此：两个首尾相接的调用并发数为 1；三段互相重叠的调用并发数为 3；`started_at == finished_at` 的零长度调用不会与任何调用重叠。

`started_at` / `finished_at` 缺失或非数值的记录仍然计入有效调用和耗时统计，只是不参与并发计算。

## 边界行为

- 普通日志行、空行、与计时无关的文本一律跳过，不会进入报告。
- 标记后是坏 JSON、空内容或非对象（如 `[1, 2]`）时计入 `malformed records`，不影响同一文件里的其他记录。
- 文件末尾被截断的半条记录按坏记录处理，不抛异常。
- 空文件输出全零报告并正常退出。
- 报告只包含耗时的数值、工具名、scope 与 call id；**不会抄入命令正文、标准输出或其他日志内容**。

## 实现说明

- 逐行流式读取，不把整份原始日志载入内存；内存中只保留聚合用的计数、每种工具的统计、最慢 N 条（小顶堆，N 由 `--top` 决定）以及并发计算所需的 `(started_at, finished_at)` 区间。
- 接受多个日志文件，按传入顺序依次流式读取。
- 只读取文件，不修改任何输入。
