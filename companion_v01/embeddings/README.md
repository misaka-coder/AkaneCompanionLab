# 嵌入服务开发地图

本目录把文字转换成向量，维护提供商身份、按用途分开的缓存和本地推理资源。记忆写入、索引、检索和压缩由 MemCore 负责，宿主接线见[记忆接入地图](../memcore_integration/README.md)。

配置与启动副作用见[对称远程指南](../../docs/remote_embedding_integration_v1.md)和[Jina 用途适配指南](../../docs/jina_embedding_integration_v1.md)；无向量模式与读取证据边界见[目录记忆指南](../../docs/memory_navigation_mode_v1.md)。这些是现行机制说明，不是实际服务或生产索引验收报告。

## 按问题定位

| 要改什么 | 实现入口 | 需要核对的交接 |
| --- | --- | --- |
| navigation/hybrid、提供商选择与启动探测 | [assembly.py](assembly.py)：`EmbeddingFactoryMixin._build_embedding_provider` | engine 持有 provider，MemCore 使用同一实例 |
| 单条/批量、query/document、提供商身份 | [base.py](base.py)：`BaseEmbeddingProvider`；[remote.py](providers/remote.py)、[jina.py](providers/jina.py)、[hashed.py](providers/hashed.py) | [适配器](../memcore_integration/adapters.py)：`build_akane_embedding_provider` |
| 重复文本、缓存容量或用途串用 | [cache.py](cache.py)：`CachedEmbeddingProvider` | 编码用途、批次位置、inner 的身份与关闭 |
| 本地模型加载、设备、精度、分批和 OOM | [huggingface.py](providers/huggingface.py)：`HuggingFaceEmbeddingProvider` | [runtime.py](runtime.py)：`LocalEmbeddingRuntime` |
| 本地推理互斥、闲置清理和关闭 | [runtime.py](runtime.py)：`inference`、`close` | [引擎](../engine.py)：`AkaneMemoryEngine.close` 的工作排空 |
| 资源诊断与指标 | [diagnostics.py](diagnostics.py)：`snapshot_embedding_runtime` | [routes/system.py](../routes/system.py) 的 `/metrics` |
| 命名空间索引预热与召回 | [MemCore 生命周期](../memcore_integration/lifecycle.py)、[检索服务](../memcore_integration/retrieval/service.py) | MemCore 的索引与查询实现 |

## 装配与交接

```text
engine.__init__ → assembly._build_embedding_provider
  navigation → None
  hybrid → provider → 可选 CachedEmbeddingProvider
→ MemcoreManager.from_engine
→ build_akane_embedding_provider
→ MemCore 文档编码/索引与查询编码/检索
```

- `MEMCORE_RETRIEVAL_MODE=navigation` 跳过提供商构造、本地模型加载及远程嵌入请求；`hybrid` 按 `EMBEDDING_PROVIDER` 等配置选择服务。模块导入本身不创建服务或后台任务。
- `auto`/`huggingface` 本地构造失败时降级到 hashed，启动状态保留 `local_embedding_load_failed` 与错误类型；显式 remote/Jina 缺少必要配置直接报错。两者的启动探测失败保留 unavailable/degraded 与警告，仍使用选定的提供商。缓存容量大于零时，工厂再包装该实例。
- [适配器](../memcore_integration/adapters.py)透传同一 provider 的 name/version/dimension，保留用途与批量接口；[生命周期](../memcore_integration/lifecycle.py)中的索引预热使用 `EMBEDDING_REINDEX_BATCH_SIZE`。正常聊天与压缩策略属于记忆接入层。

## 提供商身份与用途

- [base.py](base.py) 的 `collection_key` 由 name/version/dimension 规范化生成。缓存包装保持 inner 的 collection_key；MemCore 适配器保持身份三元组。改变身份或 task 时须核对索引空间兼容性。
- `embed_query`/`embed_document` 与对应批量方法相互尊重实际覆盖：只实现单条时批量逐条分派，只实现批量时单条经一个元素的批次分派；对称提供商使用 text 接口作为默认实现。
- `BaseEmbeddingProvider.verify_retrieval_space` 是远程提供商共用的启动探测入口，经 MemCore `verify_embedding` 调用文档和查询接口，保留角色区分；异常返回 unavailable，语义区分不足返回 degraded，通过才为 ready。

| 提供商 | 编码与身份 |
| --- | --- |
| [remote.py](providers/remote.py) | 对称 OpenAI 兼容适配，委托 MemCore `HTTPEmbeddingProvider`；version 摘要包含 base_url、model、dimension 与传输身份。 |
| [jina.py](providers/jina.py) | 委托 MemCore `RoleAwareHTTPEmbeddingProvider`；query 默认 `retrieval.query`，document 默认 `retrieval.passage`，text 使用文档用途。version 摘要包含 model、dimension、两个 task、normalized 与传输身份。 |
| [huggingface.py](providers/huggingface.py) | SentenceTransformer 本地模型，version 为 model_name；资源精度不改变该身份。 |
| [hashed.py](providers/hashed.py) | `HashedEmbeddingProvider.embed_text` 调用 [text_utils.tokenize](../text_utils.py) 生成确定性散列向量，非零向量归一化；这是降级服务而非语义模型。`text_utils.hashed_embedding` 复用它，不构造 MemCore 或本地 ML 模型。 |

## 缓存隔离

