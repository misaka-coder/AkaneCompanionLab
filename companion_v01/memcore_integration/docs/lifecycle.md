# 生命周期、工作会话与原生分支

返回[记忆接入地图](../README.md)。实现主要在 [lifecycle](../lifecycle.py)、[runtime](../runtime.py)、[subagent_memory](../subagent_memory.py)、[branches](../branches.py)。

## 系统构造与身份

`_bootstrap` 延迟导入 MemCore，建立 SQLite Store、所需的 vector index、token counter 和 embedding adapter。失败释放已获得的资源并保留 unavailable 原因。多个 manager 通过进程锁和租约共用一个 `MemCoreRuntime`；最后一个持有者释放时才关闭 runtime。manager 的锁与租约是进程内协调，不是跨库或跨进程事务。

`_get_system` 按规范化 `(profile_user_id, session_id, character_pack_id)` 选择 Store、缓存系统、安装当前 assistant projection adapter/引用 Store，并绑定摘要模型、取消与观察回调。namespace 首次交给共享 runtime 时经 `recover_namespace_once` 恢复上次遗留 open 回合，同 runtime 的其他 manager 不重复恢复。读取、隐藏宿主回合和语音入口走相同构造路径；活跃回合不按 30 分钟年龄擅自终止，异常由 guard 及时 abort。

adapter 的取消 predicate 读取 manager shutdown、当前 namespace 删除状态与 epoch，覆盖排队到 SDK 发送/读取间的失效窗口；删除一个 namespace 不取消另一个。普通来源变化没有即时取消 predicate 时，仍由核心 commit 的 source/hash CAS 拒绝；新捕获请求不自动使原来源失效。

<a id="shutdown"></a>
## 写入者排空与关闭

宿主先停执行准入、排空附件等后台 lane 和视觉写入者，再调用 manager.close，见[引擎关闭](../../docs/runtime_lifecycle.md#shutdown)。宿主写入者超时时不能先关 MemCore 再等它们完成。

`request_shutdown` 在 manager 锁下关闭自身准入、置取消信号、清 pending compactions、撤销到期 handle，并通知系统、尝试取消 Future。`close(timeout)` 等待在途 Future及其完成回调；Future.done 不代表回调已停止使用 Store。超时返回未完成并保留 Store，以 `_deferred_close` 和最后回调/后续 close 完成清理，不强杀 executor。

最终清理摘除 systems、模型/窗口配置、索引预热与压缩状态，并尝试关闭分支库、主库及释放 runtime 租约。`_finalize_close` 当前对 system/Store/runtime 的关闭异常只记录 debug 后继续标记 manager closed；因此 manager 的关闭成功不能扩写为这些底层关闭异常全部可重试或均已确认成功。`_finalize_deferred_close_if_ready` 再查一次任务集合，避免 Future 恰在超时与 deferred 标记间完成而遗留资源。

<a id="agents"></a>
## 工作会话恢复与遗忘

工作 Agent 使用独立 `(agent_id, agent_id, "")` namespace。`bind_subagent_runtime` 绑定工作模型与 token limit，在既有系统上更新阈值，不改父角色配置；共同 Agent 主线负责输入/工具/请求/终局，不在这里另跑任务循环。工作历史、笔记和短引用都不写入父域。

隐藏恢复在 driver bind/prepare 之前调用 `validate_subagent_recovery_anchors`：仅经 namespace-filtered Store 的公开 `get_entry/get_turn` 验证原 input source、root turn、上次 turn 存在并已终结；不同的 last hidden turn 必须精确引用同一 input。缺失、跨域、open 或无法读取均为 `anchors_unavailable`，driver 保持同 Job 人工确认且不请求模型。此检查不调用 `_get_system`，不能用新建空系统“证明”anchors。

通过任务独占准入后 `prepare_subagent_run` 清理该工作会话上次执行遗留的 open slices；不对任意正在运行会话按年龄清理。

`forget_subagent` 先设删除 tombstone、撤销 namespace epoch/维护 handle/pending，取消系统及预热/压缩工作；Future 或其回调未结束返回 `deleting`。核心索引清理失败返回 `partial` 与重试 source IDs，真实清理成功才删待发布笔记和缓存。旧 callback/worker 不得重建已删 namespace；遗忘清 outbox，避免之后补记复活。

<a id="branches"></a>
## 编辑分支的原生前缀继承

书桌纯分支是另一种显式操作。`fork_memory_after_message` 调用内核原生 `fork_after_message`，在独立存储还原新消息提交时的历史，不解析时间戳，不拿下一个输入冒充边界。新输入/助手终局的 `resolve_message_checkpoint` 以原文身份和事务序核验；旧库原有节点没有锚，不追授。原生索引重建，不复制父路线的短引用映射、当前 goals/jobs 或发送权限。首次快照准备成功才发布空闲工作会话；书桌 lineage 对纯分支的选择点为包含，对编辑仍为排他。详见[书桌 HTTP 契约](../../channels/desktop/workbench/CONTRACT.md#编辑旧输入的历史分支)。

[桌面分支](../../channels/desktop/docs/workbench.md#编辑分支)先调用 `capture_branch_prefix`，由 `MemorySystem.resolve_human_input` 按源 namespace 的 message/source 身份选持久人类输入，得到不含正文的 `native_prefix` 切点及材料 IDs；随后 `import_branch_prefix` 调 `fork_memory_before_input`，再由原消息服务提交编辑后的真实输入。

内核 `fork_before_input` 向独立数据库继承切点前原始记录、冻结表示和有效压缩，保留作者与 source IDs、排除切点后事实，并负责跨切点摘要的恢复。目标已初始化却不是分支库时明确拒绝。历史非 `native_prefix` 快照返回 `branch_legacy_snapshot_requires_recreate`，不伪造等价导入。

- 每条路线有独立数据库和索引；source IDs 保留，索引不能与源域混用。
- 路由清单由临时文件加 `os.replace` 原子替换。清单版本、namespace、文件名或数据库不匹配明确报错；namespace 读写沿选定的 `system.store`，不回落主库掩盖坏清单。
- `copy_memory_references` 保留正文中已有 mem/memory/source 短号；带签名的页/匹配凭据不复制，可读范围继续受目标库与读取权限限制。
- 独立内核 fork、宿主短引用拷贝、文件清单有各自边界，不宣称跨库事务。不是 Jobs、权限或现实副作用的克隆，也不会再次授权或执行历史工具。
- 显式投影迁移经 `_projection_namespaces` 枚举主库及重启发现的分支库；普通查看不迁移已冻结历史。关闭回收所有已打开 Store。

## 验证入口

- `test_memcore_shutdown`、`test_instance_writer_shutdown`：写入者之前不关记忆、超时保留库、Future done 但 callback 未完成仍不释放。
- `test_memcore_stream_lifecycle`：真实 loopback/临时 SQLite 下删除与流式取消隔离；`test_memcore_runtime_contract_guard` 核对核心公开接线。
- `test_subagent_recovery_driver`：缺失/跨域/open anchors 零模型请求、已闭合多 epoch 恢复；`test_agent_session_runtime` 核对工作工具轮压缩和父域隔离。
- `test_workbench_branches`：原生投影、压缩、大原文、短引用、独立索引、重开、源库不变及真实 provider 编码。
