# 记忆接入开发地图

本模块把宿主真实输入、工具和输出事实接到独立 MemCore，并提供模型投影、读取权限和压缩调度。通用记忆算法、来源账本、回合与摘要事务归 MemCore；渠道身份、业务权限、任务执行和实际发送仍归宿主各领域。

当前无向量默认模式、四个宿主读取入口与配置生效见[目录记忆指南](../../docs/memory_navigation_mode_v1.md)；首次制品接入与资源验收从该指南的历史链接追溯，不能以旧安装版本替代当前运行契约。

## 按问题定位

书桌只读纯分支正文由 [fork_dialogue.py](fork_dialogue.py) 按已发布子库回执、精确 namespace 和包含切点投影；不使用会返回工具正文与提供方包的通用时间线读取。接口消费与分页见[分支契约](../channels/desktop/workbench/CONTRACT.md#编辑旧输入的历史分支)。

| 要改什么 | 本模块入口 | 机制与验证导航 |
| --- | --- | --- |
| 构造、系统缓存、共享 runtime、关闭与删除 | [assembly](assembly.py)、[runtime](runtime.py)、[lifecycle](lifecycle.py) | [生命周期](docs/lifecycle.md) |
| 新助手可选派发前记忆 | [dispatch_snapshot](dispatch_snapshot.py) | [受支持的来源及注册边界](../agent/docs/subagents.md#新建会话时复制派发前记忆)；`tests.test_subagent_dispatch_snapshot` |
| 角色/工作会话独立配置、恢复 anchors、编辑分支 | [subagent_memory](subagent_memory.py)、[branches](branches.py)、[lifecycle](lifecycle.py) | [工作会话与分支](docs/lifecycle.md#agents)；角色会话（含 QQ 群聊）与工作会话分别读取 `MemcoreContextProfiles` |
| 输入身份、回合开关、失败结算、笔记 outbox | [writes/inputs](writes/inputs.py)、[turns](writes/turns.py)、[guards](writes/guards.py)、[notes](writes/notes.py) | [事实写入](docs/writes.md) |
| 被动消息、工具/媒体/语音、私人镜像 | [standalone](writes/standalone.py)、[tools](writes/tools.py)、[materials](writes/materials.py)、[metadata](writes/metadata.py)、[voice](writes/voice.py)、[private_exchange](writes/private_exchange.py) | [独立事件与事实边界](docs/writes.md#standalone) |
| 历史/活动后缀、真实请求绑定、续传与显示 | [surfaces](projection/surfaces.py)、[request_observation](projection/request_observation.py)、[tool_history](projection/tool_history.py)、[renderers](projection/renderers.py) | [权威投影](docs/projection.md) |
| 桌面房间增量作为请求期投影，审计与维护捕获沿用通用机制 | [request_observation](projection/request_observation.py) | [真实请求绑定与审计](docs/projection.md#requests)；`tests.test_collaboration_deltas` |
| 工具曝光与完整说明生命周期 | [catalog](projection/catalog.py)、[tool_instructions](projection/tool_instructions.py) | [目录与说明](docs/projection.md#catalog) |
| 书桌自定义偏好的持久变更、代际和分支隔离 | [custom_prompts](projection/custom_prompts.py)、[surfaces](projection/surfaces.py) | [请求契约](../prompts/docs/request_lifecycle.md#workbench-preferences)；`tests.test_custom_prompt_projection` |
| 时间线/原文/目录、来源头、跨会话游标 | [retrieval/service](retrieval/service.py)、[navigation](retrieval/navigation.py)、[access](retrieval/access.py)、[evidence](retrieval/evidence.py) | [读取与权限](docs/retrieval.md) |
| 实发来源、实报两级压缩、故障重试与到期维护 | [adapters](adapters.py)、[compaction/requests](compaction/requests.py)、[scheduling](compaction/scheduling.py)、[maintenance](compaction/maintenance.py)、[observations](compaction/observations.py)、[model_route](compaction/model_route.py) | [压缩与维护](docs/maintenance.md) |

<a id="ownership"></a>
## 状态归属与实际交接

- 包入口公开 `MemcoreManager`、`MemcoreRuntimeStatus`、`normalize_memory_backend`。`runtime.MemcoreManager` 组合 manager mixin，持有同一锁、namespace 系统、模型配置、Future、维护和观察状态；`assembly` 构造 manager/导航服务，不在 import 时启动运行对象。
- [host.py](host.py) 的 `MemoryHostMixin` 静态组合到 engine；同一职责文件中的 manager 方法和 host 方法各用自身 receiver，不复制状态。`_load_turn_visible_memory` 返回当前用户记录列表；可见 source 收集由 [projection/sources](projection/sources.py) 稳定去重原文、摘要与显式 ID。
- [contracts](contracts.py) 规范 backend/可见范围/provider profile、运行状态、检索诊断及安全失败码；[support](support.py) 共用状态封套、namespace 身份匹配和原生操作描述。禁用/缺包路径保留延迟导入边界，不能以空成功冒充记忆可用。
- MemCore 保存原始证据、回合、冻结账本、卡片/摘要和投影代次；[Store](../store/README.md) 保存宿主消息、材料、业务台账和笔记 outbox。两库有各自提交边界，不共享一个事务。
- [Agent](../agent/README.md) 在 prepare/loop/finalize 中组织事实并决定终局；[prompts](../prompts/README.md) 读取权威 surface、冻结当前材料和组织请求；[模型运行时](../model_runtime/README.md) 提供真实编码后请求、usage 和维护 transport。本模块记录/绑定这些事实，不执行工具或替代 Agent 的消费确认。
- [conversation/private](../conversation/private/README.md) 决定主人共享坐标及单向镜像；本模块沿 `memory_scope` 规范化 namespace。文件、播放、渠道投递由[材料](../materials/README.md)、[声音](../voice/README.md)及渠道 owner 负责；记忆写入成功不证明交付成功。
- hybrid 检索经 adapters 使用[嵌入模块](../embeddings/README.md)的同一个 provider，由 MemCore 管理索引和批量预热；navigation 不另建提供商。宿主 SQLite 历史字段和 `legacy_summaries` 保留兼容，当前压缩状态不写入它们，新聊天入宿主库关闭旧索引标志。

```mermaid
flowchart LR
    A[渠道/共享会话真实输入] --> B[Agent prepare/loop/finalize]
    B --> W[writes 事实与结算]
    W --> M[MemCore]
    M --> P[projection 权威视图]
    P --> Q[prompts 与 provider 编码]
    Q --> O[真实请求 observer]
    O --> M
    M --> R[retrieval 权限与证据呈现]
    B --> C[compaction 同 namespace 维护]
    C --> M
```

## 验证入口与生效

专题分别列出边界测试。装配基础检查为 `test_memcore_manager_modules`、`test_memcore_runtime_contract_guard`、`test_memcore_integration`；总入口可按改动选择 Bot/HTTP/工作 Agent 测试及 `scripts/smoke_core_backend.py` 的临时数据/模拟模型模式。独立 MemCore 升级先看其仓库地图，候选 wheel 隔离验证，特别核对 adapter/ledger、原生 prefix 和当前公开 Store 契约。

覆盖空输入、重复来源、同轮冻结、切换身份/模型、慢请求、取消、失败重试和关闭；源码改动需后端重启生效，提交不会切换生产。真实 QQ/桌宠、音频设备、外部模型延迟与缓存需要对应环境验收，不以本地受控测试代替。
