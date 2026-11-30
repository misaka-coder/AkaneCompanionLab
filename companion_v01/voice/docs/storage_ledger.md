# 语音持久台账与不可变制品

[模块地图](../README.md)说明状态归属。[Host](host_assembly.md)通过本篇端口保留语音事实，聊天历史、摘要和记忆压缩仍归 [MemCore 接入](../../memcore_integration/README.md)。落盘、投影消费、网络传输、播放消费必须分别确认。

## 命名空间与完整性

- [SqliteVoiceRuntimeJournal](../storage/journal.py)持有 conversation_id/generation、数据库路径和 RLock；[JournalSchema](../storage/schema.py)、[JournalEvents](../storage/events.py)、[JournalCommands](../storage/commands.py)共用这个实例，不另造状态源。
- [files](../storage/files.py)校验非空身份与非布尔非负整数 generation；物理存储仍在 voice_runtime/conversations 下，键由 conversation_id 与 generation 哈希产生。namespace、数据库与制品路径须保持真实归属，符号链接/目录别名不允许访问其他会话；返回 voice-text/voice-audio 引用不暴露宿主路径。
- [contracts](../storage/contracts.py)定义 schema_version=3、journal.sqlite3、envelope 常量和 typed 读写/重放结果。新库创建 schema，现存库只校验不修补：缺表/metadata、错误版本、空损坏库都不能被补成“空历史恢复成功”。确实不存在的库可由只读加载表达初始空态；读操作不创建库。
- SQLite 使用 WAL、synchronous=FULL、外键；写入 BEGIN IMMEDIATE，读事件/回执沿一致快照。校验 head、序号、canonical JSON/UTF-8、摘要、投影/命令引用和会话代次；匹配 hash 不替代结构与归属校验。损坏以结构化失败关闭入口，不能从有问题的台账继续发布或领取命令。

## 事件与投影事务

- `append_transition` 在同一事务内写 event、对应投影 outbox 和 head；失败 rollback，不允许只有事件或只有投影的半条事实。相同 event_id+相同正文及投影集合 duplicate；正文或投影集合变化分别 conflict。
- load_events 验证并交 voicecore.replay_events 重建 snapshot，恢复结果与失败原因显式返回。Host 只在成功提交后推进内存，见[持久后推进](host_assembly.md#序列化与持久后推进)。
- outbox 保存稳定 projection_id、source_event_id、顺序和 pending/delivered 状态。emit 与持久 ACK 分开，ACK 丢失重试同 ID；“已发送到 sink”不意味着投影已确认，更不意味着客户端已播放。

## 命令回执阶段

- `begin_command` 先核对 command_id/idempotency_key/causation event 与会话代次，持久 executing 才交执行器；相同 executing 可判 duplicate，released 可重新 claim，已有结果不得覆盖。调用方仍须遵循 [Host 恢复协议](host_assembly.md#命令意图与恢复)，不能绕过 receipt drain 直接重执行。
- `store_command_observations` 校验观察类型/完成标识/同会话同代次，把 executing 原子转 observations_pending。相同结果 duplicate，不同结果 conflict；已完成结果不可被晚到输出替换。
- `mark_command_completed` 只从 observations_pending 转 completed；`release_command` 只从 executing 转 released，各自允许同终态重复确认。phase 不符、缺记录、存储错误保留明确原因。
- load_unfinished_commands 按 receipt_ordinal 提供 executing/observations_pending；前者由执行器确认效果，后者重放已存观察。完成标记失败不抹掉执行事实，观察已落盘不重新合成/重播，unknown 不能当 not_started 安全释放。

## 不可变文本与音频

- [artifacts](../storage/artifacts.py)分别提供文本/音频端口，artifact_ref 基于 artifact_key 哈希，内容另有摘要。相同键同内容/media/origin 为 duplicate，不同内容 conflict；独立端口并发发布也不覆盖已存在制品。
- 文本 envelope 含 schema、引用、key/content 摘要、media_type、text；音频以 magic + metadata长度 + canonical metadata + audio bytes 的单个二进制 envelope 保存，避免音频/sidecar 间崩溃制造假 ready。读取核验 UTF-8、必填字段、schema、摘要、非空音频、合法 media_type 和整数 byte_length（不接受 bool）。
- 原子创建先在同目录独占临时文件、写完 flush/fsync，再以不覆盖方式发布；replace helper 单独使用 os.replace。异常清除临时文件，读取不接受半写制品；不能用“文件存在”替代 envelope 验证。
- 音频 origin 可省略以读取既有无来源 envelope；提供时要求 plugin_id/generation_id/capability_id/invocation_id，可另带 generated_handle，并校验值。仅播放的 TTS 可有来源而无工作台文件 handle，不能据此伪造工作台产物或发送回执。

## 语音文本兼容

- [speech](../storage/speech.py)在通用文本端口上编码 `application/vnd.akane.speech-unit+json`：text 是展示正文，say 是实际语音文本，style 与规范 emotion 一起保存；[playback/context](../playback/context.py)解码后形成未结算播放上下文。
- 特定 media_type 必须是具有 text/say/style 字符串的对象，否则报 voice_speech_artifact_invalid；emotion 走共享 normalize_unit_emotion。普通文本 media_type 仍作为 text=say、style 空、speech_protocol 空读取；结构化载荷返回 speech_units_v1，不把历史普通文本强制解释成 JSON。
- 磁盘命名空间、schema、协议字段、reason 与制品引用由存储契约决定，不随 Python 模块归属变化。恢复保留未知效果，不能把历史无 origin 或无 generated_handle 误判为已发送/已播放。

## 验证入口

[test_voice_runtime_durable_ports](../../../tests/test_voice_runtime_durable_ports.py)覆盖事件事务回滚、outbox ACK 崩溃、命令观察重放与不可变制品；[test_voice_durable_boundaries](../../../tests/test_voice_durable_boundaries.py)覆盖缺表/空库/错误版本、跨会话与目录别名、非法编码、并发不可覆盖及原子写失败重试。配合 [test_voice_host_boundaries](../../../tests/test_voice_host_boundaries.py)核对持久结果未确认时不重执行；真实磁盘故障与客户端播放须另行验收。
