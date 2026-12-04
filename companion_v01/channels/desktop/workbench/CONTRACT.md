# 工作台 HTTP 与展示交接 V1

当前已接入实际工作台界面、独立原生窗口、会话/输入、持久工具观察与资源读取。使用入口和前端分工见[工作台地图](../../../../desktop_pet_next/src/workbench/README.md)，验收范围见[执行单](../../../../docs/archive/desktop_workbench_202610/desktop_agent_workbench_execution_plan_v1.md)。

由 `bots/http.py` 按 Bot 装配；规范入口使用 `/api/bots/{bot_id}` 前缀。请求沿 `DesktopConversationAuth`，使用已有桌面短期凭据或管理员授权。身份参数为 `real_user_id`、`user_id`、`character_pack_id`，由受信桌面状态提供；Agent ID 单独使用 `agent_id`，空字符串表示当前角色。

| 方法与路径（省略 Bot 前缀） | 参数与实际动作 |
| --- | --- |
| `POST /workbench/bootstrap` | 角色身份；确保物理桌面会话与角色绑定，返回 `session{session_id,character_pack_id,display_title}`、原私人记忆域的 `latest_final_json` 与 `history` 最近120条。角色冲突409；不创建工作Agent、不列出所有历史会话。 |
| `GET /workbench/sessions` | 身份、`cursor`；读取角色名/轻量状态和原 Jobs 工作会话，最多 50 条，返回 `next_cursor`。工作会话附 `project_summary`（下述只读项目元数据），供未打开会话的真实项目分组。 |
| `POST /workbench/sessions` | 身份、`name`、`request_id`，可选 `project_id` 或本机目录 `path`；调用原 `register` 创建空会话，不运行模型，不改变父角色项目。 |
| `GET /workbench/projects` | 身份、可选 `agent_id`；返回原父项目域可见的 `workspaces`。空建会话使用 `working=true` 读取工作身份 catalog。 |
| `POST /workbench/projects` | 身份、`agent_id`、`action=select/bind/clear` 及对应 `project_id/path`；工作会话选择沿原 `for_agent`；忙碌时只保存下一运行默认目录。 |
| `POST /workbench/sessions/{agent_id}/action` | 身份、`action=rename/archive/restore`、改名时的 `name`；保留 ID 和历史，只更新显示偏好。 |
| `GET /workbench/model` | 身份及非空工作 `agent_id`；返回 `{ok,agent_id,revision,override_model,default_model,effective_model,route_mode,applies_to:'new_runs'}`。空覆盖表示动态跟随默认，不是复制默认快照；最近实际运行模型仍以观察事件为准。 |
| `POST /workbench/model/options` | 同一身份及工作 `agent_id`；只探测该会话当前有效服务的供应商列表，返回 `{ok,models,candidate_ref}`，不接受客户端供应商URL/密钥。列表不是连通或能力测试。 |
| `POST /workbench/model` | 身份、工作 `agent_id`、`model`、`expected_revision`、非空选择所需 `candidate_ref`；CAS保存显式模型ID，空字符串清除覆盖且不要求供应商连通。候选票据绑定完整scope及服务配置、600秒过期，刷新使旧票据失效；失败不改原选择。 |
| `GET /workbench/custom-prompts` | 桌面主人身份、可选 `agent_id`（空为角色）；返回 `{ok,templates_revision,templates,active_revision,active}`。每项为 `{id,title,text,keep_on_compaction,revision}`，启用项按应用顺序。 |
| `POST /workbench/custom-prompts` | 身份、`action/expected_revision`；`save_template` 新增或按 `id` 修改；`delete_template` 按 `id` 删除；`apply` 从草稿新建独立副本；`update` 按 `id` 替换；`end` 按 `id` 结束。保存/应用/修改传 `title/text/keep_on_compaction`，删除/结束不传正文。返回 `{ok:true}` 后重读；不发聊天输入、不唤醒模型。 |
| `POST /workbench/messages` | 身份、`agent_id`、`message`、稳定 `request_id`、可选 `attachment_ids`；核对附件后进入角色原持久队列或原 `AgentMessageService.send`。返回 202 只代表受理事实。 |
| `GET /workbench/memory/cards` | 身份、可选 `agent_id/conversation/node_type/date_from/date_to/q/page_size/cursor/match_scope`。默认 `match_scope=full` 保留手账原文匹配；输入框使用 `summary`，在已授权会话的摘要表中规范化子串匹配最多 6 个词（任一命中），最近优先并返回 `matched_terms`，不读取原文表。续页保留相同 `match_scope`，只传 `cursor` 而不重传 `q` 或日期。使用响应顶层 `conversation` 和卡片的 `memory_id` 提交 `requested_memories`；挂签时再次检查授权。 |
| `GET /workbench/goal` | 身份、`agent_id`；返回 `{ok,goal,execution:{available,armed,status,reason}}`，使用 engine 同一目标实例。 |
| `POST /workbench/goal` | 身份、`agent_id`、`action`；create 用 `objective` 与可选 `completion_criteria/progress/next_step/checklist`，update 用 `goal_id/expected_revision/changes`，其余生命周期动作用目标 ID/修订。复用工具同权限与 CAS；active 成功后请求原 idle 调度，不直接开第二条运行。 |
| `GET /workbench/questions` | 身份、`agent_id`、`offset=0/limit=50`（最大100）；返回 `{ok,questions,next_offset}`，只列待答及已保存但交接未 accepted 的问题，先筛再分页，续页到 next_offset=null。每项含 `question_id/revision/status/prompt/kind/options[{option_id,label}]/allow_custom/goal_id/created_at/updated_at/answer`，不回传内部 scope 三坐标。 |
| `POST /workbench/questions/answer` | 身份、`agent_id/question_id/expected_revision/selected/custom/answer_id`；先原问题服务持久受理，再稳定 `question_answer:<answer_id>` 提交同一 Agent。返回原 `answer/question/duplicate` 和 `delivery`；accepted 不等于消费。交接失败或未知保持已保存回答可见；显式重试复用 answer 中的 answer_id/question_revision/selected/custom，已交接 accepted 则只回读原回执不重提。角色忙时安全边界插话、闲时原 inbox，工作 Agent 使用原消息 mailbox。 |
| `POST /workbench/branches` | 身份、`agent_id/event_id/text/request_id`；`event:<sequence>` 允许当前路线可见的人类 input，`history:<seq>` 允许可见旧聊天的人类消息，内部 `message:<source_id>` 按 MemCore namespace 核对。编辑后输入提交独立新 Agent，返回 `{ok,agent_id,branch,run_id}`；同 request_id 同内容复用，异内容拒绝。 |
| `GET /workbench/branches` | 身份、可选 `agent_id`；返回 `{ok,branches}`；`sessions` 的工作会话另附 `branch` 元数据或 null，不含内部完整快照。 |
| `GET /workbench/events` | 身份、`agent_id`、`after=0`、`limit=100`（最大 200）；初次可用 `latest=true`，向前读取用 `before`。始终升序，返回 `events/cursor/previous_cursor/has_more`；当前分页方向决定 `has_more` 的含义。 |
| `GET /workbench/state` | 身份、`agent_id`；工作 Agent 读取原 Jobs 快照，角色读取物理原 inbox 与 active-turn 映射，返回准确 `run_id/execution_epoch/state_revision/recovery`、独立 `maintenance`、本会话 `usage` 与 `project_context`；不把查看连接当作运行状态。 |
| `GET /workbench/history` | 身份、`agent_id`、可选 `before`、`limit=60`（最大 120）；沿原 Store 返回首次观察边界之前的较早对话、附件卡与 `next_before_seq`。源序号与观察序号分开，新观察不从默认视图再次加载。桌宠/控制中心使用 `view=conversation` 读取角色的完整Store历史（包括观察边界之后）；此视图禁止非空 `agent_id`，复用同一私人映射和附件解析。返回 `messages/has_more/next_before_seq`，无第二套分页实现。 |
| `GET /workbench/content/{sequence}` | 身份、`agent_id`、`offset=0`、`limit=8000`（最大 16000）；按字符分页原展示正文，返回 `text/total/next_offset`。未取得当前会话访问权不能通过序号跨会话读取。 |
| `POST /workbench/stop` | 身份、`agent_id`、准确 `run_id/expected_execution_epoch/expected_revision`；角色 CAS 原 inbox 或私有 active-turn token，工作 Agent 调用原 Jobs 控制。角色 revision 为原 inbox 状态指纹字符串，Agent revision 为原恢复计数整数；旧运行的停止不能落到后继运行。无 run_id 仅解除原目标执行资格。 |
| `POST /workbench/continue` | 身份、`agent_id/run_id/expected_execution_epoch/expected_revision/request_id`；必须工作 Agent 原运行，稳定 request_id 仅确认同一恢复意图。原 Jobs 核对 head、冷却、目标授权与当前路线；重复不产生第二任务，不重发人类输入。 |
| `POST /workbench/attachments` | multipart：身份、可选 `agent_id` 与 `files`；复用本地材料接入，返回原附件 ID/句柄，不返回磁盘绝对路径。最多 24 文件、单个 300 MiB、总计 600 MiB。 |
| `GET /workbench/resources/{handle}` | 身份、`agent_id` 与精确材料句柄；文本最多 256 KiB UTF-8。CSV/TSV 返回 `table_rows`（最多 100 行 × 24 列、每格 512 字），`truncated` 指示截取。媒体和 PDF 不返回伪文本；未知格式/编码给出 `preview_unavailable`。 |
| `GET /workbench/resources/{handle}/content` | 同上；沿原 artifact broker 返回文件与实例/hash/size/mime 完整性头。前端图片、音视频、PDF 与受信下载桥接均须核对，不能仅凭 HTTP 成功展示。 |
| `GET /workbench/activity/{sequence}` | 身份、`agent_id` 与可选原 `cursor`；必须引用当前会话实际保存的 `run_command/read_task_output` 结果，按原执行 owner 查询真实状态与增量输出。`progress` 可含 `elapsed_seconds/output_bytes/output_idle_seconds`，仅投影 provider 已知的捕获事实；未知值省略，终态时间固定。 |
| `GET /workbench/diff` | 身份、`agent_id`；读取其原项目选择下的 Git status/未暂存/已暂存 diff，`source=current_worktree`，`sections` 分开未暂存/已暂存/状态，`text` 保留兼容合并值。无有效 Git 工作区或读取失败明确不可用。 |

