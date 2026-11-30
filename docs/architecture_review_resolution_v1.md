# 2026-11-07 架构审查整改与逐项审结

## 结论和范围

本轮按「模型选择下一步，系统可靠执行并提供事实」推进。**F1–F7 七项已复现行为缺陷全部修复；A2 消除一次重复解析、A5 修复发布准入前激活、A6 增加脱敏可追踪诊断。其余建议经过实际调用链和定向验证后明确保留或分期，不代表全部架构债已消除。**

在主工作区 `main` 继续，保留原有未跟踪的 `artifacts/` 与 `docs/our_story_from_beginning_to_now.md`。未推送、未重启运行实例、未触及真实付费模型/QQ发送/用户数据库。第一批前端构建和真实 Edge smoke 已完成；本阶段后端与测试改动不冒充原生桌面验收。

原审查报告及复验包保持不变；本文件是整改审结记录，不覆盖原始失败证据。编号以原报告为准：F4 是答案交接，F5 是待答列表（第一阶段个别口头进展曾互换简称）。

## 已落地的小切片

| 提交 | 范围 | 实际变化 |
| --- | --- | --- |
| `b42d90f0` | F6 | 动作只由真实 Native 工具载体裁定，不再以正文 DSML/tool_calls 关键词否定正常解释或强制重答。 |
| `f596679a` | F3 | 队列可重试冷却不撤销 Goal 续跑资格；真正终态失败仍撤权。 |
| `ffac844f` | F1/F2 | Broker 容量清理保留所有 in-flight 占位；重试要求明确只读/幂等、无 effects，未知契约和 effectful 空 effects 均不得重试。 |
| `78f4c725` | F4/F5 | 问题先按待处理状态筛选再分页；答案落库与会话交付分开呈现，失败可用原 answer/source ID 重试。 |
| `a3d94a18` | F7 | 设置命令以 operationId 独立结果事件确认，不再占用可合并状态快照的单槽；逆序、重复、迟到保护保留。 |
| `ce67300d` | A5 第一片 | 候选先 prepare，发布 busy/准入通过后再 health/activate，防止拒绝更新前已启动后台副作用。 |
| `9a23f91b` | A6 | Broker 两类派发异常保留 execution_unknown，增加随机关联 ID、执行器、保守阶段、类别及内建异常族；安全日志与真实模型反馈对应。 |
| `f8f85dc5` | A2 | 已准备绑定的 retain 仅负责生命周期，不再重解析一次目录；实测正常直调和 capability_invoke 的 resolver 由 3 次降至 2 次。 |
| `9d0ba5ae` | 测试契约 | PCUse guide 测试使用真实 ToolExecutionContext 与独立 instruction documents。 |
| `17558c10` | 测试契约 | 策略用例经真实按需准入路由，重试夹具显式声明只读，保留原业务断言。 |
| `96ffe2a5` | A3 验证加固 | 三 Bot factory 断言全部后补 jobs/store/continuation/provider 与终态 observer 引用一致。 |

A6 不记录异常正文、任意插件异常类名、堆栈、调用参数或会话身份。`policy_or_dispatch` 是诚实的阶段范围，不能将外层捕获异常武断定位为设备内部失败。诊断不授予重试权限，也不把未知改成未执行。原生设备、open_browser 与 server-local 的模型反馈均已核对。

A2 剩余一次现态核验不能删除：builtin/domain/权限/provider 没有统一撤销 epoch。最终 execute/admit 仍验证撤销及当前可用性，MCP runtime epoch、插件代际、桌端 lease 保持。没有新建缓存、第二能力表或猜测 TTL。此处计数是隔离真实 dispatch 的结果，未量测生产时延收益。

## 架构建议逐项审结

### A1：消费证明结构化——风险复验，跨 owner 分期；本轮不冒充已实施

`agent/completions/request_receipts.py` 仍从真实请求中的配对、首行状态和短引用重建证明，并重渲染历史结果比较。`ToolExecutionResult.trace_receipt` 是导航记录，不是宿主签发的 Job 终态事实；`engine_services/tool_trace.py` / MemCore 当前持久化也没有完整的终态观察 sidecar。因此只改 consumer 或存预裁剪 source IDs 会削弱重启、裁剪及 accepted→terminal 的边界。

可复验探针（交付包内 `completion_evidence_repro.py`）：冻结终态、重启、仅模拟当前 renderer 追加 presentation v2；历史原终态真实进入 provider 请求且获得有效回复，仍 `consumed=false`。这证实格式耦合存在**保守漏确认/重复提醒风险**，不是线上结果丢失证明。

落实顺序：

