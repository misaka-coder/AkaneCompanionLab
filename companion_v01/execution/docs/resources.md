# 执行资源交接

进程运行归 [provider](process_and_output.md)，材料台账/授权/句柄归 [materials](../../materials/README.md)。资源桥只维护每次运行的目录与声明，不创建第二套材料库。

## 暂存与授权

[resources/bridge](../resources/bridge.py) 的 `_admit_run` 用绑定 map + pending 集合预留 ID，暂存和项目快照共享准入；慢文件 I/O 不持该 map 锁，失败在 finally 释放 reservation。拒绝重复 run 不清理先行请求的目录。

[contracts](../resources/contracts.py) 区分 `ExecutionRunOwner` 与 `ExecutionResourceScope`：QQ 共用会话中的命令控制仍归发起成员，而输入/生成文件留在共享会话材料作用域；混用会导致本轮返回的 gen 句柄无法交付。登记和结算检查原 run owner；材料读取另使用 profile/session。

[staging.stage_inputs](../resources/staging.py) 先规范化路径和 glob，再建独占 `.akane_exec_runs/<run_id>` 并复制声明输入：

- handle 必须由当前材料服务精确解析并回报同一 handle，`latest` 等别名不用于已审批的输入；目标是安全相对文件路径，拒绝绝对/盘符/UNC、`..`、冒号路径段、等价重复目标及越界符号链接。
- 默认上限为 8 输入、32 输出；单文件 256 MiB、总量 1 GiB，输入/输出分别计量。空输入、丢失/不可读文件和超预算均结构化失败；已建临时目录按本桥安全清理规则回收。
- 预存运行目录不收养也不删除；暂存根或目标链接导致 escape 时拒绝。声明输出也必须是安全相对 glob。

已有 cwd 的输出通过 [run handler](../../tools/handlers/execution_runtime/run.py) 先交 provider 解析 alias，再由 [项目服务](../../project_workspaces/README.md) 授权 output_directory，最后 `bind_workspace_outputs` 绑定真实目录；资源桥不因路径可解析就授予登记权。`input_resources` 走独占临时目录；默认项目、alias:project/子目录和授权绝对目录走项目路径。

持久目录绑定设置 `cleanup_workspace=False`，执行前按声明 glob 保存 `(size, mtime_ns, ctime_ns)` 基线，登记只选新增/变化文件。项目删除/快照失败报告错误并释放 reservation，不删除项目；执行目录权限与材料读取权限分别核验。测试：[resource boundaries](../../../tests/test_execution_resource_boundaries.py)、[output handoff](../../../tests/test_execution_output_handoff.py)。

## 登记与清理

[receipts._settle_resources](../../tools/handlers/execution_runtime/receipts.py) 仅在权威 `completed` 时调用 [register_outputs](../resources/registration.py)。failed/timed_out/cancelled 或已确认初始不可用走 `finalize_without_outputs`；查询 unavailable/unknown、终止未确认保留绑定和文件，等待后续事实，不把“暂时查不到”当成进程已结束。

登记锁覆盖每 run 的幂等判定与生成文件服务序号分配，防止并发只读查询为同一产物重复铸造句柄。扫描去重/排序并检查文件个数、总字节、路径仍在运行根、无路径替换、非空文件和基线变化；文件不存在、超限或格式不可登记都保留失败原因。

`_register_one_output` 调 [GeneratedFileService](../../materials/generated/service.py) 的 `register_workspace_artifact` 取得真实句柄/哈希；无扩展名返回不可登记。部分成功保留已经登记的句柄并返回 `registration_failed`，重复查询重放相同结果而非重试副作用。成功/失败结算和无 output_globs 都标 finalized；清理只作用于桥自建的、符合 run ID 且 resolve 未改向的临时子目录，项目目录永不随运行清理。

旧 finalized 绑定超过一小时可裁剪；未确认的旧运行保留，避免仍在运行的文件被 TTL 清掉。运行完成、文件登记和渠道发送分别判断：登记并不自动发送，材料送达需真实渠道回执。测试：[resources](../../../tests/test_execution_resources.py)、[resource boundaries](../../../tests/test_execution_resource_boundaries.py)、[workspace handoff](../../../tests/test_workspace_artifact_handoff.py)。