归档偏好与 `manage_subagents(action=archive/restore)` 工具共享：工作台 sessions 显式读取含归档全集以保留归档分组/恢复入口，工具默认列表则隐藏归档。两端归档都不停止任务、不删除历史、不标报告已消费；刷新后读取同一状态。

**自定义提示。** [桌面适配](custom_prompts.py)固定 Bot 凭据所代表的主人 `master`；物理会话、角色仅为选择器，不接受调用方提供的私有记忆域、通道、代际或授权身份。绑定角色冲突和跨作用域 Agent 返回 404。模板集合在同 Bot/主人/角色间复用；`active` 归精确物理书桌及工作 Agent，不从模板、父角色或分支自动同步。修改一个集合用相应集合修订（初始 `0`），不是条目修订；CAS 冲突、过期条目或陈旧代际为 409，未知写结果先 GET，不以重复 apply 确认。标题 1–80、正文 1–4000 个 Unicode 字符，保留字段为严格布尔值；最多 32 个模板、每会话最多 8 个启用项且正文总计不超过 8000 个字符，无效输入或超限为 400。存储/压缩代际约束见 [Jobs 记录](../../../jobs/docs/records_scope.md#书桌自定义提示)。

角色 `run_id` 引用原 inbox item；工作 Agent `run_id` 引用原 job。它们是原执行来源，不代表彼此可当作 `read_task_output` 参数。展示事件的 `sequence` 仅排序/回读，不是任务 ID。

逐工作会话模型偏好保存在同Bot Jobs的 `agent_model_preferences`，完整 owner/角色/channel/agent 隔离，与展示偏好和共享供应商配置分离。显式选择仅替换有效服务下的模型ID，inherit时使用主聊天服务（不借发信人临时视觉路线）；未选保留原继承语义。候选票据只存在当前进程，最多128个、同时最多4次探测、同scope拒绝并发刷新，提供商异常仅返回固定错误码，不返回密钥、端点或内部指纹。列表刷新失败不以旧列表冒充新结果。普通在途运行和自动恢复沿已冻结路线；忙时消息可能作为原运行插话，不能承诺下一条输入必换模。人工继续显式确认当前配置的例外由原恢复协议处理。桌面短token只增加这三个明确端点，不增加共享模型管理权限。前端未知保存结果先GET核对，不盲目重新提交。

`recovery` 的 `stage/reason/last_failure/actual_attempts/next_retry_at/stoppable/continuable/continue_block_reason` 是原执行事实。`actual_attempts` 只表示 SDK 准入次数，不表示 HTTP 发出次数，未知不补零；execution_epoch 是 Job/inbox 尝试代次，不是上述调用计数。短退避沿共同 wait 的原 `model_retry` 事件配对：开始为 `retrying`，finally 仅发布中性 `retry_wait_ended`，绝不声明 running、成功或下一次 SDK 准入。原事件包含 `logical_request_id/wait_source_id/wait_id/wait_order`；source 是每 Host 的观察代次而非执行身份，order 是该 source 内严格单调观察序，不排序 UUID、不跨 Host 比较。仅当前 running run/epoch、当前 Host、最高序唯一且未结束的 wait 可 overlay；旧 close 不清新 wait、旧 start 不倒灌，同序身份歧义或 legacy 不套 overlay。原分页每页200行，单快照最多20页/4000行；证据未读完整或 SQLite/JSON 观察读取失败时保留原 owner，不制造结束。查询重开读取原表，不创建第二生命周期台账。短等待的实际下一 SDK 时间不可证明，故 `next_retry_at=null`（角色原队列 available_at 与 Jobs 已核准恢复时间另属原 owner）。角色 queued/service_cooldown 仍属于原 inbox，不提供手动重投入口。私有 control_id/claim_token 不进入状态或新旧展示事件。

`maintenance` 经 `manager.compaction_recovery_snapshot` 读取原 MemCore namespace：角色沿原私人映射、Agent 使用其自身 namespace。包含 `available/state/revision/operation_id/last_reason/actual_attempts/attempts_basis/next_attempt_at/history_preserved/committed`，不复制共享用量为会话成本。只有 `state=compacted` 且 `committed=true` 才能显示摘要完整提交；失败保留历史且与聊天失败分开。维护观察仅当前 Host 进程内可重开，不宣称跨进程持久恢复。

事件含 `sequence/run_id/type/data/at/content_length`。正文预览在 `data.text`，完整内容按 `content_length` 与 content 接口读取；事件列表不携带全部大正文。原公开 progress 的 40 条限额不影响该观察表。schema 与查询由同一个 HostJobStore 组合实现，观察记录不改变任务状态、模型已读回执或记忆压缩策略。

`input.data.initial_input` 在读取时核实：角色输入引用自己的 inbox item；工作 Agent 输入的 `message_id` 必须与同作用域原 job 的冻结 payload 相符，缺少证据为 false。此投影同样覆盖旧观察，无须回写历史。界面仅将已核实的初始输入移到同运行先到达的输出前，其余输入按事件顺序展示；系统结果启动运行后的首个人类追加不是初始输入。

工作 Agent 的 `desktop_workbench` 是发送器注册键，模型/工具模式仍为 `desktop_pet`。共用 dispatch 在 `delivery_context` 补充宿主生成的 `_agent_id/_agent_run_id`，发送器按原身份保存展示结果，返回 `stored_for_display`；不等于窗口已收到、音频已播放或 QQ 已发送。

材料归属必须跟实际共享运行时一致：角色在启用主人私聊共享时使用原映射域；工作 Agent 媒体/工具使用原父坐标。工作 Agent 的历史本身仍在原 Agent namespace。生成文件沿现有父材料账号共享，没有可虚构的角色字段；附件继续核对实际 `detail.character_pack_id`。不因为当前界面选择而另建材料库或改写执行 owner。

图片前端共用 `desktop_pet_next/src/artifact-blob.js`：原内容 URL 禁止重定向，要求实例匹配及完整 size/MIME/SHA-256 头，有界流长度和 digest 验证后才创建 blob URL。工作台还核对元数据 size/MIME，保留 24 MiB 与原 image（含 SVG）策略；控制中心仍为 8 MiB 栅格图，HTML 沙盒规则不变。401 凭据刷新透传 redirect/signal/maxRedirections；图片缩略图与全窗共用前端有界租约缓存，按需读取仍走同一metadata/content和完整性校验；关闭释放该消费者，仍被可见缩略图引用的URL不提前撤销。无消费者在途读取取消，切换会话/身份或销毁清空；迟到结果不能写新对象。Rust 下载保留独立实现；此校验不代替服务端的身份与材料作用域核对。

共同工具边界保存 `tool_start/tool_result`；紧凑摘要取脱敏参数中的实际描述、命令或路径，不堆叠 JSON。实际目标继续保存 `model_request.model`；调用层另发布 `model_start/model_delta/model_end`，以 `request_id` 对应一次模型调用，区分真实等待、公开正文增量、供应商返回的思考文本/摘要、完成/失败/取消及本次用量。签名、加密内容和私有续传结构不写入展示。增量约 100ms 或 1000 字合并写入，列表只携带小块，全文按字符分页。观察 ContextVar 在各 Agent 运行内独立绑定，写入失败只记录原因，不能导致已执行工具重试。

聊天流 `model_end.data` 可带 `stream_timing`，失败有可证的传输原因才带 `failure_kind`（`read_timeout` / `stream_interrupted`）。工作台从原事件透传，不根据静默时长猜测；历史行没有字段时保持未知。计时边界见[模型请求契约](../../../model_runtime/docs/request_contracts.md#请求观察与缓存)。

`state.usage` 从当前作用域全部 `model_end` 汇总，与列表分页无关。`input_tokens/output_tokens/cached_tokens` 缺失为 null；`cache_ratio=cached_tokens/cache_input_tokens`，分母只累计报告缓存字段的请求输入。额外返回请求数和各字段报告数；累计输入不是当前上下文长度，独立 MemCore fork 不进入聊天调用观察。未捕获的历史请求不补造用量。

`tool_result.duration_ms` 是工具边界总耗时。`timing` 只携带原执行结果已记录的 `admission_ms/business_execution_ms/foreground_wait_ms`，没有的字段不补值；前台等待包含业务执行，三项不作为互斥阶段累加。它们均不声称是纯文件 I/O；工具计时与独立模型请求计时分别显示。

源码服务 `workspace_write/workspace_patch` 仅在提交成功后从已有前后字节发布 `file_change`：`path/operation/source_path/text/truncated/preview_unavailable`，可统计的文本另带 `added_lines/removed_lines`（单次实际增删，不受展示截断影响），统一差异单独存 content。失败、准备失败或回滚不发布成功差异；展示不重新读磁盘，不改写模型工具结果。大于 1MiB 源码、非 UTF-8 或 `.env` 配置省略预览，差异最多 128Ki 字符、列表预览 2500 字。Shell 任意写入不伪装为已捕获的当次补丁。

MemCore 压缩与展示存储独立，压缩后旧工具全文仍可回读。

协作群显式唤醒的普通回复写入原物理书桌会话：角色按 inbox item、工作 Agent 按独立 Job，各在自己的作用域只存一条 `final`，即使书桌窗口关闭也可稍后读取全文。`silent` 和空 `reply_delivery` 禁止自动转投，不禁止本会话显示；群帖、Agent 私信、可选桌宠气泡均不是此记录。空白回复、工具静默结束或失败不合成聊天正文，不从历史回填。验证：[角色唤醒](../../../../tests/test_collaboration_wakes.py)、[工作 Agent 真实回合](../../../../tests/test_workbench_shared_agent.py)。

工作台会话首次列出后，原 desktop_pet 队列的后续角色通知沿持久展示交付，不依赖打开窗口；非工作台桌面会话保留卫星 ACK。最终正文按原角色结构/工作 Agent 纯文本交付；工作台保存句子/最终正文，跳过重复的 token 与语音帧。`agent_message` 仍是内部通信通道；正文展示或 `stored_for_display` 不能冒充内部收件人已读。

前端轮询当前视图事件，state 独立刷新，慢状态不阻塞正文；另以轻量 sessions 刷新后台状态。初始渲染最近 100 条消息，上滑自动合并更早事件及旧聊天并保持阅读锚点，扩大后的连续窗口保留新消息，回到底部恢复最近窗口。展开的运行中命令通过原 activity 端点自动续读，折叠/隐藏/切会话/失败/终态停止查看；命令最新快照不改写原工具结果。图片按需载入，HTML 需手动在无同源/宿主权限的沙盒运行；关闭释放预览。Git diff 覆盖整个所选工作区，不声称当前任务独占这些修改。

验证：`tests.test_workbench_sessions`、`test_workbench_observations`、`test_workbench_resources` 使用临时 SQLite、真实 Jobs/队列/材料和 ASGI；`test_workbench_shared_agent` 实际进入共享循环与 MemCore，提供方为本地 HTTP MockTransport。原生 WebView2 冷启动/重开由 `test_workbench_native` 验收。生产长任务、外部模型与 QQ 未由这些测试覆盖。

项目上下文由 workbench/projects 适配原 project catalog 与 Jobs。`project_context.working_directory` 是后续默认目录，`running_directory` 是当前原运行目录，`pending` 表示二者不同。`project_id` 只代表当前 catalog 选择，不能把 Jobs 原始项目 ID 当成选择；工具 close 后为空，但 `working_directory` 仍可为 Agent 原始绑定根，这不代表仍选中旧项目。历史选择缺行返回 `selection_known=false` 和 `project_selection_unknown`，不猜显式关闭，也不修改旧执行目录；已确认选择状态下原绑定目录失踪仍返回 `workspace_missing`，不把它当成正常可用根。`diff` 优先读取当前运行目录，空闲后才切至新默认。角色当前目录由实际 execution_context 观察取得，不猜测尚未开始的请求。

请求首次准备将执行坐标的展示快照保存在 request_projection_state，续调/压缩重建沿原值；这不是后续工具操作的权威 cwd。新的命令、源码、登记和委派按 [default_project_location](../../../tools/handlers/project_location.py) 的当前项目选择及显式执行绑定解析，显式 cwd 覆盖当次操作，已受理 Job 和活动进程各自保留原目录。工作台忙时改项目只更新后续默认，不迁移原运行；模型工具 select/close 后的新操作仍按真实选择，不能被旧提示快照覆盖。工作 Agent 在原 job checkpoint 固定根 AGENTS.md 的规则快照，system 项目区只加入一次，恢复复用原文；主角色按需读规则。界面聚焦和状态刷新不向模型发消息或重写提示，供应商实际缓存命中由其实现决定。提示边界见[请求生命周期](../../../prompts/docs/request_lifecycle.md#执行坐标展示)。

项目 catalog 与实际执行身份对齐：工作 Agent（包括新建前的项目列表）沿物理父身份，角色沿原私人共享映射。服务通过 scope_for 的 working_agent 标识处理，不让角色当前 alias 污染 Agent 自己的选择。

侧栏 `project_summary` 独立于选中会话 `/state.project_context`：只返回 `available/selection_known/project_id/name/working_directory/bound/pending/error`。`available` 仅表示选择与 catalog 元数据可读，不是目录存在性或执行可用性证明。工作台在原 Jobs 最新头记录 opt-in 读取最小项目绑定（`next_project_binding` 优先），再按物理父 `working_agent=True` scope 批量读取本页 Agent 选择和可见 catalog；当前选择决定项目 ID，原绑定仅作目录后备。显式空选择不会被 Jobs ID 复活；除下述旧分支定向补记外，历史缺行标未知并返回 `available=false`。新建无项目的工作台会话写明确空选择。不读取每会话完整运行历史、不逐目录访问磁盘、不改写已有选择。QQ/工具的普通 Jobs 列表不增加路径。尚未被 catalog 清理的失效选择保留所选 ID 并返回明确 error；清理后保留目录后备而非旧项目选择。服务不可用不补 `bound=false`。前端以项目 ID 分组、目录后备，未知显示“项目待确认”；运行中默认切换只改变分组及下次生效标记，原运行不迁移。

## 编辑旧输入的历史分支

**展示纯分支**：仅当服务器在选中分支的 `branch` 上返回 `prefix_history_available:true` 时，将同一作用域、同一 `agent_id` 的两个只读视图合并展示，不查询父会话：

- `/events?view=local` 返回本路线自己的展示事件，`latest/after/before` 与默认事件游标不变，不含祖先。
- `/history?view=fork_prefix` 返回已发布子快照中截至选中节点（含）的桌面对话。消息仅含 `seq_no/role/content/timestamp`，按原文顺序返回；`has_more` 时用 `next_before_seq` 取更早的页，`before` 排他。响应 `source:"fork_prefix"`。原生序号不属于事件或旧聊天的编号空间，前端用 `fork-prefix:<seq_no>` 作只读展示 ID；不可拿去加载事件正文、编辑、重发或再次分支。不展示工具、材料回执、提供方原包或不能证实来自桌面对话的消息。`branch_prefix_unavailable` 表示未发布或快照凭据失配，不回退到读取实时父正文。

首屏可并行读两页，先排前缀再排本地事件。本地旧事件和前缀各用自己的游标；不要与默认 lineage 事件或 preceding 历史重复叠加。旧客户端省略 `view` 的契约不变。投影见 [fork_dialogue.py](../../../memcore_integration/fork_dialogue.py)，隔离验证见 [wire 测试](../../../../tests/test_workbench_node_fork_wire.py)。

两种分支都在首次准备时保存项目 ID（空表示明确未选，`null` 表示未知）与显式绑定目录；默认执行根不转为绑定。重试不再查父会话今天的项目。新工作 Agent 只能在自己的授权 catalog 中继承原 ID，目录须仍一致；不能验证时不登记项目或借用父权限。

历史兼容仅限缺少选择记录的旧 `fork_after`：访问 `/sessions` 或 `/state` 时，按同一 profile/session/角色读取 ready 分支创建时保存的目录。仅当它仍等于子会话的 Jobs 默认目录、且精确匹配物理父 catalog 内唯一 active 项目根时，才条件插入子会话的真实选择。并发或已有关闭、改绑始终优先；父会话后续选择、近似路径、普通会话的 Jobs 目录均不构成证据。无法证实时保留未知，不改目录。专项验证：`tests.test_workbench_branch_projects`。

可用标记由 [checkpoints.py](checkpoints.py) 在当前路线的命名空间中读取，不因查看会话而初始化运行时。最终回复依据持久化成功的原文回执，不靠显示文本匹配。继承的历史列表不沿用父路线当前的标签或附件授权。[跨层测试](../../../../tests/test_workbench_node_fork_wire.py)覆盖书桌可见节点到子会话首个模型请求。

**只建路线，不重发**：同一鉴权 `POST /workbench/branches` 显式传 `mode:"fork_after"`、`agent_id`（角色为空串）、`event_id`、非空 `request_id`，禁止传 `text`。仅对已证实有锚的 `event:<input/final sequence>`、`history:<seq_no>` 开放。成功 200：`{ok:true,duplicate,agent_id,branch:{mode:"fork_after",status:"ready",...}}`，无 run_id。重复相同意图返回同一会话；同 key 不同模式/节点冲突。没有可验证历史版本、遇无法恢复的改写或未配对动作返回 409 `branch_checkpoint_unavailable`，不停止、归档、重发或唤醒旧路线。分支仅继承截至并包含该原文的独立 MemCore，不复制活跃目标、权限、短引用凭证或外部副作用；首次继续聊天由用户另行发送。旧客户端省略 mode 仍是下方编辑重发契约。纯分支祖先的展示顺序不是记忆提交顺序：事件列表、逐条正文仅保留能在每个经过的原生快照中复核身份的人类输入和助手 final，未绑定的历史过程轨迹不展示；新路线自己的过程照常显示。可见的继承原文不自动获得本路线历史锚，再次建纯分支不能借更宽祖先库的锚。

`branch.mode=native_prefix` 使用 MemCore 0.1.16 的 `resolve_human_input/fork_before_input`。任意已持久人类输入都可编辑，包含开放回合的追加消息。点前消息、作者、原始 source/tool ID、冻结 provider 表示及来源完整的压缩保留在独立 SQLite 存储和索引中，原工具正文仍可回查；不是一个环境文本快照，没有旧 4 MiB 序列化上限。跨过切点的摘要不继承，关联回合恢复原始可见记录。部分回合只在新存储中中止，缺少结果的调用显式标记结果未知，不重放外部操作。

界面在原人类消息位置编辑，保存后自动切换新路线。事件查询及正文读取沿所有祖先的排他边界分页，不能看到被截掉的旧后文；嵌套编辑仍可选继承的消息。旧聊天沿同样边界读取。名字和项目目录继承；旧工作路线归档并有简短恢复入口。保存前停止旧运行、取消当前角色路由中尚未执行的工作台输入、解除旧目标自动续跑；尚未停止时保留编辑框并返回明确错误。其他角色、QQ 输入及其他人的运行不在取消范围。文件改动与已完成外部副作用不撤销。

`branch` 含 `branch_id/agent_id/source_agent_id/event_id/mode/status/created_at/source_id/goal_copy`，成功提交后另含 `run_id`。状态 `preparing/ready/submitted` 表示意图、上下文就绪和真实消息受理，不冒充模型完成。`goal_copy.status=copied_paused/copied_terminal/none/unavailable`；仅从真实 run 取得执行准入时保存的目标 checkpoint 复制指定版本为新目标 ID，非终态暂停、终态不复活。旧记录没有权威 checkpoint 时明确 `historical_goal_checkpoint_unavailable`，绝不借当前未来目标。独立 Agent 保留当前真实调用人和授权范围，不复制活跃 Jobs、未来唤醒或执行锁，不回滚文件和外部副作用。

验证入口：`tests.test_workbench_branches` 覆盖真实 MemCore/编码后的 provider 请求、长答案内部完整载荷、空闲队列/忙时持久插话、精确边界/目标版本及请求幂等；`tests.test_question_runtime_integration` 覆盖完整应用的原生提问与 HTTP 回答再进入同 Bot 模型。

桌宠恢复与控制中心历史统一走本契约。桌宠平台及控制中心原生 host 使用 `DesktopConversationFetch` 获取并携带 Bot 作用域短期 token；管理员代理负责凭据签发，工作台请求沿相应会话端点执行。
