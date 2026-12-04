# 工作台的状态、恢复与资源

[DesktopWorkbench](../workbench/service.py) 是渠道编排，执行寿命由原 inbox/Jobs/coordinator 管理。端点字段与前端交互见 [HTTP契约](../workbench/CONTRACT.md)；鉴权见[模块地图](../README.md#身份与鉴权)。

## 工作会话与输入

[WorkbenchScope/Sessions](../workbench/sessions.py) 按物理 profile/session、角色和 desktop_pet channel 查原子会话。空创建用稳定 request_id 调原 `HostSubagentJobRuntime.register`，不调用模型；改名/归档只写展示偏好，Agent ID、历史作者和原执行保持。删除中或跨owner/角色会话拒绝，显示名不充当授权。

`DesktopWorkbench.submit` 核验普通 message（最多24000字符）、request_id 和明确附件后，角色进入原持久队列，工作Agent进入 [AgentMessageService](../../../conversation/agent_messages.py)。输入受理后写对应 run 的 input 展示；HTTP202/accepted 不证明模型消费。窗口关闭不取消运行。

[WorkbenchModels](../workbench/models.py) 沿相同身份核实工作Agent，提供模型偏好快照、有效供应商候选和CAS选择。偏好持久 owner 为 Jobs/agent_models；候选复用 configuration/models 的解析与probe，不开放共享配置写入。显式model只替换该Agent后续运行的模型ID，清除动态继承；普通在途/自动恢复不读新偏好。列表票据绑定scope/服务且有界过期，失败不保留可选旧票据；客户端未知保存结果先回读。详见 HTTP 契约与 `tests.test_workbench_models`。

角色 `_run_role` 在实际 coordinator hold 和 inbox active-turn 内先调用 [gate_pending_turn](../../../agent/turns/media.py)，再 begin_processing、run_start、目标 checkpoint、模型/工具。媒体目标冷却沿原队列让渡，不创建失败run；正式 processing 后普通异常不重放原输入。`prefer_steer` 先持久claim，再安全边界offer；拒绝后回队/调度，已接纳的追加租约由原queue/turn token持有。

目标沿同一 [GoalService adapter](../../../goals/desktop.py)；问题沿同一 [QuestionService](../../../questions/service.py) 先CAS/幂等保存答案，再交接原队列/Agent消息。完整结构化答案使用内部 input_content，普通HTTP输入限制不放宽。已accepted交接回读原回执；异常可能已受理时保留unknown而非伪造未执行，重试复用答案身份/source_id，回答本身不授予额外工具权限。

## 观察与历史

[service](../workbench/service.py) 的 `record` 将事件/完整正文写到 [HostJobStore agent_views](../../../jobs/store/agent_views.py)，按owner/角色/channel/Agent/run隔离；列表只带预览，content按原事件序号有界读取。序号用于显示排序，不是MemCore source序号或执行run ID。bootstrap确保物理会话与角色绑定，latest_final/history走角色实际私人映射；角色冲突拒绝。默认preceding历史以上次保存的首次观察边界封口，conversation视图只允许角色；工作Agent历史在自身namespace，附件仍走实际材料账户。

Agent observer先核对 request.execution_epoch 与原Job.attempts，闭包每次写入再核对，拒绝旧worker迟到。首轮保留 `observation:{recovery_epoch}:N` 历史键，恢复使用 `observation:v2:{attempts}:N`；正文交付同样分epoch，文件键不重置。角色model_retry还核对当前inbox attempts与准确active token。恢复次数、SDK准入次数、HTTP次数是不同计数。

`events/content/history` 都经分支祖先边界；旧 run_start 中的 control_id 读取时也被去掉。snapshot usage汇总本作用域全部model_end，不受最近页影响；缺失字段保持null，缓存比例分母只含报告缓存字段的输入，不是当前上下文长度或从共享全局指标相减的成本。

## 恢复与控制

[WorkbenchRecovery](../workbench/recovery.py) 只读原运行和维护事实并适配控制。角色用物理原inbox item作run ID，优先准确live claim，再取队列head；queued冷却取原available_at，私有token留内部。Agent用原Job ID、attempts和recovery revision。角色revision是opaque inbox状态指纹，Agent是单调整数，不混用。

stop必须带准确run/epoch/revision，核对父身份/角色/channel/Agent后交原Jobs control或inbox cancel/coordinator request_stop_token；旧票据不可取消后继。取消queued时await原queue使等待worker及时处理后继。无run仅disarm目标；成功停止控制也解除目标续跑资格。continue只接受工作Agent原run及稳定request_id，原owner继续核对head、冷却、授权和路线，不重投人类输入；受理不代表已执行。

短退避仅从当前running run/epoch的原model_retry事件归约：同Host `wait_source_id`、最高递增wait_order、唯一logical_request_id/wait_id、存在start且无end才overlay。迟到end不能清新wait，迟到start不能重开已结束wait；等序不同身份、legacy/跨Host证据均保守保留owner状态。每页200、最多20页/4000行；未读完整、SQLite/JSON读失败不制造等待或结束。next_retry_at=null表示无可信下一SDK时间；overlay不改变原Jobs/inbox生命周期或授权。

maintenance读取原manager `compaction_recovery_snapshot`，角色沿私人映射、Agent沿自身namespace；不创建system/拉历史/发模型。缺manager明确unavailable，完整提交前不显示已压缩；维护失败与聊天失败分开，当前Host进程观察不承诺跨进程持久恢复。observe_agent写恢复事件前核对当前Job/run/epoch/revision；快照不公开claim、控制token、原路线或私有预算。

## 持久交付

[build_workbench_reply_sender](../workbench/delivery.py) 在 [bots/http](../../../bots/http.py) 注册为desktop_workbench端口，模型/工具模式仍是desktop_pet。共同dispatch提供可信Agent/run/epoch，不取界面当前选中对象。正文按epoch+stream/final存储，恢复后新旧正文均可回读；角色持久输出按attempt记录句子/最终正文，跳过重复token和语音帧。

文件按同scope/run内准确handle+delivery_mode哈希回查原事件，保留首次metadata；实时/终局metadata改变、重放或无内存回执均不新建同一file_ready。不同模式/作用域/run独立；写失败继续失败，不能吞掉。返回 `stored_for_display` 只证明持久保存，不能当作客户端queued、已读、已打开或已播放。窗口离线仍能保存；内部Agent消息的消费事实另属原消息服务。

## 编辑分支

[分支项目继承](../workbench/branch_projects.py)在创建意图时冻结目录和项目选择，重试使用原值。新 Agent 沿物理父身份校验项目，在自己的 selection 缺行时初始化；不改变父选择或授予跨 catalog 权限。旧纯分支的按需补记条件及未知状态见[项目与分支 HTTP 契约](../workbench/CONTRACT.md#编辑旧输入的历史分支)，验证 `tests.test_workbench_branch_projects`。

[WorkbenchBranches](../workbench/branches.py) 用稳定request_id及内容指纹在原 [Store branches](../../../store/branches.py) 保存preparing/ready/submitted意图，同ID异内容拒绝。`event:/history:/message:`切点核对可见、持久人类输入与原namespace；[MemCore branches](../../../memcore_integration/branches.py) 导入点前原生prefix到独立Agent，原工具与作者可读，点后事实/跨切点摘要不继承，未完成调用按原生兼容规则处理而不执行历史工具。

create先停止旧路线、解除旧目标续跑，取消本profile/session/角色的未执行工作台输入；其他渠道/角色不在范围。用最新准确CAS票据等待停止，10秒未结束明确失败，不启动替代路线。新Agent继承名称与目录，通过原注册/消息服务提交当前真实调用人的输入，不复制旧授权、活跃Jobs、执行锁或未来唤醒；文件和外部副作用不回滚。成功提交后旧工作路线归档且可恢复。

事件分页、content和旧chat历史共同服从所有祖先的排他边界，支持嵌套编辑。目标仅复制被编辑input的run在真实执行准入时记录的checkpoint，新目标ID，非终态暂停，终态保持；旧记录无checkpoint明确unavailable，不借当前未来目标。

## 项目与资源

[WorkbenchProjects](../workbench/projects.py) 复用catalog和Jobs绑定：角色项目沿私人映射，Agent用物理父项目域及for_agent，空创建可bind_existing但不改变父选择。运行中更改只写后续默认；snapshot分别给configured/running目录，失效登记返回error。角色运行目录取execution_context观察，不猜尚未开始的路径。

[WorkbenchResources](../workbench/resources.py) 只接精确句柄，不接任意磁盘路径或latest；角色材料沿私人映射，Agent用物理父坐标。返回句柄需精确相等，附件核对实际角色，生成物按既有父材料域共享，不虚构角色字段；不存在不跨账户找同号替代。文本预览最多256KiB UTF-8，非文本/二进制明确不可预览。

activity必须引用本会话实际run_command/read_task_output工具结果（兼容工具规范名），再用原ExecutionRunOwner和Agent进程namespace查询；显示序号不充当执行ID。仅投影已知捕获字节/运行时长/静默，终态固定。diff读取当前运行目录（空闲才默认），固定只读Git命令、限量/超时，分别返回已暂存/未暂存/含未跟踪状态；失败不假装空差异。`source=current_worktree`代表整个工作区，不证明这些编辑属于所选任务。

## 验证

- [workbench_sessions](../../../../tests/test_workbench_sessions.py)、[workbench_shared_agent](../../../../tests/test_workbench_shared_agent.py)：无窗口执行、幂等输入、真实共享循环和历史回读。
- [workbench_recovery](../../../../tests/test_workbench_recovery.py)、[desktop_inbox_control](../../../../tests/test_desktop_inbox_control.py)、[agent_recovery_delivery_identity](../../../../tests/test_agent_recovery_delivery_identity.py)：CAS、旧epoch/观察拒绝、短退避乱序/分页/读失败、文件键跨恢复稳定。
- [workbench_delivery_identity](../../../../tests/test_workbench_delivery_identity.py)、[workbench_resources](../../../../tests/test_workbench_resources.py)：metadata变化/失败不伪成功、父材料域真实PNG回读、跨owner/Agent进程隔离、Git与UTF-8边界。
- [workbench_branches](../../../../tests/test_workbench_branches.py)、[question_runtime_integration](../../../../tests/test_question_runtime_integration.py)、[workbench_projects](../../../../tests/test_workbench_projects.py)：真实前缀、目标历史版本、长回答接入、忙时项目/输入切换。
