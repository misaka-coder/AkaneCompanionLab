# Agent / 工具反馈完整性整改

日期：2026-11-07。基线：`main@172cc99f`。范围：上一轮源码与真实工具双重审查确认的三项反馈问题。未推送、部署、重启运行实例；未修改 MemCore 安装包或生产数据。

## 1. 桌面 Agent 来信重复入口

`c6c422ed`：桌面排队入口在原身份校验后检查来信是否已被活跃回合采集；获得真实 turn hold 后重检，覆盖等待期间被采集的竞争。只针对可信 `host.agent_messages / agent.message`；未采集、晚到和不能被当前 actor 采集的消息仍正常进入模型。离线也能退休已处理的唤醒。

原隔离探针：`live_boundary_messages=1`、`already_in_history=true`、额外模型入口由 `['audit-desktop-one']` 变成 `[]`，队列仍 committed。新测试在旧 think 实现下确实失败。没有证明所有真实模型都绝不会复述；修复的是同一来信的冗余模型入口。

## 2. 消费确认只由回合消费 owner 提交

`7ca195b0`：渠道结算仅记录模型/投递阶段，不再因 `model_status=completed` 额外补写 Job 消费。需要模型处理的 idle Job 统一经身份、渠道、终态、撤销、取消与作用域检查，接入原有结果证据投影及当前回合工作台账；实际请求观察器仍以最后一次真实请求与有效模型响应决定消费。

验证覆盖：第一次请求携带结果但失败，成功重试省略结果，渠道仍 completed 时不得补消费；managed 和非 managed Job；模型失败后可重新进入；发送失败不得撤销已经成立的模型消费。无 request observer 的 legacy 客户端仍是明确的 queried/offered 弱契约，不把它宣传成 wire 级证明。

这里收敛的是带回合工作台账的模型及 idle 路径，并非宣称仓库所有调用都具有相同证明强度。`jobs/processes.py:observe_query` 在 `completion_work=None` 的既有独立调用方式下仍保留终态查询直接确认的弱契约，本轮没有改动该边界。

旧“同轮必须再请求一次”测试与现有正常 final 后释放晚到结果给 idle 的契约冲突，改为断言一次原请求、未消费、精确交给 idle；不是删除结果可达性检查。

## 3. 历史卡片不把异步受理说成业务完成

`c05267d8`：结构化未完成回执与后台受理记为 `accepted`，不再默认 `success`；失败、取消、超时、待审批和执行不确定仍按原事实保留。正文里的状态字样不参与推断。

真实 MemCore 集成测试揭示：直接把 trace status 改成 `running/pending` 会被内核当作尚未收到 observation，从而阻塞当前回合结算。因此采用 `accepted` 表示本次调用已经返回，不表示后台任务完成；原始回执保留具体状态和任务引用，仍可按卡片 source_id 回读。旧冻结卡片不迁移，也不通过修改依赖、拼接状态字符串或强制重写历史绕过边界。

验证经过：真实 engine trace → 临时 MemCore 存储 → 当前回合正常结束 → 新卡片 accepted → 原始完整回执可读 → 重读投影稳定。测试过程中纠正了测试 import 和语义文本外层包装断言，未将中间失败冒充最终通过。

`test_execution_wiring` 的旧 `wait_seconds=60` 断言也按已经在 `d5b633bd`（2026-10-31）落实的契约更新：运行回执保留可查询坐标，但不隐式强制等待；实际等待由调用者选择。现有真实输出回归对此有独立覆盖。

## 验证与已知边界

使用项目 `.venv\Scripts\python.exe -B scripts/run_tests.py`，不安装依赖。主审 trace/执行器 4 模块共 71 项通过；包含实际本地进程、临时数据库和真实 MemCore 投影，不调用付费模型。

最终组合复验 cmd226：9 模块共 **154 项通过**，exit0，141.9 秒。模块与数量：desktop_agent_message_dedup 9、idle_completion_consumption 6、tool_completion_restart 26、request_observer_composition 10、tool_completion_boundary 32、tool_result_status_facts 11、pending_tool_trace_projection 1、execution_wiring 40、execution_output_feedback_noise 19。此轮覆盖三个实现切片的组合，不含下述两个保留失败模块，不代表全仓测试。

协作桌面切片 37/38 通过：保留 `test_host_completion_batch.test_combined_handles_use_real_send_file_handler_and_normal_gateway_once`（QQ deliveries 0 != 1）失败；隔离恢复基线 `172cc99f` 的 think/tool_trace 仍失败，未扩大到无关 QQ 发送修复。

消费专项 10 个模块共 129 项通过；另 `test_plugin_completion_revocation` 18/19 通过，保留 `test_real_tool_orchestration_cancels_running_adapter_and_waits_for_cleanup` 中 `tool_not_declared` 导致的一项失败；将本切片运行模块恢复基线到独立进程后仍可复现。组间有重叠，不相加冒充独立覆盖，不得表述成全仓全绿。

新代码是否在运行中的桌面/QQ实例生效，需要后续部署与重启后再验收；本次没有执行这些操作。未验证真实 GUI、外部 QQ 发送及付费模型；原有 `artifacts/`、`docs/our_story_from_beginning_to_now.md` 保留。

## 原审查探针复验

主审通过真实 `run_command` 在隔离临时数据根执行原两份审查脚本（cmd227，exit0）：

- running 回执卡片由 success 变为 accepted；completed 保持 success，failed 保持 failed。
- 受控请求缺证据后，`before_delivery_consumed=false`、`after_delivery_consumed=false`，不再被 idle 渠道改写。
- 桌面已采集消息的 `subsequent_model_entry_calls=[]`，真实队列正常 committed。

原受控裁剪探针仍输出 projection_immutable_conflict / projection_actual_history_indexes_invalid 诊断，不能隐去；更完整的实际 SDK 成功重试与持久队列路径由 `test_idle_completion_consumption` 覆盖。原脚本、复验日志在未跟踪审查材料目录，不提交运行日志。
