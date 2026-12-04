# 协作房间与 P2P 往来开发地图

房间是独立事件台账，不是 `scene` 房间、QQ 群或 `agent_message` 私聊。每个 [Bot](../bots/README.md) 持有一个 `engine.collaboration`，书桌 HTTP 与模型内置工具 `tool:agent_room` 共享领域规则；普通回复继续归原会话，绝不当成群消息或 P2P 记录。

| 要改什么 | 入口与约束 |
|---|---|
| 房间事务、区间可见性、游标及投递收据 | [service.py](service.py)、[models.py](models.py)；同库 WAL/DDL 在 [Store](../store/collaboration.py) |
| 精确参与者、工作头和改名展示 | [participants.py](participants.py)；由真实角色/工作会话坐标解析，使用现有 Jobs scope/child 索引，不按昵称授予权限 |
| 模型看到的群号、消息和引用 | [presentation.py](presentation.py) 负责展示；[routing.py](routing.py) 与服务/工具核验真实目标。群名只供辨认，`roomN` 在桌面空间内稳定。成员列表里的身份才可用于精确点名。 |
| 事务 Outbox 唤醒、串行前驱链与桌面防 QQ 外泄 | [wakes.py](wakes.py)；`room_wakes` 同写事务登记、重启幂等恢复，按 `posted`/`no_post` 结算 |
| 附件区间授权与下载鉴权 | [artifacts.py](artifacts.py)；按调用者 `[joined_seq, left_seq)` 校验，返回无宿主路径的 `grant_ref` 元数据 |
| 工作会话删除联动 | [lifecycle.py](lifecycle.py)；`begin_subagent_deletion` 同事务关闭活跃成员区间、取消待执行 wakes 并移交房主或归档空群 |
| 模型内置工具与动态曝光 | [rooms 定义](../tools/definitions/rooms.py)、[rooms 处理](../tools/handlers/rooms.py)；默认 `on_demand`，活跃群/房间唤醒新回合自动原生曝光（尊重 `manage_tool_exposure` 覆写） |
| 书桌请求字段、短凭据适配 | [workbench_collaboration](../routes/workbench_collaboration.py)；成功响应、资源下载和业务错误均不缓存 |
| 运行中收件 | [Agent 回合](../agent/README.md)：首轮和工具批次后的请求边界；成功请求才确认，不走 steering 或 Agent mailbox |
| 全局直接往来 | [p2p_index.py](p2p_index.py)；原准入/送达仍由 [agent_message](../conversation/README.md) 拥有 |

## 作用域与持久性