1. **生产端**：Jobs/execution/tool contracts 在观察当时签发内部终态见证，绑定 job/event/status/call/source/观察范围，沿原 trace metadata 持久化；accepted/running 不能事后升级。不另建第二完成账本。
2. **真实请求边界**：MemCore、model_runtime 和 observer 在 normalization、裁剪、配对隔离、provider 转码之后提供 surviving source/call/result 证明；独立 sidecar 不进入 prompt，每次 attempt 单独计算。
3. **消费端**：仅新可信见证切换结构化路径，旧历史隔离 legacy reader；有效回复后才提交消费，失败、取消、维护 capture、被裁掉和只有 accepted 均不消费。

需覆盖 Chat/Responses/Anthropic 转码、同文不同来源、跨 Agent、分页范围、renderer 漂移、重启和完整 idle 续接。不能先删全文校验再补证明。详细 owner/源码证据随包附 `A1_review.md`。

### A3：后端装配——保留受控两阶段绑定，增加引用一致性验证

真实链是 `engine.py` 建工具与 broker → `bots/assembly.py` 绑定插件 → `bots/bindings/conversation.py` 建队列/continuation → `bots/bindings/jobs.py` 绑定同一 store、运行器与 handler → runtime/lifecycle 启动。

jobs 需要已建 engine、subagent driver 与 run_command provider；conversation 需要 engine.store/goal；工具执行时读取这些后建服务。不是重复数据库，也没有本次证据证明 factory 返回前半装配对象已向用户开放。直接换构造顺序要同步重做实际依赖，万能 DI/binder 只会隐藏它们。本轮不加框架；对真实三 Bot factory 的后补引用一致性做测试加固。

### A4：前端控制器——验证保留语义，耦合治理另片

`application.js` 的身份 Proxy 对六身份字段写入立即 invalidate，捕获后仅比较 key 无法识别 A→B→A；现有 runtime smoke 覆盖旧慢错误不得覆盖当前健康状态。端口通过 descriptors 保留 getter，Object.assign 值复制会冻结 sending 等动态状态。chat↔bubble 等存在真实双向调用，不能机械拓扑重排。

静态注入图探针：23 个 wire 端口中 21 个在同一强连通分量，说明减耦值得做，但不等于逐条动态调用已覆盖。将身份规则移入 scope 工厂只能改善测试归属，不解决全图；本轮不做形式拆文件、全局 store/event bus 或合并各域 sequence/token。

### A5：插件生命周期——门控已修，增量复用有理由暂缓

`generations/candidate.py` 仍构建全部 enabled worker；底层 lifecycle 已能识别同一对象并跳过重复 activate、保留 scope 并仅退役退出者，所以不是重建管理框架的理由。

复用必须同时证明 digest、审批、配置和服务依赖闭包未变；显式 restart 必须强制新 worker。仅按 plugin_id 缓存会错过权限撤销/provider 变更。下一片应只改 builder 的未变对象复用，验收 provider 传递变更、后台只启动一次、单 service scope、显式重启和失败候选不 stop 保留者。**本轮没有声称已实现增量复用。**

### A6：异常诊断——已实施

见上述提交及 `test_executor_broker_diagnostics`。保持未知语义和原 ledger 重放，给模型及维护者足够的非敏感分类与同一关联 ID。

## 低优先候选审结

| 项目 | 结论与证据 | 后续触发点 |
| --- | --- | --- |
| C1 多套提示快照 | 验证保留各自生命周期。`prompts/context/snapshot.py` 冻结当轮材料与契约；goals 读取权威 Goal、按双代际/配对边界放置；turn_requirements 只从本轮真实 user 来源重放。两者虽有相似锚点代码，但刷新条件、输入权威及恢复逻辑不同。35 项三组快照回归通过。 | 下一次修改快照生命周期时再提取最小共享锚点逻辑，保持旧请求不能覆盖新代、丢锚不猜位置、不能拆 Native 配对；不为“新鲜”反复改历史前缀。 |
| C2 content_card 内嵌 delivery_projection | 验证保留事务/CAS。`store/generated_files.py` 保护正文更新不擦除/注入私有投影；`materials/delivery_preparation.py` 输出安全事实，QQ material_projection 不决定 resend。不是第二发送台账。 | 有第二查询消费者或确需结构迁移时再分列/窄 typed helper；当前迁独立表会新增迁移/双写负担，不得删除未知/部分成功/迟到回调保护。 |
| C3 namespace 并行字典 | 验证保留不同事实：资源/路由/调度/只读观察不是可合并布尔状态。删除先 shutdown/cancel 和 epoch 失效，再清索引；已退休观察墓碑有查询语义。 | 生命周期下次变化先增加 owned 字段清理清单，再局部聚合 NamespaceState；不要把全局线程池、branch store、历史观察硬塞一起。未证实越权或泄漏。 |
| C4 五阶段执行策略 | 保留当前公开契约。`config.py` 默认 `[]`；未选择时 `pipeline.execute` 直接 dispatch，不跑五阶段。SDK 明确区分 schema 校验的 transform 与只改模型文本的 present，observe 失败不改执行事实。安装不等于选用。 | 不能从默认空配置推断线上没有使用者；本轮未读取/更改生产部署配置，也不删除公开 SDK。若产品决定弃用，先盘真实配置/插件、定义迁移与兼容边界。F2 的具体不安全重试已经修复。 |

