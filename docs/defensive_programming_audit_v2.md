# 互不信任防御 / 幻觉兜底 / 可读性 / 冗余校验 审查 v2

日期：2026-10-15
项目：companion_v01（Akane）
上游文档：`docs/defensive_programming_audit_v1.md`（该轮处理的是"为不完整测试替身保留的 getattr/except 分支"，本轮不再重复那一条线）

## 0. 范围与方法

按四个指定维度重新扫一遍：

1. 内部规则已经明确、却仍在组件之间互相设防的检查；
2. 带有幻觉（宿主自撰、冒充模型发言）的 fallback 链路；
3. 把简单逻辑写成难以理解的代码、降低可读性；
4. 无意义 / 重复的校验。

方法：定向阅读主链路源码 + 全仓正则检索（1004 个 UTF-8 文本文件）。重点看 `agent/generation/*`、`channels/qq/turns/*`、`channels/qq/inbound/*`、`memcore_integration/writes/*`、`memcore_integration/projection/*`、`engine_services/*`、`execution/policies/*`、`replies/*`、`materials/ingest/*`、`host/security/*`、`computer_use/*`。

**这是针对主链路的一次抽样审查，不是"全仓已清零"的证明。** 每条下面都标了证据位置，未读完的模块不在此结论内。

## 1. 结论摘要

- **互不信任防御：确实存在。** 最典型的是宿主把自己压缩出的历史显示记录再注入 prompt，然后又必须写检测器去防模型把它抄回来；以及同一份已净化的数据在一条链路上被同一套规则反复净化。
- **幻觉兜底：存在一条真实的。** 多数宿主终态兜底都被 `_transient_final_failure` 在交付层抑制了，但 `_multimodal_unavailable_output` 没有这个标记，会作为角色的第一人称台词真的发出去，而且没有像同类路径那样标 `_emotion_model_authored=False`。
- **可读性：有两处明显退化的地方。** `agent/generation/decision.py` 为一句简单意图手写了一个 JSON 扫描器；`channels/qq/turns/streaming.py` 与 `replies/normalization.py` 是长分支堆叠。
- **冗余校验：集中在几个 helper 的重复实现与重复调用上。**

## 2. 互不信任的防御

