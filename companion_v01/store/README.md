# 宿主 SQLite Store 开发地图

[MemoryStore](core.py) 保存宿主会话、材料和业务台账。公开入口为 `from companion_v01.store import MemoryStore, MessageSourceIdCollisionError, normalize_character_pack_id`；各 mixin 组合进同一实例，共用连接规则、两把本地写锁和消息回调槽。业务服务决定权限和状态转换，Store 负责 SQL、幂等、作用域过滤及记录转换。

```text
路由 / 渠道 / 工具 → 业务服务 → MemoryStore 各业务 mixin → _connect → SQLite
engine 创建主 Store；MemCore / Jobs 的数据库与执行生命周期由各自模块管理
```

## 按任务定位

| 要改什么 | 实现与机制 | 核对的调用边界 |
| --- | --- | --- |
| 数据库连接、表/列/索引、旧库或 reset | [core.py](core.py)、[schema.py](schema.py)、[migrations.py](migrations.py)；[数据库边界](#database) | engine 装配和关闭、各业务服务 |
| 消息来源幂等、正文和提交回调 | [messages.py](messages.py)；[消息机制](docs/durable_records.md#messages) | 私人群镜像、MemCore 接入 |
| 笔记 outbox、发布失败或重启补记 | [memory_notes.py](memory_notes.py)；[笔记机制](docs/durable_records.md#notes) | [MemCore 写入](../memcore_integration/writes/notes.py) |
| 目标、问题、分支或主动规则的修订与回执 | [持久业务记录](docs/durable_records.md) | goals/questions/initiative 和桌宠工作台 |
| 协作房间事务、成员区间与增量读取 | [collaboration.py](collaboration.py)、[协作服务](../collaboration/README.md) | 与 Jobs 同库；普通回合只在请求安全边界收件 |
| 附件句柄、清理、关注或私有来源 | [attachments.py](attachments.py)；[附件机制](docs/material_records.md#attachments) | materials、视觉完成、可信私人作用域 |
| 产物编号、内容卡或交付展示 | [generated_files.py](generated_files.py)；[产物机制](docs/material_records.md#generated) | 材料登记和投递准备；发送仍归渠道 |
| 会话、诊断、工作区及其他业务记录 | [记录归属](#records) | 保持原领域服务的决策与执行入口 |

## Database

`MemoryStore(base_dir)` 使用 `base_dir / akane_memory_v01.db`，不随 cwd 另找数据库。每次 `_connect()` 新建连接，配置 `sqlite3.Row` 和 30 秒 busy timeout；正常退出提交，始终关闭，异常时未提交事务随关闭回滚。没有连接池、常驻连接或 Store 自有后台写线程。

初始化在 `_init_db` 的连接中调用 `initialize_schema` 并清理过期附件私有来源。schema 强制检查 WAL；无法启用则抛 `memory_store_wal_unavailable`。问题与分支的初始化函数接入同一个库；主表/基础索引、旧库补列和依赖新列的后续索引保持顺序。业务读写不临时建表。初始化包含 SQLite `executescript`，不要把整段建表/迁移描述成一个显式的全有或全无事务。

协作台账与 P2P 索引只追加新表和索引（含 `room_space_bindings` 与 `ensure_collaboration_columns` 为旧库 `room_wakes` 补齐的 `created_at`/`updated_at`/`order_mode`/`posted` 列及索引），不在初始化扫描 `host_jobs`。`MemoryStore.collaboration_store` 的 WAL 只读快照涵盖一次授权和同一截点的区间页；写操作短 `BEGIN IMMEDIATE` 并启用外键，不借用附件锁或 Jobs 的线程内只读 scope。`reset()` 保留房间、投递水位和 P2P 索引，不把清聊天解释为归档或删除成员。

`room_aliases` 保存每个桌面空间的模型短号。旧房间缺号时按创建顺序与长 ID 稳定补齐，新房间由插入触发器在同一事务分号。归档、解散和列表重排都不重新分号；后台事务、书桌 HTTP 和幂等收据继续使用原始 room ID。

普通升级用 `_ensure_column` 只补缺列；主动规则升级另有真实数据兼容：

- `initiative_sessions` 缺 channel 时重建四字段联合主键，旧开关按 `qq_private` 复制；规则/决定补 channel、revision、target、execution_json 等列后建立对应索引。
- `_activity_duration_settings` 将旧 B 站规则/决定选项中的 `max_duration_minutes` 转为 `wrap_up_after_minutes`，保留分钟数、其他选项、版本与结算状态；重复启动幂等。活动时钟仍归 Jobs。
- 历史摘要表、媒体赠礼表及 `index_in_vector` / `prompt_envelope_text` 等历史列保留。历史表存取不等于现行 MemCore 压缩、检索或索引调度。

两把 `threading.Lock` 只属于当前 Store 实例：`_attachment_inbox_write_lock` 用于附件/产物相关写入，`_workspace_file_write_lock` 用于工作台关注。跨 Store/进程的串行化仅来自具体 SQL 事务、约束与 SQLite 锁等待；不能把本地锁或一次方法调用泛称为跨进程事务。产物编号、目标/问题 CAS 等显式 `BEGIN IMMEDIATE` 见各机制专题。

`reset()` 清理笔记 outbox、聊天、历史摘要、eval、会话、提醒、视觉、人格卡及事件/激活、附件及私有来源、文件关注、音乐时间线。保留产物、任务/项目/选择、目标/问题/分支及其历史、主人语音活动和业务自管表；它不是全库销毁入口。

写者排空由 [engine.close](../engine.py) 和 [Bot 生命周期](../bots/README.md) 负责，不是关闭一个 MemoryStore 常驻连接。后台任务与视觉等未排空时不能提前关闭 MemCore/共享模型；关闭失败须保留可诊断结果和重试边界，不能仅因某次 `_connect` 已退出就宣称整个实例可替换。具体顺序见[接线地图](../engine_services/README.md#关闭与配置生效)。

## Scope

[contracts.py](contracts.py) 的 `normalize_character_pack_id` 只规范存储身份，无效/空值归空串；它不核验渠道权限。各查询的 profile/session/character 参数是存储过滤边界；部分历史查询的角色参数可为 `None`，调用者须明确使用何种范围，不应假定所有方法自动强制相同三元组。

材料/关注方法的 `private_asset_scope` 由[私人会话政策](../conversation/private/README.md#scope)映射可信作用域。Store 不根据昵称、payload 字符串重新推断主人或群权限，也不授予文件访问权限。私有来源定位信息只供可信宿主读取，不进入公开附件状态或日志。

[json_utils.py](json_utils.py) 统一转换：`loads_json_object` 只接受字典；`safe_json_loads` 只在解析失败时采用调用方 fallback，合法标量/数组不会自动变成对象；`normalize_string_list` 按输入顺序去重。消息来源不可变字段碰撞由 `MessageSourceIdCollisionError` 明确失败，不吞错成新写入成功。

## Records

| 实现 | 状态与调用边界 |
| --- | --- |
| [sessions.py](sessions.py) | `chat_sessions`、`owner_private_voice_activity`：标题、从旧消息补会话、角色/可信群目录与活动事实；身份共享政策归 conversation/private，确保记录不会启动模型回合。 |
| [eval_turns.py](eval_turns.py) | `eval_turns`：按会话及可选角色读写诊断 JSON，不请求模型或触发摘要。 |
| [legacy_summaries.py](legacy_summaries.py) | `memory_summaries`、`memory_semantic_summaries` 的历史批读、归档标记和转换；消息批读复用 messages mapper。现行聊天压缩与历史投影归 [MemCore](../memcore_integration/README.md)。 |
| [reminders.py](reminders.py) | `reminders`：到期认领会更新状态，另有取消和列表；不运行提醒调度或发送通知。 |
| [initiative.py](initiative.py) | `initiative_rules/sessions/decisions`：规则、开关、决定和版本结算；[机制](docs/durable_records.md#initiative)。 |
| [goals.py](goals.py) | `goals/goal_revisions`：单 scope 未终态目标、CAS、不可变完整快照；[机制](docs/durable_records.md#goals)。 |
| [questions.py](questions.py) | `questions/question_revisions/question_answers`：问题、回答幂等与独立交接回执；[机制](docs/durable_records.md#questions)。 |
| [branches.py](branches.py) | `conversation_branches`：请求意图、不可变历史边界和独立 Agent 回执；[机制](docs/durable_records.md#branches)。 |
| [workspaces.py](workspaces.py) | `workspace_file_states`、`task_workspaces/events`、`project_workspaces/selections`：关注、任务记录、绑定和选择。目录归属/源码访问归[项目服务](../project_workspaces/README.md#identity)，后台任务不是这里的任务台账，而归 [Jobs](../jobs/README.md)。 |
| [personas.py](personas.py) | `persona_cards/events/session_states`：卡片、事件和实际激活关系；提示选择与角色规则归 [characters](../characters/README.md#persona-state)。 |
| [music_timeline.py](music_timeline.py) | `desktop_music_timelines`：来源幂等更新、进度、分段和 JSON；不加载 ASR 或播放音乐。 |
| [vision.py](vision.py) | `vision_observations`：观察类型、资源指纹与 prompt_version 联合查询/upsert；不执行识图。 |

工作台侧栏用 `workspaces.get_project_workspace_selections` 一次读取至多 50 个显式 selection key；只返回 ID 元数据，不访问目录或扩大项目归属，调用方以真实 owner catalog 限定可展示名称。`clear_project_workspace_selection` 保留空 ID 行：与历史缺行区分，带 workspace_id 时仅条件清理对应旧选择，不覆盖并发新选择。无需 schema 迁移；单项读取仍对缺行/空行返回空串。旧工作台纯分支的补记仅查询本页缺行 Agent 在同一身份、角色中的 ready `fork_after` 目录快照（`branches.legacy_fork_directories`），不读取历史正文。`initialize_project_workspace_selections` 只在缺行时插入，不能覆盖并发关闭或改绑。验证 `test_workbench_projects`、`test_workbench_branch_projects`。

同库的业务自管表仍归原 owner，例如[私人镜像回执](../conversation/private/README.md#mirror)。新增字段需同步 schema、必要旧库补列、依赖索引和记录转换；不增加第二套业务 Store 或让数据库层接管调度。

## 验证入口

按变动选择用例，所有数据库测试使用临时目录；不对运行数据库做破坏性验证。

| 范围 | 测试模块 |
| --- | --- |
| WAL、回滚/关闭、旧库、重复重开、reset、消息幂等和角色隔离 | `tests.test_store` |
| 材料编号、显式冲突、焦点、清理与交付投影 | [材料专题验证](docs/material_records.md#验证入口) |
| CAS、历史插入失败、恢复发布与幂等结算 | [持久记录验证](docs/durable_records.md#验证入口) |
| 工作区与关注 | `tests.test_workspace_files`、`tests.test_workspace_focus_context`、`tests.test_project_workspace` |
| 人格、视觉、音乐/桌面活动 | `tests.test_persona_system`、`tests.test_vision_service`、`tests.test_desktop_activity_runtime_contract` |
| 私人共享与关闭 | `tests.test_owner_private_session`、`tests.test_owner_private_group_memory`、`tests.test_instance_writer_shutdown`、`tests.test_memcore_shutdown` |

例如 `python -m unittest tests.test_store`；接线变化可选 `scripts/smoke_core_backend.py`，文档改动用 `git diff --check` 和链接检查。JSON 辅助函数合法标量/坏 JSON/去重的独立直接用例覆盖有限，修改时需核对实际消费者；不能以文档检查代替并发或运行验收。
