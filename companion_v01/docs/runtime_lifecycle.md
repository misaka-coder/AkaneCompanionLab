# 引擎作用域与后台生命周期

装配入口见[后端地图](../README.md)、[engine_services](../engine_services/README.md)和 [Bot 生命周期](../bots/README.md)。本篇负责同一引擎的回合作用域、进程内后台工作和关闭交接；持久任务与消费证据归 [jobs](../jobs/README.md)。

<a id="turns"></a>
## 同一回合实现与 Context

[engine.py](../engine.py) 持有单 Bot 服务，将 [agent/runtime.run_turn](../agent/runtime.py) 绑定为 `_run_turn_core`。同步和流式入口都进入私人会话作用域、建立 MemCore open-turn guard，并在 finally 收束未结算 guard；同步路径若意外产生流式事件会关闭生成器并报错。取消返回既有停止结果，流式取消发 `turn_stopped`；不是重新执行一次回合。

`process_turn_stream` 返回 `_ContextBoundGenerator`：复制 Context，在每次 next/send/throw/close 时进入同一 Context；HTTP worker 可跨线程顺序推进，ContextVar token 的 reset 仍在其原 Context。内层 finally 关闭 core；这不授予并发推进生成器的能力。私人作用域见 [conversation/private](../conversation/private/README.md)，模型请求与工具各自的租约仍归其 owner，不在整个回合另建插件租约。

引擎复用同一个 MemoryStore 构造 [GoalService](../goals/README.md) 与 [QuestionService](../questions/README.md)，供提示、工具和界面共享；服务本身不新增调度线程、数据库或人类等待。MemCore 构造后绑定 Store，恢复已可靠受理的经历笔记，恢复不重放原工具动作；见 [MemCore 地图](../memcore_integration/README.md)。音乐与养成各直接持有 [MusicFeature](../music/README.md)、[CareFeature](../care/README.md)；主动结算通过 [initiative](../initiative/README.md) 释放 in-flight。渠道材料 mixin、视觉/材料工厂、模型服务与执行 broker 的接线位置见 [engine_services](../engine_services/README.md)，而非另一套状态容器。

验证入口：[桌宠流与心跳](../../tests/test_desktop_chat_waits.py)、[私人会话](../../tests/test_owner_private_session.py)、[问题真实交接](../../tests/test_question_runtime_integration.py)、[后端路由装配](../../tests/test_backend_route_modules.py)。

<a id="shutdown"></a>
## 写入者排空与关闭重试

`request_shutdown` 先退休本 runtime 的模型准入 scope，并通知子代理和执行器协作停止；另一活 Bot 同路线不因此失效，旧 capture/child freeze 在 SDK 准入前失效，见[模型冷却](../model_runtime/docs/recovery_and_cancellation.md#共享路线冷却)。这里不向 MemCore 发关闭信号，以免附件和视觉写入者尚未结束便失去写入通道。

`close` 在短 `_close_lock` 内登记状态，实际排空在锁外。并发调用返回 `writer_shutdown_in_progress`，不重复执行清理；成功或不可安全重试的失败复用既有结果。当前关闭预算共享 20 秒 deadline，各阶段再取 cap：后台 5 秒 → 视觉 5 秒 → 浏览器/MCP 各 5 秒 → MemCore 剩余时间 → 子代理 client 和嵌入（嵌入 cap 3 秒）。client.close 自身没有 timeout 参数，deadline 不代表能强制打断任意同步调用。

前段失败阻止依赖其安全的后段：后台/视觉未结束时保留 MemCore 和共享嵌入；MemCore 未结束也不释放共享模型。后台、视觉、MemCore、embedding 的超时/异常及子代理 client 失败属于可重试集合，下一次继续排空；失败 client 留在待关闭集合，成功项移除。浏览器/MCP 下游会提前标 closed，目前不能用再次调用的空成功证明已排空，因此相关错误仍 fail-closed，结果 `retryable=false`。子代理 client 失败被保留，但同段仍会尝试 embedding.close，不能把它写成全部关闭操作共用一个强制事务。

`close_status` 是已观察的关闭结果/进行中状态，不等于发了关闭请求就已停止；重启准备按此结果决定是否可替换进程。超时的后台摘要仅带 lane 与计数，不带参数或正文。

验证入口：[writer shutdown](../../tests/test_instance_writer_shutdown.py) 覆盖超时仍可写、并发 close、释放次序、异常重试、失败 client 保留和浏览器未确认失败；[MemCore shutdown](../../tests/test_memcore_shutdown.py)、[路线冷却](../../tests/test_route_cooldown.py)。

<a id="lanes"></a>
## 同步后台 lane

[BackgroundTaskRunner](../background_tasks.py) 是每 Bot 的进程内同步任务调度器。正整数 lane 使用固定 worker 限制运行并发（等待队列本身不设容量上限）；显式 0 每次提交启动短命线程、不在 lane 排队，负数拒绝。0 模式仍借 queue 的 unfinished 计数排空，线程启动失败撤回引用和计数，后续提交清除已退出线程引用。worker 捕获任务异常并在 finally 完成计数；handle 仅是进程内提交事实，不是持久完成回执。

submit 与关闭准入共用 runner 锁，已受理工作先完成入队/派发。close 先停止所有 lane 接收，再按一个总 deadline join；仅固定 worker 放停止标记，重复 close 不重复放标记，超时返回 False 后可继续 join。`wait_idle` 会重查活跃 lane 及后续追加工作，不能只检查最初那批队列。

引擎独立配置 `subagents` lane：`BACKGROUND_SUBAGENT_WORKERS` 默认 0，正数限制跨工作会话并发；同一工作会话仍由原队头串行。更改需重建 runner/重启后端，普通后台工具队列不因此改变。验证：[background_tasks](../../tests/test_background_tasks.py)、[subagent_concurrency](../../tests/test_subagent_concurrency.py)。

<a id="async"></a>
## 请求派生 asyncio 任务

[AsyncTaskSupervisor](../async_task_supervisor.py) 在 [bots/bindings/conversation.py](../bots/bindings/conversation.py) 为启用 QQ 的 Bot 构造为 `qq_followup_tasks`，禁用时为 None；BotRuntime 和渠道传递同一实例，不替代会话队列。

create_task 保存任务并绑定 done 回调，回调移除引用并记录异常类型。close 先关闭准入，cancel 当前任务，再有限等待/gather 已完成部分；仍 pending 返回 degraded，不能声称全部停止。关闭后新提交 coroutine 先 close 再拒绝。[BotLifecycle](../bots/lifecycle.py) 负责调用关闭。验证见 [writer shutdown](../../tests/test_instance_writer_shutdown.py) 的后续任务取消/join；超时 pending 路径需要专门隔离验收，不能由正常取消测试推定。