[cache.py](cache.py) 的 `_embed_one`/`_embed_many` 以 `(text/query/document, 原文本)` 为键维护有界 LRU。批内缺失文本按用途去重后调用 inner 的对应批量接口，再填回原位置；返回列表副本，避免调用者改写缓存。缓存锁只保护缓存读写，编码在锁外执行，本地推理互斥由 runtime 负责。

`snapshot_runtime` 透传 inner 状态并补充缓存数量/上限；`close` 委托同一个 inner，返回 False 时保留缓存，完成后清空缓存。

## 本地推理与关闭

- [huggingface.py](providers/huggingface.py) 加载时处理本地文件、缓存目录与精度；显式 CPU 使用 float32。`_temporary_hf_offline_env` 在加载结束后恢复环境值。`embed_texts` 空输入直接返回；非空结果须通过数量、维度与有限数校验。
- [runtime.py](runtime.py) 的 `inference` 使用同一 RLock 串行推理：进入时取消闲置计时器，退出时记录失败计数/错误类型、采样 CUDA 并安排清理。诊断 `snapshot` 非阻塞取锁；推理占用锁时返回现有状态，避免阻塞 HTTP 事件循环。
- CUDA OOM 在 `embed_texts` 中离开异常作用域后将有效批次减半、清理缓存并重试相同完整输入；缩小后的批次供后续调用使用。批次为 1 仍 OOM 时报告 `embedding_cuda_out_of_memory`；非 CUDA OOM 异常直接传播。
- CUDA 闲置清理由计时器触发，持同一推理锁并核对 generation 与 closing，旧计时器不会越过新调用。idle 秒数为零时关闭此调度。清理使用 `empty_cache`，保留活模型张量；失败通过状态和错误类型可见。
- `LocalEmbeddingRuntime.close` 先设置 closing 拒绝新推理，再限时等待同一锁。超时返回 False 并保留模型，可继续重试；取得锁后取消计时器、调用 provider 传入的 `_release_model`、清理 CUDA 并标记 closed，重复完成关闭返回 True。模型引用属于 provider，runtime 不另持模型副本。
- [AkaneMemoryEngine.close](../engine.py) 在后台工作与 MemCore 排空后释放共享 provider；工作未排空时保留 provider 与失败原因。该共享资源不归单一记忆命名空间所有。

## 诊断与指标

[EmbeddingDiagnosticsMixin.snapshot_embedding_runtime](diagnostics.py) 读取已有 provider 的资源快照，不构造模型或执行推理。navigation 返回 disabled；provider 无快照能力时返回 unavailable。[routes/system.py](../routes/system.py) 只选择模型就绪、精度、缓存、批次与可用 CUDA 数值输出 `/metrics`，不输出路径、密钥或错误正文。CUDA 数值是进程级观察，不代表该模型独占显存。

## 历史数据兼容

既有 SQLite 数据、历史 `index_in_vector` 字段和本地历史索引文件保留。新聊天在[输入入库](../agent/turns/input_memory.py)、[回合收尾](../agent/turns/finalization.py)与[插话记录](../agent/controls/input_recording.py)中明确使用 `index_in_vector=False`；历史字段仍由 [MemCore 输入适配](../memcore_integration/writes/inputs.py)解释。本模块负责编码服务，不迁移这些存储数据。

## 验证入口

| 修改范围 | 检查入口与重点 |
| --- | --- |
| 默认分派、身份与缓存 | [test_embedding_provider.py](../../tests/test_embedding_provider.py)：单条/批量覆盖、query/document 隔离、去重、collection_key、hashed helper |
| 本地资源 | [test_embedding_runtime.py](../../tests/test_embedding_runtime.py)：精度、完整输入、OOM、旧计时器、推理串行/诊断非阻塞、慢关闭/重试、缓存释放及指标安全 |
| 远端契约 | [test_remote_embedding_provider.py](../../tests/test_remote_embedding_provider.py)、[test_jina_embedding_provider.py](../../tests/test_jina_embedding_provider.py)：请求批次、向量校验、用途/身份、结构化错误与检索空间探测 |
| 宿主交接 | [test_memcore_embedding_adapter.py](../../tests/test_memcore_embedding_adapter.py)、[test_memory_navigation_mode.py](../../tests/test_memory_navigation_mode.py)、[test_memcore_shutdown.py](../../tests/test_memcore_shutdown.py)、[test_instance_writer_shutdown.py](../../tests/test_instance_writer_shutdown.py)：角色透传、禁用模式、共享资源排空 |
| 启动与集成 | [test_core_backend_dependencies.py](../../tests/test_core_backend_dependencies.py)、[test_memcore_integration.py](../../tests/test_memcore_integration.py)、[smoke_core_backend.py](../../scripts/smoke_core_backend.py)：依赖、混合检索、预热、回合写入及两轮记忆连续性 |

在空配置和临时数据根下按修改范围选择测试，避免读取生产记忆或调用实际嵌入服务。例如：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_embedding_provider tests.test_embedding_runtime tests.test_remote_embedding_provider tests.test_jina_embedding_provider tests.test_memcore_embedding_adapter tests.test_memory_navigation_mode
.\.venv\Scripts\python.exe -m unittest tests.test_memcore_shutdown tests.test_instance_writer_shutdown tests.test_core_backend_dependencies tests.test_memcore_integration
.\.venv\Scripts\python.exe -B scripts/smoke_core_backend.py
```

提供商测试使用本地夹具；smoke 使用临时目录和回环模型服务。真实远程 API、本地模型权重和 GPU 需对应环境验收。
