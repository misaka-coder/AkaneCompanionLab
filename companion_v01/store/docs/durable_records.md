# 持久记录、幂等与业务修订

返回[Store 地图](../README.md)。以下 SQL 都复用同一 `MemoryStore._connect`；领域服务验证操作/权限，Store 持久化记录，不启动模型、自动推进目标或发送消息。显式事务只覆盖所列数据库写入，不涵盖外部发布和输入提交。

## Messages

[messages.py](../messages.py) 的 `add_message` 在调用者提供 source_id 时先核对既有记录：相同 profile/session/character/role/content 返回旧消息；不可变身份或正文不同抛 `MessageSourceIdCollisionError`。未提供 ID 则生成新来源。竞争插入遇到 `IntegrityError` 后再核对显式来源；不能匹配则继续抛错，不覆盖旧消息。

消息插入的连接正常退出提交后才转换并调用 `_notify_message_write`。重放不重复通知；回调异常记录日志，不能撤销已经提交的正文。`next_seq_no` 和 `ensure_session` 各自使用连接，不是与消息 INSERT 共同持有的一段 `BEGIN IMMEDIATE` 编号事务；不要把消息序号分配等同于产物句柄分配。时间线按时间/会话/序号/来源稳定排序，来源查询还可读取历史摘要。