## 验证与测试债

采用仓库已有 `.venv/Scripts/python.exe`，不安装/升级依赖。初次 PATH Python 缺 capcore、未进入用例，已明确改用兼容环境。`scripts/run_tests.py` 已为每模块创建真实临时空 `.env` 与隔离 data root，清除敏感环境变量并自动清理。另行直接运行 A1 探针时，初次设空 `AKANE_ENV_FILE` 仍回落默认 `.env`；最终已改传真实临时空文件路径再复验，输出一致。不能将 shell 后续 diff 成功掩盖先前测试失败。

第二阶段主审复验（组间存在重叠，不累加为全仓统计）：

- 最终合并状态一次复验 **97 项全通过**：下述 58 项中 PCUse 改跑完整 15 项，另加 instruction snapshot 6、exposure 20、assembly 5；包含所有本阶段产品小片及测试加固。使用同一 runner 的临时配置/数据隔离。策略主审额外复跑 falsy value/业务失败、只读重试、原生展示与远端派发 3 项通过。A1 双探针主审独立复跑输出与协作一致。

- 58 项全通过：Broker diagnostics 4、retention 2、tool clarity 6、PCUse 专属 outcome 7、retry safety 4、tool-turn snapshot 6、goal snapshot 15、turn-requirements snapshot 14。
- 后续 41 项全通过：完整 PCUse outcome 模块 15（含其导入的基础类 8）、独立工具说明快照 6、capability exposure 20。
- A2 协作 46 项通过：exposure 20、orchestration contract 9、foreground execution 14，以及 MCP 旧 revision、插件代际撤销、Broker live lease 各 1。
- A3/A4 协作：装配边界 4 + 三 Bot factory 1；retirement、screen-observation、45 模块 runtime check、runtime smoke 全通过。此前两项 smoke fixture 漂移已随 F7 修正，本阶段确认无新产品修复需求。
- C2/C3 协作 26 项通过：material delivery projection、MemCore compaction observation、shutdown，使用临时库，失败注入日志符合预期。
- A1 协作 55 项中 54 通过、1 失败（见下）；独立 renderer/inflight 探针已留可复验脚本。
- 第一阶段已验证的 82 项 Agent、57 项目标、问题与前端 94/54 项、插件 59 项及真实 Edge/build 见对应提交；含重复覆盖，不将这些数字相加宣传总通过数。

### 保留的未通过项和观察边界

`tests.test_tool_completion_restart.test_inflight_completion_is_not_consumed_until_its_next_actual_request` 仍要求当前轮请求两次，实际一次。新探针确认：晚到终态不在旧请求内、不会被误消费；原 lane 向 idle terminal callback 交接恰好一次且带正确终态，Job 仍 pending/unconsumed。fixture 回调仅 append 后返回 False，**并未执行下一次 idle 模型请求**。因此可以判定旧次数断言与当前接力契约冲突，不能只改 2→1 或宣称完整 idle 消费全绿。完整 idle 请求回归留在 A1 分期中。

PCUse 旧 guide 测试原用不完整 SimpleNamespace 且假设说明混在工具正文；已修测试使用真实 ToolExecutionContext 和独立 instruction documents，保留 MemCore 代际去重/投影测试，不为旧替身补产品兼容分支。

完整 execution_policies 首跑 18 项、14 失败，多数 helper 直接调用未声明按需工具，在策略之前即 tool_not_declared；不是这次 A6/A2 新引入的 14 个产品故障。已修测试 helper：真实 selection → route_invocation(capability_invoke) → source 为空的 Typed dispatch，不伪造 Native；music helper 同步。原空 effects 插件不具备只读契约，改用显式 `idempotency=read_only` 的实际测试 handler，保留原 wrapper/observe 阶段、次数和值断言，不放宽产品策略。最终协作完整 **18/18 通过**（含真实跨 worker 安装/启动），没有把被准入拦住的“没执行”误作策略验证成功。

## 不应删除的边界

真实 actor 与存储身份分离；精确参数授权和审批；执行前取消与热更新撤销；运行中幂等和 CAS；Jobs/Goal/Question 各自事实；accepted/consumed/delivered 分离；provider 续传签名及路线；旧响应不得覆盖新选择。没有用一个 sent 布尔值、模型自行记住不重试、猜测 Native 来源或默认成功替代这些机制。

## 尚未验收

真实 Tauri 事件运输和设备输入效果、真实插件外部后台副作用、真实 QQ/语音/付费模型、大规模全仓构建与全仓测试；A1 完整 idle 模型续接；A5 新增量复用（未实施）。本轮只承诺上述实际定向验证和本地提交。