| # | 位置 | 现象 | 证据 / 影响 | 建议 |
| --- | --- | --- | --- | --- |
| 1.1 | `prompts/history/assistant.py:12-13,24-52,68-80` + `agent/generation/decision.py:15-27` + `agent/generation/constants.py:19-25` | 宿主把助手的真实回复压缩成 `过往发言（整体表情 …）：…` 这种"阅读记录"格式塞进历史，同时又必须写 `_is_history_reading_record()` 去检测"模型把宿主自己的格式抄回来了"，并准备一条专门的 `GENERATION_HISTORY_RECORD_FEEDBACK` 让它重写 | 同一份数据一半是宿主产物、一半要当作模型输出处理。格式一变就要同步改检测器和提示词两处，且失败表现是"静默重试"而不是报错 | 让历史记录的渲染与识别共用同一个 renderer/token（例如用固定的、不可能被模型自然产出的哨兵前缀），把"这是宿主注入的"变成结构事实而不是靠正则识别 |
| 1.2 | `agent/generation/decision.py:74-160,243-284` | 宿主已经用标准 JSON 解析拿到了归一化结果，却再写 `_raw_json_has_external_text`、`_raw_tool_call_is_pending` 去重新扫原始文本；`_is_deliverable_parse_recovery` 还要求 `json.dumps(speech)` 必须字面出现在 raw 里，否则判定"不可交付" | 结果是自己不信任自己的解析器：一旦 speech 里包含会被转义的字符，或换行/空白被重排，就会出现"其实有答案却判为不可交付"的假失败 | 让解析器在解析时同时返回"是否截断 / 是否含外部文本 / 是否含 pending tool_call"三个结构化事实，取代事后反扫 |
| 1.3 | `memcore_integration/writes/turns.py:751-803` + `agent/generation/failures.py:97-102` + `engine_services/tool_trace.py:273-313,363-408` | `_safe_memcore_failure_code` 在两个模块里各有一份相同实现；同一个 reason/detail 会先被生产方净化一次，再被 `_attach_nonfatal_memcore_failure` 净化一次 | 结果是"已经符合白名单的值还要再判一次"。两处实现一旦漂移，同一字段在两个视图里会变成不同的码 | 抽到一处共享实现；净化只在写出边界做一次 |
| 1.4 | `engine_services/tool_trace.py:363-408` | `_configured_tool_trace_secret_values()` 每次调用都遍历 `vars(config)`，按名字里含 `TOKEN/SECRET/PASSWORD/...` 收集所有长度为 8+ 的字符串，然后在工具证据的自由文本里做字面替换 | 这是宿主不信任自己的配置对象、也不信任自己的输出。函数注释自己承认会误伤（"Token = LexToken"这类文本会被改掉），而工具结果正是模型后续复现动作的唯一证据；另外这是每次 trace 都重算的 O(config) 扫描 | 改成启动时算一次并缓存；只对确实来自凭据字段的值做替换，且把"被脱敏"标记进证据而不是静默改写文本 |
| 1.5 | `host/security/deployment.py:67-99,130-153` | webhook 同时接受自带头、`x-akane-webhook-secret`、以及 `x-signature: sha1=…` 三种校验；`AdminWriteAuth` 又保留 `local_compatibility()`（`require_token=False` + 回环免 token） | 部署配置里其实只定义了一种绑定方式，但代码对"到底是谁在调用"始终留三手 | 把已配置的校验方式作为唯一路径；兼容分支如果确无调用方就删掉，而不是长期并存 |
| 1.6 | `memcore_integration/projection/request_observation.py:73-116` | 记录请求投影时，先查一次"是否已终态"；写失败后又捕获 `projection_immutable_conflict`，再查一次同一函数，只有拿到"精确终态重放"才放行 | 这是对自家存储的提交竞态做二次取证。方向本身没错，但两次 query + closure 复用的写法让调用点很难读 | 保留语义，改成 store 层一个原子的 `record_or_replay()` 返回枚举结果 |
| 1.7 | `agent/generation/failures.py:30-69` + `agent/subagents/recovery.py:8-20` | 两套独立的错误字符串分类：`_provider_error_is_timeout/_provider_error_is_rate_limited` 与子代理的 `model_failure_reason`，都对同一批底层字符串做正则猜测，且分类集合不一致（如 `502/503/504`、`context length` 只在其中一处） | 同一个供应商错误在主回合和子代理里可能被归成不同类别 | 抽一个共享的 provider error taxonomy |

## 3. 带幻觉的 fallback 链路

### 3.1 链路全貌（确认存在四层）

`agent/generation/stream.py:85-220` → `agent/generation/fallback.py:26-102` → `agent/generation/recovery.py:81-166` → `agent/generation/failures.py:71-92`

1. 流式请求（最多 `CHAT_MODEL_DECISION_MAX_ATTEMPTS` 次，`agent/generation/policy.py:26-28`）；
2. 传输失败 → 等价的非流式请求 → 再失败 → 去 cache 的 nonstream 请求；
3. 仍不可交付 → 同一上下文里的"纯文本恢复" `_recover_generation_plain_text`（关掉工具、不要求 JSON）；
4. 全部不可达 → 宿主终态 `_final_service_failure_output`。

链路本身是合理的，但**每一层都会重新判定"这次输出算不算交付"**，而判定依据是上一节 1.2 那套事后反扫；任何一层判错都会把已经成立的答案往后推一层，或把一次真实回答压成"服务不可用"。

### 3.2 宿主自撰的第一人称台词（命中）

`agent/generation/failures.py` 里有四条宿主自己写的"角色台词"：

