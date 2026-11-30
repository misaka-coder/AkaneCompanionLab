# Agent 执行开发地图

本目录管理角色与工作 Agent 共用的 prepare → generation → tools → completion/control → finalize 主线。[engine](../docs/runtime_lifecycle.md#turns) 保留受保护入口；[assembly.py](assembly.py) 复用传入的 Jobs、后台调度、完成发布与会话服务装配工作 Agent。工作 driver 冻结身份、模型、提示并适配渠道输出，调用同一主线。

## 按问题定位

| 要改什么 | 机制说明 | 真实入口与交接 |
| --- | --- | --- |
| 回合准备、身份、媒体、持久化与收尾 | [回合生命周期](docs/turn_lifecycle.md) | [runtime.py](runtime.py)、[turns/preparation.py](turns/preparation.py)、[turns/finalization.py](turns/finalization.py) |
| 生成与工具请求边界、过程正文、轮次预算 | [工具循环](docs/tool_loop.md) | [loop/rounds.py](loop/rounds.py)、[model_round.py](loop/model_round.py)、[tool_round.py](loop/tool_round.py)、[tool_batch.py](loop/tool_batch.py) |
| 桌面协作房间的请求期增量与接收水位 | [协作房间请求边界](docs/tool_loop.md#协作房间请求边界) | [room_deltas.py](loop/room_deltas.py)、[model_round.py](loop/model_round.py)、[subagents/jobs.py](subagents/jobs.py) 终态观察；[test_collaboration_deltas](../../tests/test_collaboration_deltas.py)、[test_collaboration_wakes](../../tests/test_collaboration_wakes.py) |
| 执行节律提醒、状态抑制与尾部事件追加 | [工具循环](docs/tool_loop.md) | [execution_rhythm/service.py](execution_rhythm/service.py)、[evaluator.py](execution_rhythm/evaluator.py)、[telemetry.py](execution_rhythm/telemetry.py)、[store.py](execution_rhythm/store.py) |
| 单次生成、缓存、流式和请求恢复 | [生成协议与恢复](docs/generation.md) | [generation/runtime.py](generation/runtime.py) 组合 request/decision/sync/stream；提供商协议在 [model_runtime](../model_runtime/README.md) |
| 插话、停止、暂停、最终回复竞争 | [控制与取消](docs/controls.md) | [controls/coordinator.py](controls/coordinator.py)、steering/cancellation/work；后续输入排队归 [conversation](../conversation/README.md) |
| 后台结果是否真正进入模型、完成后续接 | [完成与消费](docs/completions.md) | tracking/collection/request_observation/request_receipts；持久事实归 [jobs](../jobs/README.md) |
| 工作身份、模型冻结、邮箱、恢复、项目或交付 | [工作 Agent 机制](docs/subagents.md) | [subagents/driver.py](subagents/driver.py)、[jobs.py](subagents/jobs.py)、model_route/inputs/recovery；通信入口 [agent_messages](../conversation/agent_messages.py) |

## 状态归属

- [PreparedTurn](contracts.py)、[ToolRoundState](loop/state.py) 和当前完成引用只属于本轮。coordinator 是每 Bot 的活跃登记与控制邮箱；取消检查通过唯一 ContextVar 向请求、工具与渠道传递。跨会话互不借用 turn token。
- HostJobStore 保存任务生命周期、工作输入、终态、消费和交付回执。Agent tracking 保存活跃引用和实际请求证据；执行进程、输出游标、资源与设备派发归 [execution](../execution/README.md)。查询、入队、模型消费、文件发送分别结算。
- [conversation](../conversation/README.md) 持有身份引用、来信/回复关联和队列；[私人共享上下文](../conversation/private/README.md) 决定记忆与群镜像边界。Agent 不用显示名字或旧回复 sender 推导真实授权。
- [prompts](../prompts/README.md) 组织输入与冻结投影，[replies](../replies/README.md) 解释输出，[tools](../tools/README.md) 负责定义、展示、权限、执行与前台等待，[model_runtime](../model_runtime/README.md) 负责实际提供商请求；Agent 决定下一请求边界。
- [MemCore 接入](../memcore_integration/README.md) 管理历史、回合写入、笔记与压缩接线。Agent 打开、记录并结算自己的回合，外部管理的语音回合保留原 owner。[材料](../materials/README.md)、[视觉](../vision/README.md)、[语音](../voice/README.md) 各持有获取、观察或播放事实。
- [目标](../goals/README.md) 保存目标与修订；进程内续跑资格归 goals/continuation。成功 final 后待原锁/队列释放再受理，stop/暂停撤权，重启不自动 armed；清单不替代执行事实。

## 主回合

渠道先完成可信入站、排队与控制作用域，engine 建立插件/私人作用域及未结算记忆 guard，再进入唯一 [run_turn](runtime.py)。准备阶段接媒体、可选养成与记忆；请求边界应用控制、收集就绪结果，generation 请求提供商，tools 执行真实调用；最终化先结算所属记忆及养成，再交渠道发送。

同步入口耗尽同一生成器并要求无流事件；流式入口转发其事件并取得同一结果。生成层只认可运行时 Native 工具载体，正文中的工具样式文本不授予执行意图。已发请求不因后到输入而被中途改写，新的合规输入在安全边界或下一轮处理。具体失败、正文保留、图片目标与恢复条件见[回合生命周期](docs/turn_lifecycle.md)和[工具循环](docs/tool_loop.md)。

原生工具批次成功记录后暂存供应商的私有载荷。普通最终回复通过回合状态把载荷交给同一个 MemCore 结算点；只有正常闭合、来源匹配的会话可在后续请求回放。公开最终事件仅携带回复和交付状态。

普通角色的[日常活动](../activities/README.md) 沿原会话执行；时长只触发下一请求前的软收尾事件。养成、插件、语音与渠道保持各自业务状态，Agent 只使用已验证上下文和共同模型/工具入口。

## 工作 Agent 会话

工作会话注册不启动模型，不要求预选项目。人类消息与 Agent 来信经同一通信受理入口；普通最终正文属于本会话的人类出口，对另一个 Agent 的答复必须显式 `agent_message`。`memory_only` 只记历史，不唤醒或伪造已读；成功交接配合 `finish_turn` 可显式结束当前轮，受理不等于对方已完成。

`AgentSessionScope` 用自身 ID 隔离记忆、项目、锁和控制，父坐标保留真实 actor、材料与渠道授权。新运行重新核验调用人；工具显示偏好不是授权，也不按工作身份额外制造工具黑名单。模型路线按本轮配置冻结，失败不偷偷降级到主角色路线。具体 QQ actor、渠道 mode、项目规则快照、交付意图与恢复边界见[工作 Agent 机制](docs/subagents.md)。

跨工作会话并发归每 Bot 的 subagents lane：`BACKGROUND_SUBAGENT_WORKERS=0` 不设宿主数量上限，正数排队、负数拒绝；修改需重建 runner。同一会话按 Jobs 队头串行。正常答复不取消或 join 未完成后台工作，晚到结果沿原身份续接；显式停止按精确运行撤销。调度生命周期见[后台 lane](../docs/runtime_lifecycle.md#lanes)。

## 验证入口

| 边界 | 定向检查（tests 模块） |
| --- | --- |
| 主线、上下文与记忆 | test_turn_mainline_contract、test_turn_context、test_memcore_integration、test_tool_turn_prompt_snapshot、test_experience_memory |
| 当轮图片与视觉证据上限 | test_turn_image_cap_notice、test_desktop_current_attachments |
| 执行节律提醒与规则评估 | test_execution_rhythm |
| 单次生成与失败恢复 | test_final_response_contract、test_model_failure_facts、test_llm_stream_recovery、test_stream_final_nonstream_fallback、test_final_json_repair、test_speech_units |
| 控制与跨会话隔离 | test_turn_coordination、test_task_work、test_desktop_background_progress、test_owner_private_session、test_subagent_engine、test_subagent_concurrency |
| 完成消费、续接与撤权 | test_tool_completion_boundary、test_tool_completion_restart、test_tool_completion_request_guards、test_request_observer_composition、test_idle_completion_consumption、test_completion_boundary_resume、test_completion_delta_followup、test_desktop_completion_file_scope、test_completion_model_cancellation |
| 工作会话与渠道 | test_agent_session_runtime、test_agent_session_scope、test_agent_messages、test_agent_model_adapter、test_agent_message_authority、test_subagent_channel_permissions、test_qq_agent_text_stream、test_subagent_file_delivery_intent、test_workbench_delivery_identity |
| 恢复、目标与冷却 | test_agent_job_recovery_store、test_subagent_recovery_driver、test_agent_model_recovery_runtime、test_host_loop_due、test_goal_model_recovery、test_agent_recovery_delivery_identity、test_agent_cooldown_recovery、test_queue_cooldown_admission |
| 装配与真实入口 | test_bot_runtime、test_bot_runtime_boundaries、test_backend_route_modules、[core smoke](../../scripts/smoke_core_backend.py) |

按改动补充失败、空态、慢请求、停止、重复触发、切换会话和恢复场景。临时数据库、模型/HTTP 替身与 core smoke 不替代真实 QQ/桌宠交付或外部提供商验收；运行实例是否加载更新另行确认。