- 房间和 P2P 面板只覆盖已授权桌面空间：`Bot + master + 物理桌面 session + 角色包`。客户端凭据先验证，`user_id` / `character_pack_id` 是这个主人命名域的选择器，不是授权证明。角色收件与工具调用需宿主签发的 `owner_private` 桌面引用（开启私聊共享时通过 `room_space_bindings` 与桌面引用解析回物理桌面空间）；工作收件需真实 Jobs scope 及与物理坐标一致的桌面引用。QQ 和共用 MemCore 的 `master/master` 坐标都不能替代它。公开 ref（`parent_model`、`human`、`subagent_…`）只在本空间解释。
- 房间主线只认 `(room_id, seq)`；管理操作验证 `expected_revision`，每次新写只提升一次 revision。`request_id` 在主体/空间中幂等，同键异参冲突。被移出重进创建全新 membership，旧游标与旧区间外附件均不可跨区间访问。消息 cursor 固定页上界；进程重启后重开分页可用 `after_seq`。当前真实桌面主人以管理员身份查阅本空间归档；成员身份单独按活跃区间授权。
- 发帖的 `wake_policy` 单条生效：书桌主人默认 `all`（唤醒全组），模型默认 `sync`（只同步）。结构化 `mentions` 非空时只点名这些成员，不与全组取并集。没有点名的 `all` 在发帖事务里选取自己以外的在群模型，不伪造 `@`。两种策略的房间可见区间与投递水位相同；唤醒意图已入队并不表示成员已读或已接手。发帖唤醒只为可用的空闲成员新开回合：忙碌、手动停止或已接收该条增量时分别以 `target_busy`、`target_stopped`、`already_delivered` 结算，不再派一份任务；这不撤销群帖，也不推进成员的阅读水位。入群、移出、公告、归档和解散本身不创建运行或唤醒。关闭区间后下次自然开轮只补 `left_seq` 的终止通知并置 `close_ack=1`；`close_ack` 不代表旧积压正文已读。在途请求快照不能撤回，但退群后采集不到区间外消息。房间正文仅作为可信桌面请求的结构化增量，不直接写裸正文进可与 QQ 共用的历史；仍复用原角色/工作 MemCore，未建立平行记忆。普通对话本身形成的派生回复仍遵循既有记忆策略，这不是跨回合内容 DLP。
- 显式结构化 `@`（`post_message(..., mentions=...)`）与显式轮流唤醒（`POST /rooms/{room_id}/wake` 或 `agent_room(action="wake")`，支持 `order="parallel" | "serial"`）在同一短 `BEGIN IMMEDIATE` 事务内写入 `room_wakes` Outbox：自我目标记 `skipped_self`，人类目标记 `not_requested`，不设自动 `@` 接力步数上限；`serial` 模式顺序建立 `depends_on_intent_id` 前驱链，前驱失败或取消时级联跳过后续并记原因。
- `RoomWakeDispatcher` 按目标类型调度：工作会话通过 `HostSubagentJobRuntime.submit(channel="desktop_pet", completion_mode="silent", reply_delivery={})` 复用现有队列与 `(agent_id, agent_id)` 锁，并经 `bind_terminal_observer` 观察终态；角色会话（`parent_model`）通过桌面主 `DurableSessionWorkQueue`（`source="collaboration_room_wake"`）与 `turn_coordinator.hold` 在真实主桌面 MemCore 中执行，允许桌面/桌宠反应或 `agent_room(post, finish_turn=true)` 静默收尾，其普通回复默认走桌面，不继承 QQ `reply_delivery`（即使开启私聊记忆共享）；这不限制按原有权限显式调用发送工具，也不改变原生 QQ 回合。绝不劫持普通最终回复：仅当目标在唤醒回合内显式调用 `agent_room(action="post")` 向该房间发帖时结算 `settled (reason="posted")`，自然结束未发帖则结算 `settled (reason="no_post")`。重启时 `recover()` 对未结算显式 wakes 做幂等认领恢复。
- `post_message` 支持 `artifact_handles`：按发送者真实物理材料作用域核验精确句柄，写入 `room_artifact_grants`，事件投影仅返回 `[{ grant_ref, name, kind, size_bytes? }]`（无宿主绝对路径）；下载端点按调用者 `[joined_seq, left_seq)` 校验，经 `ArtifactBroker` 返回并强制 `Cache-Control: no-store`、`X-Content-Type-Options: nosniff`、`Content-Security-Policy: sandbox; default-src 'none'`。
- 工作会话归档（`agent_view_preferences`）不踢出房间；工作会话删除（`begin_subagent_deletion`）在同事务 `deleting` fence 内关闭全部活跃房间成员区间、写 `member_left`、取消未完成 wakes（级联串行后继）并在房主离开时优先移交 `human`、无活跃成员则归档房间。

### 普通群帖与上下文

普通群帖只需正文和目标；仅本次可信群唤醒可省略目标，不从最近一次读取或消息文本推断。显式选群时可用短号或原群号。引用与 @ 独立：引用只认本群聊天消息的序号；增量和读页按接收者本次成员区间补原作者及最多 120 字摘录，即使引用跨页也不用额外调工具。不可见的原文不回填。主持通知和成员变更不显示为可引用的聊天消息。

## P2P 覆盖与验证

新写入只索引经物理桌面绑定确认的显式 Agent↔Agent 往来。不修改既有消息受理、回复、memory-only 或送达事实；索引失败不把已接受的原消息改成失败。会话/消息列表只扫各自索引范围，`state_source: indexed` 是写入时快照，不读取 Jobs JSON；有 Job 的消息详情才核验来源，`state_source: job` 仍可能缺证据而为 `unknown`。只读接口不触发回填。`P2PIndex.backfill_batch` 是按已有 Jobs `sequence` 高水位推进的手工小批次；历史缺乏可信证据（包括旧纯 MemCore 记录）时如实保留覆盖缺口。不要用 `json_each`、全量分组或逐页 `COUNT(*)` 扫宿主库。

临时 WAL、实际查询计划、HTTP、模型工具、唤醒 Outbox、附件区间授权与删除联动见：`tests.test_collaboration_rooms_store`、`tests.test_collaboration_p2p_index`、`tests.test_workbench_collaboration_routes`、`tests.test_collaboration_deltas`、`tests.test_collaboration_agent_room_tool`、`tests.test_collaboration_wakes`、`tests.test_collaboration_artifacts_and_lifecycle`。桌面鉴权回归见 `tests.test_desktop_conversation_auth`、`tests.test_multi_bot_desktop_routes`。
