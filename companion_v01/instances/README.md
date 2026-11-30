# 实例身份与数据绑定开发地图

这里负责不可变实例上下文、物理数据根身份、目录归属与进程独占。[Host](../host/README.md) 选择和登记 Bot，[Bot 工厂](../bots/assembly.py) 先完成实例绑定，再装配使用这些目录的服务。

## 按问题找入口

| 要改什么 | 入口 | 交接 |
|---|---|---|
| 档案校验、启动默认选择或请求上下文 | [profiles.py](profiles.py)：`resolve_instance_context`、`parse_instance_manifest`、`instance_context_from_request` | 启动选择与请求读取边界见下文 |
| BotConfig 与实例上下文适配 | [profiles.py](profiles.py)：`instance_context_from_bot_config`、`bot_config_from_instance_context` | 配置类型归 [bots/profiles.py](../bots/profiles.py)，宿主档案归 [host/profiles.py](../host/profiles.py) |
| Bot 数据根、布局和可写路径归属 | [binding.py](binding.py)：`resolve_bot_data_root`、`bind_instance_runtime`、`require_instance_owned_path` | 工厂绑定成功后服务才打开数据库和可写配置 |
| 根占用、身份冲突、构造失败或释放 | [binding.py](binding.py)：`InstanceRuntimeLease`、`_acquire_exclusive_lock` | 同时核对 Bot 构造与停止边界 |

## 上下文与身份边界

`resolve_instance_context` 在启动选择为空时返回 `local-default` 上下文，source 为 `compatibility_default`；显式选择则读取数据根下 `instances/<id>/instance.toml`。档案 ID 必须匹配选择，路径解析须留在实例档案目录内；显式档案缺失或非法返回结构化错误。manifest 只承载安全标识、特性、渠道引用和插件选择，凭据由部署层解析，物理路径由绑定层负责。

两个只读适配在 BotConfig 与 InstanceContext 间投影组成声明：Bot → 实例使用 `bot_id` 作为 `instance_id`；实例 → Bot 使用该身份作为 `bot_id` 和 `memory_space_id`。实际 Bot 物理根由 `resolve_bot_data_root` 按 `host_data_root/bots/<memory_space_id>` 解析并验证目录归属；业务身份和记忆域路径分别来自对应字段。

请求入口 `instance_context_from_request` 只读取宿主已绑定的 `request.app.state.akane_instance_context`，缺失或类型错误返回 `instance_context_not_bound`，由宿主保证请求所属身份。启动默认选择与请求上下文读取是不同边界。

上下文 `source` 和 QQ 渠道选择由 [部署安全解析](../host/security/deployment.py) 的 `resolve_instance_deployment_security` 消费，决定默认模式及 Bot 渠道档案分支；修改适配时需核对该消费者。通用用户参数与模型服务配置归 [configuration](../configuration/README.md)。

## 物理绑定与锁生命周期

`bind_instance_runtime` 在服务打开数据库或根内可写配置前执行：

1. 命名实例要求显式数据根；所有布局路径解析后必须位于该根。`migration-incomplete.json` 存在时拒绝绑定。
2. `_acquire_exclusive_lock` 先通过模块内 `_ACTIVE_PROCESS_LOCKS` 与守护锁登记，再取得系统非阻塞锁（Windows 字节锁、POSIX flock）。同进程重复绑定和其他进程占用都返回冲突；获取失败关闭已打开的描述符并撤销登记。
3. 取得锁后 `_verify_or_create_binding` 校验 `instance-binding.json` 的 schema 和 instance_id。已有根的身份冲突会拒绝启动；首次绑定用临时文件、flush/fsync 和原子替换写入。身份校验失败释放锁、关闭描述符并撤销登记，成功返回持有 layout 的 lease。

lease 自己持有文件描述符、系统锁类型与释放状态。`InstanceRuntimeLease.release` 在对象守护锁内幂等执行，释放系统锁、关闭描述符并移除进程内登记；释放 lease 不改变根上已经绑定的身份。

[BotRuntimeFactory.create](../bots/assembly.py) 构造异常时先尝试关闭已创建的 engine，再释放实例 lease 并抛出错误。[BotLifecycle._stop_services](../bots/lifecycle.py) 正常停止服务时保留物理根 lease，由进程持有到退出（或持有者显式释放）。该锁与执行任务租约的释放是不同边界；修改锁生命周期须同时核对构造失败、正常停止和进程退出，避免仍有写者时让另一个进程取得根。

实例解析错误使用 `InstanceProfileError`，物理绑定错误使用 `InstanceRuntimeError`，Bot 数据根解析使用 `BotProfileError`；对外错误保留状态与原因，不带本地路径。`require_instance_owned_path` 将相对可写路径解释为数据根下的路径，并在解析后验证归属。

## 验证入口

| 修改范围 | 相关检查 |
|---|---|
| 档案、默认选择、请求身份与只读适配 | [test_instance_profile](../../tests/test_instance_profile.py)、[test_bot_profile](../../tests/test_bot_profile.py)、[test_multi_bot_product_contract](../../tests/test_multi_bot_product_contract.py) |
| 物理身份、重复绑定、系统锁、幂等释放与路径越界 | [test_instance_runtime](../../tests/test_instance_runtime.py) |
| 构造失败释放与正常停止持锁 | [test_bot_runtime_boundaries](../../tests/test_bot_runtime_boundaries.py)，尤其 `test_stop_keeps_instance_lease_until_process_owner_releases_it` |
| 写者排空、关闭失败与重试 | [test_instance_writer_shutdown](../../tests/test_instance_writer_shutdown.py) |
| 迁移、打包与本地启动入口 | [test_instance_migration](../../tests/test_instance_migration.py)、[test_cloud_deployment_bundle](../../tests/test_cloud_deployment_bundle.py)、[test_local_test_launcher](../../tests/test_local_test_launcher.py) |
| 云端流式记忆副本 | [只迁记忆流程](../../docs/cloud_to_local_memory_v1.md)、[test_memory_stream](../../tests/test_memory_stream.py)；独立暂存目录验证后再切换入口 |
| 渠道、桌宠与 HTTP 实例隔离 | [test_instance_channel_security](../../tests/test_instance_channel_security.py)、[test_desktop_pet_instance_isolation](../../tests/test_desktop_pet_instance_isolation.py)、[test_multi_bot_desktop_routes](../../tests/test_multi_bot_desktop_routes.py) |

目录与系统锁检查使用临时目录和子进程；[后端 smoke](../../scripts/smoke_core_backend.py) 检查真实应用装配与数据绑定链。真实部署迁移、生产配置和设备验收需按实际环境另行确认。