| 位置 | 台词 | 是否会被当作角色回复发出 |
| --- | --- | --- |
| `failures.py:78-92` `_final_service_failure_output` | "我这边服务暂时不可用，这次没能完成回复。请稍后再试一次。" | 否。带 `_transient_final_failure`，`channels/qq/turns/streaming.py:346-350` 会把它清空，改由 `:396-418` 发一条系统口吻的"这次没有形成可交付的文字结果…" |
| `failures.py:104-129` `_memcore_projection_failure_output` | "这次上下文没有完整衔接成功，我先不在证据有缺口的情况下乱答。" | 否，同上 |
| `failures.py:133-154` `_multimodal_unavailable_output` | "我这边暂时没有可用的识图模型，直接看不了这张图。你可以先用文字描述一下…" | **是。这条没有 `_transient_final_failure`**，`streaming.py:346-350` 不会清空它，`render_reply_messages(frame)` 会把这段宿主写的文字当成模型回复发出去 |

### 3.3 顺带发现：宿主兜底绕过了"表情是否由模型选择"的既有约定

`agent/generation/recovery.py:78` 与 `:164` 两条恢复路径都显式写了 `_emotion_model_authored = False`，`channels/qq/turns/streaming.py:459-465` 正是靠这个标记决定"不要按宿主默认表情发表情图"。

但 `_multimodal_unavailable_output` 没有这个标记，却带了 `"emotion": "neutral"`；`_final_service_failure_output`、`_memcore_projection_failure_output` 也没有这个标记（它们靠 `_transient_final_failure` 走另一条抑制分支，所以目前不出问题）。

后果：多模态不可用这条路径下，宿主自己填的 `emotion` 会被当成"模型选的表情"，`streaming.py:466-494` 有资格据此发送表情图。

另外这三个兜底用的 `emotion` 值（`concerned` / `neutral`）都不在当前 QQ 角色包的稳定 id 列表内——是否被 `normalize_emotion_output` 兜住取决于资源清单实现，**这一点我没有在一处完整确认，标为待核**。

建议：所有宿主自撰输出统一补 `_emotion_model_authored=False` 与同一个"非模型输入"标记；不要给兜底文案配具体表情。

### 3.4 另一处有幻觉味道的地方

`agent/generation/recovery.py:168-190` 的"【已交付句子】"反馈会把已经流出去的句子回灌给模型，并要求它"不要重复、不要否认"。这在机制上是对的（避免用户看到重复），但它把"用户已经看到什么"这一事实交给了模型去理解——如果模型没有遵守，用户就会看到第二遍。同一约束更适合由交付层做去重，而不是靠提示词。

## 4. 复杂化表达（可读性）

| # | 位置 | 原来该有多简单 | 现在有多难读 |
| --- | --- | --- | --- |
| 4.1 | `agent/generation/decision.py:30-56,74-160` | "这段文本里有没有 JSON 之外的正文 / 有没有待执行的工具调用" | 手写了一个带 `depth / in_string / escaped` 的字符级扫描器 `_json_structure_tokens`，再在其上手写"只在 depth==0 的 `{` 处试 `raw_decode`"、"只在 depth==1 读根键"等规则。约 90 行只为一个布尔判断 |
| 4.2 | `agent/generation/stream.py:85-285` | "多试几次，失败了就换传输" | 单个函数 200 行，`delivered_before / units_before / retry_feedback / transport_failures / nonstream_transport_failure` 等状态散在循环内外；`_finish_generation_stream` 的条件（`:257-261`）是一个三项 or 的复合判断，读起来要靠注释才能跟上 |
| 4.3 | `channels/qq/turns/streaming.py:346-449` | "发送最终文本和附件" | `reply_messages / unsent_reply_messages / streamed_messages / deferred_stream_messages / delivered_reply_messages / tool_delivered_messages` 六个近似同义的集合同时参与判断；`:399-409` 是五子句布尔；`:361-366` 的分支还专门处理"不要多发一条矛盾气泡" |
| 4.4 | `replies/normalization.py:32-195` | "把模型输出规整成当前客户端认识的字段" | 一个 160 行的直线过程：几十次 `pop / setdefault / if capability` 交错，中途还夹着 `persona`、`character`、`scene`、`choices`、`memory_metadata` 五套归一化，任何字段归谁都看不出边界 |
| 4.5 | `channels/qq/validation.py:104` | "默认值不在集合里就退回 text" | `fallback = "text" if default == "auto" else default if default in QQ_REPLY_MODES or default == "" else "text"`——一个嵌套三元表达式，其中 `default == "auto"` 分支与别名表里的 `"auto" → "text"` 语义重复 |
| 4.6 | `channels/qq/inbound/router.py:44-130` | "先判断这条消息要不要回" | 连续五段 `context = replace(context, should_respond=…, reason=…)`，每段都改写同一个 dataclass，最后一句才决定走被动记录还是回话；中间还穿插插件与定向对话分支 |
| 4.7 | `execution/policies/pipeline.py:91-109` | "取这次执行的结果状态" | `_outcome` 用四层 `isinstance` 鸭子类型阶梯（`CapabilityResult` / `ToolExecutionResult` / `dict` / 兜底 `getattr`）从任意形状里猜状态 |

