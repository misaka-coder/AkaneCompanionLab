# QQ 主动唤醒开发实测验收

最新状态：初次审查与塞西莉亚修复记录保留在下方；2026-10-18 的补充复核及修复见[本轮复核与修复](#本轮复核与修复)。用户已确认真实私聊可以主动唤醒，普通成功链路已有实际投递记录；补充边界通过离线回归验收，本轮没有重启或向 QQ 发送消息。

核对日期：2026-10-18，北京时间。审查基线为 `c06b1619`，被审查提交为 `a9da9279`、`2746f685`、`4543f94d`。本次只审查、隔离复现及记录，没有修改这三个提交的业务实现，也没有重启或向 QQ 发送测试消息。

## 结论

工具执行、长任务续接和文档建设确实发挥了作用；实现已有完整的模块骨架，但**尚不能按“方案 v2 全部落地”通过功能验收**。原有 38 项新增测试通过，额外隔离探针复现了八个边界问题，集中在触发状态、完成结算和规则作用域。

真实 QQ 唤醒仍未验收：运行中的实例数据库没有 `initiative_*` 表，说明这批源码尚未在该实例初始化。不要把代码接线、离线测试或健康检查写成已经收到过主动消息。

需求依据是本轮私聊约定与[方案 v2](qq_proactive_initiative_plan_v2.md)：宿主实现、QQ 私聊、每会话开关、模型自行管理规则、条件边沿触发、失败不消耗、正常语音协议、提醒与决定保留记忆；用户还明确接受了第 9 节的规则到期能力，并要求维护地图与关系卡。

## 需要修复的实现问题

### 1. [P1] 持久条件触发后不能重新武装

- 复现：建立持久规则 `hunger < 30`；饥饿 20 时触发并结算；恢复到 40 再降到 20，第二次应触发，实际 `fired=0`。
- 原因：[evaluation.py](../companion_v01/initiative/evaluation.py) 的 `evaluate_trigger` 能算出恢复后的 `latched=false`；但 [scheduler.py](../companion_v01/initiative/scheduler.py) 的 `tick` 对不匹配结果直接 `continue`，没有保存这次解除锁存。持久状态仍是 `latched=true`。
- 修复方向：区分实际观察到条件恢复、事实缺失和唤醒失败；在确认恢复时持久化解除锁存，成功结算后才消耗触发。不能只改纯求值函数的测试。

### 2. [P1] 失败回复仍然消耗一次性规则，结算也早于实际发送

- 复现：向真实 `InitiativeOutcomeMixin` 传入带 `_transient_final_failure=true` 的失败回复；规则实际变为 `fired`，`fire_count=1`，预期保持 `armed/0`。
- 原因：[outcome.py](../companion_v01/initiative/outcome.py) 只检查 `speech` 和 `_deliberate_silence`，没有区分生成失败、取消和正常完成。
- 另一处交接问题：[finalization.py](../companion_v01/agent/turns/finalization.py) 的 `_prepare_completed_output` 已经调用结算；此时 [QQ streaming](../companion_v01/channels/qq/turns/streaming.py) 尚未完成实际投递。后来发送失败，也没有撤销或延后该规则结算的路径。因此“生成了正文”被提前当成“说出口”。
- 修复方向：模型失败/取消不结算；开口结果以渠道真实交付回执为依据，正常沉默以明确完成的沉默结果为依据。决定记录和规则推进需保持一致，避免一边写成功、另一边失败。

### 3. [P1] 渠道和角色的规则归属没有隔离完整

- 桌宠/QQ 复现：分别用 `desktop_pet` 和 `qq_text` 的真实 `ToolExecutionContext`，同为主人共享 `master` 身份。桌宠写下的规则可在 QQ 列出，并由 QQ 调度器唤醒一次，预期为 0。
- 多角色复现：只开启角色 A 的开关，角色 B 的开关关闭；同一会话中 B 有一条到期规则，A 的轮询仍提交了 B 的规则。
- 原因：[工具 handler](../companion_v01/tools/handlers/initiative.py) 的通用规则操作只传 profile/session；[Store](../companion_v01/store/initiative.py) 的 `list/get/update/delete` 也未按角色过滤。调度器的 scope 虽有角色、开关也按角色存储，随后却跨角色取规则。工具又同时在桌宠和 QQ 暴露，而调度器仅靠 `session_id == master` 或 `qq_pri_*` 判断来源。
- 修复方向：在规则、开关、读取和修改中保留可信渠道及角色归属；不要通过拆开已经共享的私人 MemCore 会话来绕过规则归属问题。

### 4. [P2] 组合条件中的时间触发永远不到期

- 复现：`all(timer(after_minutes=1), hunger<30)`，饥饿一直为 20；一小时后仍不触发，保存的 `due_at=0`。
- 原因：`initial_due_at` 只处理根节点 timer/clock；组合节点返回 0。`evaluate_trigger` 又把根的同一个 `due_at` 传给时间子节点，而 `_time_ready` 要求它大于 0。
- 修复方向：明确每个时间子条件的到期语义，覆盖 any/all 与嵌套组合，不能只证明条件子节点的组合可用。

### 5. [P2] 排队超过 15 分钟会重复唤醒

- 复现：到期规则第一次提交返回 `queued`，尚未运行或结算；902 秒后再次 tick，同一规则被提交第二次。
- 原因：`_inflight` 仅保留时间戳，`_expire` 超过 900 秒便无条件删除；没有核对既有队列条目是否仍在等待。提交也没有填写可跨重启识别同一次触发的 `idempotency_key`。
- 修复方向：复用现有请求/队列的状态和幂等身份，判断同一次触发是否仍被受理；不要通过增加每日上限来掩盖重复投递。
- 相关待补边界：关闭开关、删除或修改规则后，已经排队的唤醒仍携带旧快照；当前实际执行入口没有重新核对规则是否仍有效。这一项已核对源码，但未进行真实 QQ 排队验收。

### 6. [P2] 第 21 条规则可能永久轮不到

- 复现：最早的规则一分钟后到期，后面再建 20 条一百分钟后到期的规则；一分钟后 tick 只检查最新 20 条，`evaluated=20/fired=0`，漏掉已经到期的旧规则。
- 原因：每次按创建时间倒序固定取 20 条，没有分页或轮转。scope 查询另有固定 50 项限制，也没有继续翻页；本轮实际复现的是单会话 21 条规则的情况。
- 修复方向：有界分批读取可以保留，但需要继续推进读取位置或按到期条件筛选，不能把单页大小变成规则执行上限。

### 7. [P2] 接受过的规则到期能力只留下了字段

- 复现：Store 中规则的 `expires_at` 已早于当前 tick，仍然唤醒一次。
- 原因：工具 schema、handler 和 service 没有暴露 `expires_at`；调度器也没有消费 Store 中已有的到期字段。
- 修复方向：补齐可配置、可查询和可执行的到期链路，或明确缩减交付范围，不能继续声称 v2 第 9 节已全部实现。

以上八次隔离反例中，第 3 节包含渠道和角色两个独立复现。所有写入只发生在临时目录的真实 `MemoryStore` 中；调度、求值、规则服务和结算使用生产实现，外部事实读数与 QQ 提交使用可控的边界替身。另用真实 `CareRuntimeStore.snapshot_for_client` 核对了养成快照，饥饿、精力和好感均能正确进入 `build_facts`；本轮没有发现该快照接口不匹配的问题。

## 工具调用轨迹

| 范围 | 实际记录 |
| --- | --- |
| 01:32:13–01:41:02 第一开发轮 | 94 次工具调用：55 exec_run、18 workspace_write、17 workspace_patch、4 exec_status |
| 01:43:09–02:08:29 主开发轮 | 249 次：166 exec_run、13 workspace_write、52 workspace_patch、18 exec_status |
| 主开发轮结果配对 | 249 个调用均有对应结果，没有孤立调用或结果 |
| 并行 | 执行耗时日志覆盖全部 249 次，实际最大重叠为 2；原生调用索引显示 29 轮带第二个调用 |
| 返回 ID 后续查 | 18 次 exec_run 先返回 running，随后有 exec_status 查询 |
| 主开发轮本地准备 | 221 次，中位数 334.2 ms，最大 541.7 ms |
| 模型 | 该时间窗日志为 deepseek-flash |

工具执行期间的真实失败仍返回给了模型，包括不存在的路径、错误的 git 参数、无改动补丁、测试失败、重复关系编号和文档坏链接。模型随后读取反馈修正，没有证据表明系统隐藏结果或假报修改成功。

效率还有改进空间：主轮结果中有 5 项 `error`、20 项 `failed`，部分是反复写没有增删行的补丁或猜文件名。部分回执对应同一后台检查的最终结果，不能把失败回执数量当成独立业务故障数。

明确要求不再开子代理之后的开发轨迹中，没有子代理派发。她为定位测试失败建过一个临时 HEAD 基线 worktree，随后移除；它用于复现，不是另一个开发分支。

本轮也没有生成中途汇报正文：221 条模型流耗时记录中，只有最后一次 `text_chars>0`。因此“中间埋头执行”在这轮首先是模型没有输出正文，不能据此判断 QQ 丢掉了中途回复。

## MemCore 实际发生了什么

匹配主人私聊 namespace 的日志和 `working_compaction_segments`，不能把同时发生的群聊压缩混进来。

| 时间 | 机制 | 证据 |
| --- | --- | --- |
| 01:43:35 | 普通历史摘要成功 | 普通摘要 generation=107，账本投影 69,756→16,233；raw 55,917→0 |
| 01:55:24 | 一次工具轮压缩 | `working_status=committed`，`working_mode=cards_summary`，触发阈值 200,000，请求输入估算 200,165 |
| 同一次工具压缩 | 两个片段 | 分别覆盖本轮 01:43:14–01:43:30 的 10 条来源及 01:43:36–01:55:00 的 274 条来源；均属于同一开发轮，不是两个独立触发 |
| 02:08:29 | 终局工具投影 | settlement 账本估算 198,383→39,302；这是终局账本，不能当成最后一次供应商请求的输入量 |

工具压缩的账本投影为 149,503→43,303，记录节省 106,200；另外记录了 `card_input_estimated=65,681`。这些是不同计数面。触发使用宿主请求估算，`input_reported=0`，本轮不能宣称供应商报告了精确 200,165 token。

两份工作摘要保留了当前目标、已修改文件、尚未提交/未重启、未完成的文档检查和测试、`work_task_active` 缺口、下一步真实验收项。压缩后模型继续约 13 分钟，取回检查结果、修正文档链接、继续测试并提交；没有出现任务中断或转向另一个功能。

压缩后确实重读了 finalization、composition、evaluation 等文件；但部分边沿/组合求值缺陷早在第一阶段就已提交，先于这次工具轮压缩，不能把这些实现错误归因于摘要。她的“骨架没丢、细节要重查”有轨迹支持；“经历好几次工具轮压缩”没有日志支持——准确说是一次普通摘要、一次包含两片段的工具压缩，以及一次终局投影。

普通摘要成功日志发生在该工具轮早期。本次没有保存当时完整的供应商请求前缀，因此不能单凭该日志断言前缀被替换或缓存被破坏；若要验证同轮冻结，需进一步对照请求快照，而非根据摘要完成时间猜测。

## 文档维护情况

做到了：

- 实际读取 AGENTS.md、开发文档规范、部分模块地图和关系卡。
- 新建 initiative 模块地图与 7 张模块实现卡，另补 Store、工具定义、handler 共 3 张卡。
- 更新 agent、bots、QQ、conversation、engine、prompts 等交接处的相关卡片，以及 Store/tools 地图。
- 检查器曾指出卡片标记、编号重复和坏链接；轨迹中能看到这些问题被逐项修正。

仍有缺口：

- 新增顶层模块，却没有更新 [后端总入口](../companion_v01/README.md) 和 [PROJECT_MAP](PROJECT_MAP.md)，不符合新增模块的导航约定。
- 当时 store/core 卡的 R01 仍列旧的 mixin 清单，没有 initiative；新卡却引用它作为装配说明，反向导航未补完整。现行装配与数据库约束见 [Store 地图](../companion_v01/store/README.md#database)。
- 部分卡片把“走到 finalization”描述成“真实说出口、失败不消耗”，与本轮隔离反例不符；不能因为结构检查通过就信任这些行为结论。
- service 卡称调度器复用“同一个实例”，实际 tools/assembly 和 bots/assembly 分别构造服务，共享的是 Store。
- v2 仍标为“提案，仍未动代码”，缺少与已交付阶段/未完成边界的对应说明。

这说明她确实维护了文档，但维护质量还没有完整达到约定。修复时覆盖更新受影响的语义和交接即可，无需重写所有卡片或追加每次修改流水。

## 验证记录与边界

- 新增功能测试 38 项通过：`tests.test_initiative_rules`、`tests.test_initiative_rule_tool`、`tests.test_initiative_scheduler`。
- 主线/装配/QQ/wire 相关测试 114 项运行，109 项通过、5 项错误。错误均来自 `test_qq_plugin_runtime_wiring` 的 AST 测试夹具缺少 `ModelServiceConfiguration`；测试文件及被抽取的 `host/application.py` 在本次三个提交中均未改动，不作为这批新增功能的回归证据。
- 本轮 `test_tool_exposure_wire` 的 30 项通过，另一次针对她当时失败的 `test_openai_recovery_stream_False` 也通过。她当时确实在临时 HEAD 基线复现过该用例失败，但该 HEAD 已包含前两个 initiative 提交，且当前结果不同；不能泛称所有 wire 失败都已在完全未修改的功能基线证明无关，差异原因本轮未定位。
- 全库文档检查当前有 2 项错误，均是任务开始前已存在、未跟踪的 `_render_svg.py` 和 `_libs/resvg_py/__init__.py` 缺卡；本次提交的文档没有新增失效链接/锚点等结构错误。保留这些无关文件，没有为了检查通过删除它们。
- `git diff --check c06b1619..4543f94d` 通过。
- 8 个额外反例和 1 个真实养成接口核对在临时数据完成；临时探针用后移除。
- 未改 `.env`、生产数据库或开关，未向 QQ 发送主动消息，未重启。真实投递、语音和排队关闭/撤销的端到端验收仍未完成。

建议顺序：先修规则状态、失败/交付结算和渠道/角色归属，再处理组合计时、队列去重、分页与过期；同步补最小的行为测试和失真的文档。完成后再加载到实际实例，用短定时、恢复后的条件触发、沉默、发送失败和关闭后仍有排队项这些场景验收。

---

## 处理记录（2026-10-18 03:00 补写，逐条对照本轮修复）

本节只记录“验收意见 → 实际改动 → 可复跑的证明”，不改上文原始结论。

| # | 验收意见 | 本轮处理 | 证明 |
|---|---|---|---|
| 1 | 持久条件触发不能重新武装 | 边沿锁存在求值后按路径写回；投递失败或排队项丢失时 `clear_initiative_rule_latch` 清回；恢复后再跌破可再次触发 | `tests.test_initiative_scheduler` 的持久条件二次触发、失败不消耗、丢失项重试 |
| 2 | 失败回复仍消耗一次性规则，且结算早于真实发送 | 结算从 `agent/turns/finalization.py` 移到 `channels/qq/turns/runner.py`，按真实投递回执分类 `spoke`/`silent`/`failed`；`failed` 走退避 + 释放锁存，不推进规则 | `tests.test_qq_initiative_delivery`（投递成功才 fire、传输失败保持 armed、普通回合不产生决定） |
| 3 | 渠道/角色归属未隔离 | 规则增加 `channel`，开关主键含 `channel`；只开某个角色时其他角色的到期规则不再被提交；工具层对群聊与未知客户端直接拒绝 | `tests.test_initiative_rules`、`tests.test_initiative_rule_tool`、`tests.test_initiative_scheduler` 的隔离用例 |
| 4 | 组合条件里的 timer 永不到期 | 到期表改为按 `any`/`all` 路径化（`0`、`0.1` …），`initial_due_map` / `advance_schedule` / `earliest_due` 统一计算，子节点不再被要求 `>0` 的根值 | `tests.test_initiative_rules` 的组合定时用例 |
| 5 | 排队超 15 分钟重复唤醒、无跨重启幂等键、关开关/改规则后仍执行 | 去重改为读 `initiative_decisions` 的 `pending` 行 + `inbox_store` 条目状态；提交带 `idempotency_key`；执行前用 `revision`、开关、过期时间复核，不成立即 `superseded` | `tests.test_initiative_scheduler` 的排队去重、超时判定、改规则/关开关作废用例 |
| 6 | 第 21 条规则轮不到 | 作用域与规则都改游标分页（`SCOPE_PAGE_SIZE`/`RULE_PAGE_SIZE`，各有上限），工具 `list` 支持 `offset` | `tests.test_initiative_rules` 的 23 条规则分页用例、`tests.test_initiative_scheduler` 的超一页仍触发 |
| 7 | `expires_at` 未暴露未消费 | 工具新增 `expires_in_minutes`（0 清除），`project_rule` 输出 `expires_at`，调度器每轮 `expire_initiative_rules` | `tests.test_initiative_rule_tool`、`tests.test_initiative_scheduler` 的过期不唤醒 |
| 8 | 文档缺口 | 补 `companion_v01/README.md` 与 `docs/PROJECT_MAP.md`；`store/core.md` 的 R01 mixin 清单加 initiative；重写 outcome/scheduler/service 三张卡，删除“走到 finalization 就算说出口”和“复用同一 service 实例”的错误表述；plan v2 状态改为已实现并补落地对照 | `python scripts/check_backend_documentation.py` 仅剩两项既有缺卡 |

补充处理（不在原八条内，但同一批工作暴露的真实缺陷）：

- `HostJobTurnIntent` 增加 `turn_kind`/`initiative_rule_id`/`initiative_fire`，`plugin_turns` 改为透传，使主动回合走既有准入而不是新开权限路径。
- 新增旧库升级路径 `store/migrations.py::_initiative_columns`，避免已运行实例停留在没有 `initiative_*` 表的状态。
- `decide` 先就地结算同一唤醒的 `pending` 记录，避免一次主动留下两条理由。

本轮真实执行结果：`tests.test_initiative_rules`（25）、`tests.test_initiative_rule_tool`（11）、`tests.test_initiative_scheduler`（30）、`tests.test_initiative_upgrade`（2）、`tests.test_qq_initiative_delivery`（3），加 `tests.test_store` / `tests.test_bot_runtime` / `tests.test_bot_runtime_boundaries`，合计 134 项通过。

仍未完成（不宣称）：未安装、未重启、未在真实会话里发出一条主动消息；`work_task_active` 在 QQ 侧仍无宿主来源；`tests/test_tool_exposure_wire` 的个别失败在干净 HEAD 同样失败，属既有基线，本轮未定位根因。

## 本轮复核与修复

复核基线为 `473f78ce`，主动规则修复来自 `14b5d7cc`。用户确认真实私聊可主动唤醒；只读日志与宿主数据库也对上一次 10:26:12 创建、10:26:26 结算为 spoke 的记录。这证明普通成功主链可用，不代表以下边界已经覆盖。

原有相关 98 项测试全部通过，但额外 11 项生命周期反例全部失败。随后修复并将新回归扩展到 22 项，覆盖真实 Store、服务、求值器、调度器、工具 handler 与投递结算；只替换模型/QQ 等外部边界，不调用外部模型或发送消息。

| 范围 | 已复现的问题 | 当前处理 |
| --- | --- | --- |
| 备注与投递 | decide 提前把 pending 变成 silent，真正回执无法再推进 once 或持久规则；省略编号还可能选到另一条排队唤醒 | decide 只补当前决定的备注，handler 透传宿主回合身份；真实回执原子结算，实际沉默保留理由，传输失败仍记失败 |
| 定时与组合 | 默认一分钟轮询下一分钟持久 timer 不再触发；每日时刻忽略已存的首个 due，创建在今日时刻之后仍立即触发；any 根节点为真遮掉其他新事件 | timer/clock 使用路径化 due；条件按各节点边沿，时间按各期到期事件；保存观察到的假值，无需额外一轮假值轮询才能重复定时或识别另一个条件 |
| 版本与旧回执 | 回合内改规则后，旧投递覆盖新版的 state、due 和边沿；旧失败可影响新规则重试 | 决定按 ID 幂等记录真实结果，规则推进/边沿写回只接受对应 armed 版本，失败退避也按规则号和版本分开 |
| 未消耗的触发 | 关闭后作废唤醒、再开启，或仅修改理由后，旧锁存让规则一直不响 | superseded 与释放同版本边沿同事务；编辑 pending 规则时在递增 revision 的同一事务解除旧锁存，旧回执不能回写新边沿 |
| 不可读状态 | 开关读失败默认 enabled；pending 读失败当成空；inbox 读失败当成任务丢失 | 开关未知不放行，pending 未知让该次轮询失败，inbox 未知保留 pending；引用签发失败也释放未消耗边沿后退避 |
| 分页 | 固定 500 条规则 / 1000 个作用域总上限使尾部永远轮不到；动态 armed 集合用 offset 会跳过消失作用域之后的一页 | 保留页面大小，去掉总数截断；规则与作用域均用排序键游标遍历至末页 |
| 开发文档 | finalization 卡仍称自身结算真实投递，Store 卡称只追加 spoke/silent、按时间戳去重，迁移卡称绝不重建表；handler 仍只写四个动作 | 同步模块地图及双侧关系卡，明确 pending 备注、原子结算、revision、真实调用点及旧库主键升级的实际行为 |

原子性也以失败反例验证：临时 SQLite 触发器让规则 fire_count 更新失败时，决定流水的结算同时回滚；恢复写入后仍可正确完成一次，重复回执不累加。旧根锁存格式保留读取语义，首次读取不会将已消耗条件再触发一遍。

最终验证（2026-10-18）：

```powershell
.\.venv\Scripts\python.exe -B -m unittest tests.test_initiative_rules tests.test_initiative_rule_tool tests.test_initiative_scheduler tests.test_initiative_lifecycle tests.test_initiative_upgrade tests.test_qq_initiative_delivery tests.test_store tests.test_bot_runtime tests.test_bot_runtime_boundaries tests.test_turn_mainline_contract
```

200 项通过。`git diff --check` 通过；文档检查 885 张卡、1178 条关系，无本轮新增错误，仍有两项既有未跟踪文件缺卡：`companion_v01/_render_svg.py` 与 `companion_v01/_libs/resvg_py/__init__.py`，保持原工作区不动。相关临时复现探针已删除。

本轮完成源码、工具说明和文档修复及本地提交，没有部署或重启。新增边界的真实 QQ 验收需在后端下次加载新版后进行；`work_task_active` 的 QQ 来源仍不在本轮范围。
