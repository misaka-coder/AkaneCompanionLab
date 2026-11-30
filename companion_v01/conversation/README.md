# 共享会话开发地图

本模块管理可信会话引用、请求/回执关联、持久入站与队列调度。渠道提供真实输入并发送结果，Agent 执行模型回合，Jobs 管后台任务，MemCore 管对话正文；排队、模型消费和用户交付分别记录。

## 按问题定位

| 要改什么 | 入口与机制 | 状态归属/交接 |
| --- | --- | --- |
| QQ/桌宠来源、群 actor、跨会话目标 | [references.py](references.py)、[身份核验](#identity) | 实例 authority；记忆/业务工具各自授权 |
| 角色或服务定向、人设和记忆域 | [targets.py](targets.py)、[目标注册表](#targets) | engine registry；QQ 解析与实际发送归渠道 |
| 插件请求合并、取消、旧回执 | [requests.py](requests.py)、[请求交接](#requests) | HostTurnRequests，复用渠道与 TurnCoordinator |
| 入队、合批、续租、停止和恢复 | [队列机制](docs/queues.md) | 同一 SessionInboxStore 与 DurableSessionWorkQueue |
| 主人/角色/工作 Agent 通信 | [Agent 消息](docs/agent_messages.md)、[桌面 P2P 索引](#p2p-index) | Jobs 输入、父会话请求与显式答复台账；工作台旁路读取 |
| 后台终态与完成合批 | [job_completions.py](job_completions.py)、[intents.py](intents.py) | Jobs 终态 → 可信意图 → 渠道队列 → Agent 消费 |
| 主人跨客户端共享、私人对话群镜像 | [private 地图](private/README.md) | 核验 scope、MemCore 完整回合、SQLite 镜像回执 |

[Bot 装配](../bots/assembly.py) 创建引用 authority 和请求登记表；[conversation 接线](../bots/bindings/conversation.py) 在实例数据库创建 inbox/queue 并绑定协调器。QQ、桌宠、插件和后台完成复用这些实例。修改共享交接时同步相应渠道、Agent、Jobs 或记忆地图。

<a id="identity"></a>
## 可信身份与引用

`ConversationReferenceAuthority` 签发 `acr1` 引用，绑定实例、渠道、physical profile/session、角色、收件坐标；QQ 群另带真实 actor/actor_profile，桌宠按已认证入口签入 owner_private 和客户端能力。实例密钥用临时文件替换保存，损坏密钥显式失败。解析校验规范编码、签名、版本、实例及路由字段，用户正文或历史字符串不能替代此证明。

`verified_qq_origin` 进一步对比当前上下文的 profile/session/character 与 QQ 路由：群收件对象是共享群 session，私聊收件对象映射到主人或该 QQ 账户。群 actor 与群 recipient 分开；缺失引用、失效实例或路由不符返回不可用。它只共用来源核验；[记忆读取](../memcore_integration/retrieval/access.py) 继续处理跨会话授权和私人共享，[商店工具](../tools/handlers/character_shop.py) 继续处理 owner、service target 和精确工具许可。

<a id="targets"></a>
## 角色与服务目标

QQ [commands/directed.py](../channels/qq/commands/directed.py) 解析定向语法并先向内置/插件命令让行，之后由 `DialogueRegistry` 校验。`trusted_target` 只接受宿主放入的 `DialogueTarget` 实例；保存后的 dict 恢复须恰有 kind/speaker_id/service_target 三个字符串字段，且目标当前可用。

角色目标持有真实资源包；服务使用 `service:<speaker_id>:<service_target>` 记忆域。宿主服务声明来自 [assets/dialogue_services](../assets/dialogue_services)，角色包只覆盖展示名/人设，不能改服务工具或工作域。服务不存在、角色失效和声明非法均保留具体失败。Agent、prompts、tools、私人 scope 和 MemCore 共用 engine registry；QQ @、回复模式与实际投递归渠道。

<a id="requests"></a>
## 请求、插话与完成回执

- `HostTurnRequests.admit` 把已校验插件意图关联到仍接收请求的真实入站；命中时记为 merged，由原轮次消费，否则派发到已注册渠道。插件身份/数据校验在 [host_services/turns.py](../plugins/host_services/turns.py)，共享登记表不另开模型循环。
- `wait_request` 验证 delivery ID、插件来源和 generation；查询/撤销同时核对上下文。scope/配置代次失效会撤销；决策时观察缺失或 reject 策略下版本过期会拒绝。实际使用的版本独立记账，终态不会被迟到准入回执覆盖。
- model_status 与 delivery_status 分开。撤回合并到人类入站的请求只解绑其回执，已运行模型记 detached；独立请求停止其精确 turn token。cancelling 不证明模型已停，queued 不证明已读或已发。
- `bind_runtime` 将 `release_turn_inputs` 绑定协调器：回合封口后的未消费输入按 turn token/source ID 解除关联，再以原 item/claim token 回到 durable。模型线程结束后才交还，重复取消等待交还结束；已开始的异常输入按[处理边界](docs/queues.md#processing)保留结果未知。
- `HostTurnIntent`/`HostJobTurnIntent` 表达输入、队列和展示事实；Agent 显式答复由消息服务承担，普通最终正文属于自身人类出口。
- Jobs 终态经 `host_job_completion_request` 构造意图。完成指纹绑定身份与不可变事实，重试保留首次载荷；合批比较同一 origin 及剩余完整执行/展示上下文。`load_completion_jobs` 校验 owner、completion_event_id 与原 turn_id；缺 origin 的历史 Shell 完成仅允许真实单件查询回执，不猜测合批。

后台续接准备在 [Agent continuation](../agent/completions/continuation.py)，实际交付回执在 [jobs/completions/delivery.py](../jobs/completions/delivery.py)。目标续跑通过已有请求/Agent 消息准入；queue idle/error 只是观察端口，重排等待与终态失败的区别见[队列生命周期](docs/queues.md#shutdown)。

<a id="p2p-index"></a>
## 桌面 P2P 只读索引

`AgentMessageService` 在原 Jobs/主会话/静默记忆写入成功后，尝试短事务更新同库 [P2PIndex](../collaboration/p2p_index.py)。失败不改变原 send/read 回执、不重放准入。只收两端均为 Agent、且签名引用与实际桌面 profile/session/角色一致的消息；不拼接显示名、不使用共享记忆坐标作为授权域，不纳入 QQ、人类或宿主消息。索引不改变显式回复寻址，也不让静默消息变成来信或唤醒。

书桌按可信 `space_key` 读线程预览、完整消息与 scoped 回复引用。消息 ID 是索引分页坐标，不是原始发送时间；`accepted_at` 无证据时为空。线程列表和消息页只查索引，消息页的 `state`/`in_history` 是入索引时的快照（`state_source="indexed"`，`job_status=null`）。只有单条对话详情按精确 Job 主键观察最新状态（`state_source="job"`）；移交到后继运行不算已入历史，找不到原始证据回 `unknown`，不以运行完成冒充送达或回复。静默分享没有 Job，其详情仍显示索引快照。

`P2PIndex.backfill_batch` 是显式维护入口，按 `host_jobs.sequence` 的固定上界逐小批核对历史，不在启动、读端点或发包路径触发。历史缺签名/角色/有效台账时跳过并保留覆盖缺口，旧静默分享没有 Jobs 凭据，不回填。验证：`tests.test_collaboration_p2p_index`。

## 验证与生效

| 修改范围 | 检查入口（`tests.` 模块） |
| --- | --- |
| 请求合并、取消、权限和撤销 | test_plugin_turn_requests、test_plugin_qq_inbound_turns、test_plugin_completion_revocation、test_plugin_agent_events |
| 完成合批与桌宠交付 | test_host_completion_batch、test_session_completion_batches、test_desktop_background_progress、test_desktop_completion_file_scope |
| 定向目标/入站与处理 fence | test_qq_directed_dialogue、test_qq_passive_memory_record、test_qq_passive_memory_recovery、test_qq_queue_processing_fence |
| 装配与关停 | test_bot_runtime、test_bot_runtime_boundaries、test_instance_writer_shutdown、test_backend_route_modules |

队列、Agent 消息和私人共享的专门测试列于各机制页。[后端 smoke](../../scripts/smoke_core_backend.py) 使用临时数据和 loopback 模型覆盖真实装配、HTTP 聊天/记忆连续性与本地命令；生产 QQ、桌宠、设备与提供商需相应环境验收。Python 源码由后端进程重启后生效。