## 5. 无意义 / 重复的校验

| # | 位置 | 重复了什么 | 说明 |
| --- | --- | --- | --- |
| 5.1 | `agent/generation/failures.py:97-102` 与 `memcore_integration/writes/turns.py:773-778` | `_safe_memcore_failure_code` 两份完全相同的实现 | 同名同正则同 fallback |
| 5.2 | `tools/handlers/attachments.py:127,405,475,554` | `_normalize_kind` 同一个别名映射在本文件里定义了四次 | 另有 `materials/management.py:365`、`materials/ingest/file_storage.py:142` 两份同义实现 |
| 5.3 | `agent/generation/policy.py:26-28` | `_generation_max_attempts(generation_context)` 第一行 `del generation_context` 后直接读 `config` | 参数是死的，但 `stream.py:90`、`sync.py:75` 仍必须传 |
| 5.4 | `agent/generation/stream.py:43-46` 与 `sync.py:42-45` | 同一段"多模态不可用就直接返回兜底输出"的 4 行分支各写一遍 | 两条传输路径共用一个判据却没有共用代码 |
| 5.5 | `agent/generation/failures.py:156-158` | `_is_multimodal_unavailable_target` 重新从字典里读出 `status == "unavailable"` | 这个字典正是同一模块 `:149` 刚写进去的 |
| 5.6 | `memcore_integration/writes/inputs.py:44-64,157-174,175-191` | 三段近乎相同的 mention 归一化（`[:16]`、去重、`[:160]` 截断），分别用在 forward 节点、被引用消息、被 @ 列表 | 同一规则写三遍，字段名还不同（`display_name` vs `actor_display_name`） |
| 5.7 | `engine_services/tool_trace.py:386-396` | 每次调用都重新扫描 `vars(config)` 收集"看起来像密钥"的值 | 见 1.4；属于"每次都重新做一遍同样的推导" |
| 5.8 | `computer_use/validation.py:12-23,28-30` | `schema_error` 在递归时逐层校验 `known`/`required`/`properties` 一致性 | 契约由宿主静态定义、不在运行时变化，逐节点重算属于过度防御；`_declared_fields` 也是每次根调用重算 |

## 6. 建议处理顺序

1. **先修 3.2 / 3.3**：给 `_multimodal_unavailable_output` 补上与其余两条一致的"非模型输入"标记，并去掉宿主兜底的 `emotion`。这是唯一一条会让用户拿到"角色说了一句它没说过的话"的路径。
2. **再收 1.3 / 5.1 / 5.2**：把重复的 helper 合并到单一实现，成本低、立刻消除漂移面。
3. **然后动 4.1**：让解析层直接产出"截断 / 外部文本 / pending tool_call"三个事实，替换掉手写扫描器。这是可读性和 1.2 假失败风险的同源头。
4. 4.2 / 4.3 / 4.4 属于结构性重构，建议按子系统开发地图单独开执行单，不要在修 bug 的改动里顺带做。
5. 1.4、1.6、5.7 属于"边界收紧"，可与安全审查一并处理。

## 7. 明确未做的事

- 没有修改任何生产代码，本轮只读。
- 没有运行测试、没有重启进程、没有接触 QQ 或真实供应商。
- 没有覆盖：`materials/ingest/*` 与 `browser/*` 的完整分支、`voice/*` 实时链路、`plugins/*`、`scene/*`、`desktop_pet_next`（Rust/Tauri 侧）。
- 标为"待核"的项：兜底 `emotion` 值是否被角色包表情契约兜住。
