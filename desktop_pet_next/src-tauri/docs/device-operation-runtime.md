# 设备操作回执与阻塞调用关系

- [文件] [device_operation_ledger.rs](../src/device_operation_ledger.rs)、[desktop_connection/execution.rs](../src/desktop_connection/execution.rs)。
- [核对] 2026-11-07；说明当前实现。
- [覆盖] 两个控制工具的设备 epoch 回执生命周期，以及截图、上下文、进程、音量的同步工作卸载。媒体命令、OS 浏览器打开器的内部实现不在本卡覆盖范围。

## 职责与入口

- [职责] `DeviceOperationLedger` 保留仍可能重试的操作，不使用 FIFO 淘汰副作用回执。
- [入口] `reserve` 在调用方的互斥锁内检查 epoch、摘要和预算；`complete` 只更新原预留。
- [职责] `execute_native_once` 把同步原生调用移出设备独立进程的 current-thread Tokio runtime。

## 文件内关系

### R01

- [调用] `execution.rs::execute_satellite_invocation_once` 调用 `execute_native_once`，其 blocking worker 调用 `execute_native`；用途：在线程池上完成同步原生操作。
- [条件] 仅截图、前台上下文、进程枚举/终止和音量五个工具分支。
- [细节] worker 内的 `NATIVE_EXECUTION` 串行锁覆盖台账查重、原生调用与终态保存，避免新增 await 让并发同 ID 重放；不持有台账锁进行慢 OS 调用。原生闭包 panic 保留 `execution_unknown`，不把未知副作用变成可重试失败。
- [依据] [execution.rs](../src/desktop_connection/execution.rs)：`execute_satellite_invocation_once`、`execute_native_once`、`execute_native`。

## 跨文件关系

### R02

- [调用] `desktop_connection/execution.rs::execute_satellite_invocation_once` 调用 `computer_use::execute` 或 `personal_browser::execute`；用途：把两个控制工具提前分派给各自执行器。
- [细节] 这两个分支已有 blocking worker，不经过传输层 `SatelliteInvocationLedger`。传输层是另一个 512 条 FIFO 台账，不提供控制工具的 epoch 回收。
- [依据] [execution.rs](../src/desktop_connection/execution.rs)：`execute_satellite_invocation_once`；[ledger.rs](../src/desktop_connection/ledger.rs)：`SatelliteInvocationLedger::insert`。

### R03

- [调用] 两个工具的 `session.rs::execute` 调用 `DeviceOperationLedger::reserve` 和 `complete`；用途：原子预留 executing、读取原回执、保存终态。
- [细节] 每个工具独立保留当前 epoch 至多 2048 项。满额先读取已有同 ID/摘要回执，新操作失败并提示重新连接设备。执行中、未知效果和失败回执均保留，不根据 `ok=false` 猜测可重放。
- [依据] [computer_use/session.rs](../src/computer_use/session.rs)：`execute`；[personal_browser/session.rs](../src/personal_browser/session.rs)：`execute`。

### R04

- [调用] `DeviceOperationLedger::reserve` 调用 `control_lease::epoch_valid`；用途：锁内复查请求 epoch，并确认旧 epoch 已退休后才回收。
- [细节] 新设备连接握手通过 `begin_connection` 替换活动 epoch。旧 epoch 请求失败，不能把新台账切回旧代；`complete` 不重新插入已退休项。Chrome 断开/重连和用户输入活动变化不是设备 epoch 退休。
- [依据] [device_operation_ledger.rs](../src/device_operation_ledger.rs)：`reserve`、`complete`；[control_lease.rs](../src/control_lease.rs)：`begin_connection`、`epoch_valid`。

### R05

- [调用] `personal_browser/session.rs::execute` 调用 `tabs::receipt_status`；用途：按原 scope/epoch/session/request_key/generation 读取新标签回执，不启动适配器。
- [细节] 原终态查询也走只读捷径，满额仍可查回执。PCUse 的 `status(operation_id)` 同样不消耗新操作预算。
- [依据] [personal_browser/tabs.rs](../src/personal_browser/tabs.rs)：`receipt_status`；[computer_use/session.rs](../src/computer_use/session.rs)：`execute`。

## 修改联动

### R06

- [联动] 修改 `control_lease` 的设备 epoch 有效性规则时，核对 `DeviceOperationLedger::reserve` 的退休判定；原因：回收后不得接受旧请求重新产生副作用。
- [依据] R03、R04；[device_operation_ledger.rs](../src/device_operation_ledger.rs)：`device_operation_ledger_retains_live_receipts_and_recovers_on_new_epoch`。

## 约束与验证

- [约束] **同 epoch 的 2048 容量限制仍保留**。这不是无限运行或 FIFO 淘汰方案；设备 Satellite 重新握手取得新 epoch 后才释放旧预算。已有回执在切换前仍可查，切换后旧 epoch 请求失败。
  - [依据] [device_operation_ledger.rs](../src/device_operation_ledger.rs)：`reserve`。
- [验证] `cargo test operation_ -- --test-threads=1`：共享台账迟到完成/未知回执，以及两个真实工具入口的满额重试、状态查询、旧 epoch 拒绝与新 epoch 恢复。
- [验证] `cargo test native_worker -- --test-threads=1`：current-thread 定时器不中断、并发同 ID 一次执行、panic 保留 unknown 且后续 worker 可用。只注入闭包，不执行真实原生操作。
- [验证] `cargo test personal_browser -- --test-threads=1`、`cargo test control_lease -- --test-threads=1`：隔离 JSON-RPC 与授权/交接边界；真实 Chrome 测试保持 ignored。
- [待核对] 真机 Chrome、桌面输入、音量和进程终止需部署后验收；这些隔离测试不证明真实设备效果。