回调的[私人群镜像消费者](../../conversation/private/README.md#mirror)与 MemCore 原生对话发布有各自边界；宿主消息写成功不代表镜像投递、记忆压缩或模型消费完成。调整回调须核对重放、提交后失败和共享记忆消费者。

## Notes

[memory_notes.py](../memory_notes.py) 是临时 `memory_note_outbox`，长期正文归 MemCore。`accept_memory_note` 由 scope、turn_id、invocation_id 构造稳定 source_id，对 content/sources/author 的 payload 摘要做冲突检测；重复同内容返回真实 accepted/saved，冲突抛 `memory_note_source_conflict`。

[MemcoreExperienceNotesMixin](../../memcore_integration/writes/notes.py) 接受、读取并发布笔记。发布失败仅给 pending 行写 last_error，正文保留；`settle_memory_note` 成功后清空 payload，保留 source/hash 与 published 回执。MemCore 已写入但宿主回执失败时，恢复必须重放同一来源而非生成新笔记。`pending_memory_notes` 精确按 scope 及可选 turn 读取；工作 Agent 遗忘调用对应删除入口，reset 也清空 outbox。

新受理接口没有跨域目标；历史 payload 的活动目标仍原样读取供恢复发布，不改写或抹去未发布旧记录。验证涵盖发布失败、回执失败、重启补记、作者命名空间及历史活动笔记。

## Goals

[goals.py](../goals.py) 的 create/update 在 `BEGIN IMMEDIATE` 内读取当前行、核对 revision、写入新状态和完整 `goal_revisions` 快照。schema 的部分唯一索引确保每个 profile/session/character 只有一个 active/paused/blocked 目标；跨 Store/进程竞争依靠 SQLite，而非 Python 本地锁。

CAS 冲突返回最新目标，不插入历史；快照插入失败使本次未提交状态一起回滚。历史以 goal_id+revision 唯一、只追加；读取也核对完整 scope。当前/列表按创建 rowid 排序，避免时间相同或倒退导致错选；当前目标可以是终态。reset 保留目标与历史，快照读取不是分支重放入口。

[GoalService](../../goals/README.md#持久状态与修订) 负责字段和状态校验，自动推进资格归执行侧；目标 active/清单勾选不等于开始执行或已完成。

## Questions

[questions.py](../questions.py) 初始化 `questions/question_revisions/question_answers`，由 schema 接入同一库。create/change/answer 使用 `BEGIN IMMEDIATE`；`_save` 在同事务写当前问题与不可变 revision 快照。所有读取和修改限定 profile/session/character，不能只凭 question_id 越域读取。

`accept_question_answer` 先按 answer_id 核对完整指纹（问题、版本、答案、作者、scope），再做 revision/pending 检查：相同提交可在问题终态后重放，不同内容返回冲突。答案校验、问题 answered 新修订、事件与回答回执持久化同事务完成；与修改/撤回竞争只有一个旧版本写者成功。校验失败不能留下半条答案。

交接回执独立于业务修订：`mark_question_answer_delivery` 只更新 answer receipt，不改问题历史。get/list 合并最新 delivery，get_revision 保留当时快照；已经 accepted 的输入提交不被迟到失败降级。accepted 只证明交接输入被接收，不能推导模型已经消费。`list_questions(attention_only=True)` 在分页前联合回答回执筛选待答/未确认交接；已 accepted 不占待处理页。

[QuestionService](../../questions/README.md#真实回答与交接) 负责真实回答验证与提交；修改 snapshot/receipt 字段需同步该服务和前端投影。reset 保留问题、修订及答案。

## Branches

[branches.py](../branches.py) 保存 `conversation_branches` 意图、历史边界与执行提交回执。[WorkbenchBranches](../../channels/desktop/workbench/branches.py) 首次冻结边界后，使用稳定 request_id 恢复同一个独立 Agent；不重复提交编辑输入。

reserve 在 `BEGIN IMMEDIATE` 中按 profile/session/character/request_id 唯一插入/读取，fingerprint 不同抛 `branch_request_id_conflict`。snapshot 不随回执更新而覆盖，列表只投影源坐标、状态和 data，不发送内部 snapshot；缺失或越域更新失败。reset 保留分支记录。

`native_prefix` 快照保存源坐标、切点及附件身份；原生内容由 MemCore 独立分支库保存，展示祖先由渠道按 event_id 还原。旧格式不等价于原生继承。分支不复制执行器、Jobs、运行锁或切点之后的事实。

## Initiative

[initiative.py](../initiative.py) 保存规则、会话开关与决定流水，不判断触发、不唤醒回合。开关缺行表示关闭，关闭不删除规则。规则/开关/决定读取保留 profile/session/character/channel 的对应过滤；`initiative_message_times` 用聚合和计数提供最后 user/assistant 时间及未被接住次数。

`record_initiative_decision` 写 pending 或手动决定；`note_initiative_decision` 只更新仍 pending 的 note，不写 settled_at。reason 保存规则原话，note 表达本次判断。结算以 decision_id+完整 scope+pending 为幂等边界，不依赖 created_at：

- `settle_initiative_fire` 同事务关闭决定并处理规则，避免只写一半。只有仍 armed、revision 匹配的规则推进/释放边沿；旧版本真实结果只留历史。lost 恢复可无 expected_revision，但仍先关闭该规则对应的 pending。
- spoke/silent 成功累加次数并写下一期；silent 保留非空备注。failed/superseded/lost 释放未消耗边沿；completed 为旧后台历史兼容。
- `update_initiative_rule` 在递增 revision 的同事务解除旧唤醒锁存；保存 edge/清 latch 只作用于匹配版本的 armed 规则，旧失败不能覆盖新规则。
- 调度规则/作用域分页用稳定排序键游标，不对变化中的 armed 集合做 offset 跳页。`pending_initiative_activities` 只取无 mode=conversation 的旧后台决定，不能撤销当前普通聊天唤醒。

规则与开关由 scheduler 读取，决定由 service/outcome 写入；真实排队、投递与结算见[主动调度专题](../../initiative/docs/scheduling_and_delivery.md)。新增字段需同步 schema/迁移及 mapper 默认值，旧规则仍需可读。

## 验证入口

| 机制 | 测试模块与重点 |
| --- | --- |
| 消息 | `tests.test_store`：来源幂等/碰撞、提交与角色；`tests.test_owner_private_group_memory`：真实镜像消费者 |
| 笔记 | `tests.test_experience_memory`：重启、重复受理、MemCore 写后回执失败、正文清理与历史目标 |
| 目标 | `tests.test_goals`：跨 Store 创建/CAS、历史失败回滚、重开分页与 reset 保留 |
| 问题 | `tests.test_questions`、`tests.test_question_tool`：回答/撤回竞态、历史失败回滚、交接重放与隔离 |
| 分支 | `tests.test_workbench_branches`：重复、冲突、越域及切点之后事实不继承 |
| 主动规则 | `tests.test_initiative_rules`、`tests.test_initiative_scheduler`、`tests.test_initiative_lifecycle`、`tests.test_initiative_upgrade`、`tests.test_initiative_activities`：版本、游标、结算与旧库 |

多 Store 线程并发用例证明对应 SQL 竞争边界，不等于完成真实多进程崩溃、文件系统或外部投递验收；这些需随实际改动另测。
