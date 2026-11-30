# Akane 目录记忆模式

本指南描述当前宿主模式、读取与生效边界，开发归属见[记忆接入地图](../companion_v01/memcore_integration/README.md)和[嵌入地图](../companion_v01/embeddings/README.md)。首次 0.1.4 制品接入、测试与 2026-10-06 本机资源验收完整保留在[历史记录](archive/memory_navigation_20261006/memory_navigation_mode_v1.md)，不作为当前安装或在线状态说明。

## 模式与资源

Akane 默认 `MEMORY_BACKEND=memcore`、`MEMCORE_RETRIEVAL_MODE=navigation`。
`navigation` 保留对话事实写入、近期上下文、摘要与长期记忆压缩；不构造
Embedding provider、向量缓存或向量索引，不运行向量索引预热、显式向量检索或影子检索。
关键词目录及 SQLite 记忆库仍然存在；semantic 卡片／语义摘要不等于向量近义召回。
长期记忆压缩继续使用已配置的摘要 LLM，目录模式不是无模型、无网络或无写入的整体沙箱。

模式在引擎构造时固定。修改设置后需按[配置生效指南](configuration_effect_v1.md)重启后端，
不能把保存成功或模块配置的后改解释为现实例依赖已热替换。旧 `EMBEDDING_*` 设置可保留，
目录模式不会据此构造提供商；`legacy`／`dual` 兼容后端仍规范化为 `hybrid`，不沿用该无向量保证。

`snapshot_embedding_runtime()` 与 `/metrics` 的 Embedding 停用／零指标表明此提供商未构造，
不是模型加载失败，也不证明整个进程、其他插件或 RVC 训练没有 CUDA／内存占用。
资源快照不是语义服务探测或实际记忆读取成绩。

## 读取与证据

- `browse_memory`：按时间、关键词或参与者找目录卡片。关键词匹配实际卡片／来源内容，不提供向量近义召回。
- `open_memory`：展开已选正文或来源，或用返回的 `match_ref` 读取命中的原话；来源和分页凭据以真实工具结果为准。
- `read_memory_timeline`：读取指定时间或原文锚附近的时间线；长结果按 continuation 续读。
- `list_memory_conversations`：列当下可读会话，再显式选择来源；列目录不等于读取该会话消息。

当前调用按[读取与权限专题](../companion_v01/memcore_integration/docs/retrieval.md)核真实 actor、
Bot、角色、当前／来源会话与跨域资格。cursor 和 match_ref 绑定来源、工具、查询与身份，
不按用户文字猜造，也不能跨身份挪用或附新 selector 改写原查询。旧引用未知时重查目录。
空结果不自动搜索其他会话；局部原文、标签或参与者列表不能证明未读范围、说话人关系或全史结论。

目录模式不提供 `retrieve_memory` 常规 handler／声明／发现入口；已有持久声明有专门撤销路径，
四个导航入口沿当前契约呈现，其他工具仍按各自发布规则生效。显式旧检索请求返回
`unavailable`／`retrieval_disabled`，影子路径返回 disabled；不能把停用解释成历史记录为空。

## 混合检索与依赖

需要向量检索时，显式选择 `MEMCORE_RETRIEVAL_MODE=hybrid`，配置提供商后重启；
远程提供商的启动探测会发送固定文本且可能消耗配额，详见[远程指南](remote_embedding_integration_v1.md)
与[Jina 指南](jina_embedding_integration_v1.md)。命名空间索引从同一 SQLite 真值后台预热；
调度不等完成，不删除对话、不把目录期间的记录伪标为已索引。生产恢复／重建需另行授权验证。

安装版本以[精确运行依赖](../requirements-packages.txt)和[启动契约检查](../scripts/check_memcore_runtime_contract.py)
为准，使用正常制品接入，不在运行时添加相邻源码目录。版本号本身不能替代 V6 作者投影、
公开导入与 navigation 接口等真实契约；不把首次接入的 0.1.4 wheel 命令当作当前升级方式。

## 验证入口

[导航模式测试](../tests/test_memory_navigation_mode.py)覆盖无 provider／索引、事实写入与压缩、
停用和模式固定；[会话选择测试](../tests/test_memory_conversation_selection.py)核权限与签名；
[MemCore 集成测试](../tests/test_memcore_integration.py)核后台预热与 batch 透传。
测试断言的存在不表示当前每项均通过；实际执行结果与失败见对应治理记录。
临时库、LLM／传输替身和零 Embedding 指标不代替真实 QQ、生产模型、索引质量或设备资源验收。
