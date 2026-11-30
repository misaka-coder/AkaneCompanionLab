# QQ 开发地图

QQ 负责绑定 Bot 的事件准入、真实说话人和来源、命令适配、回合排队及实际发送。模型循环、材料、记忆、养成与持久任务分别由共享服务持有。按要改的行为进入专题，再核对实际 owner 与消费者。

## 按问题定位

| 要改什么 | 先读 | 主要实现 |
| --- | --- | --- |
| Bot 装配、身份与偏好、网关边界 | [装配与身份](docs/assembly_and_identity.md) | `assembly.py`、`gateway.py`、`context.py`、`identity.py`、`profiles.py`、`preferences.py` |
| 入站分流、引用/转发、附件与背景记录 | [入站与来源](docs/inbound.md) | `inbound/`；HTTP 鉴权在 [routes/qq.py](../../routes/qq.py) |
| 指令权限、角色/模型/子代理与养成 | [命令](docs/commands.md) | `commands/` |
| 帮助、养成、商品和缓存图卡 | [图卡](docs/cards.md) | `cards/` 与 `commands/card_results.py` |
| 持久队列、处理栅栏、主动观察与后续回合 | [回合与队列](docs/turns_and_queue.md) | `turns/runner.py`、`queue.py`、`work.py`、`recovery.py`、`attention*`、`followups.py`、`plugin_turns.py`、`availability.py` |
| 流式分句、阶段重放、工作 Agent 恢复与未知发送 | [流式交付](docs/streaming.md) | `turns/streaming.py`、`delivery/stream.py`、`agent_replies.py`、`text.py` |
| 文件/语音/文字发送、交付投影与表情资格 | [交付](docs/delivery.md) | `delivery/`、`turns/reply_audio.py` |
| 协议请求、转发权限、媒体路径回退与小程序 | [OneBot](docs/onebot.md) | `onebot/`；模型工具入口 [qq_onebot.py](../../tools/handlers/qq_onebot.py) |

用户语法与新增指令入口见 [QQ 指令说明](../../../docs/qq_commands_v1.md)；协议 SDK 接入见 [channelcore_onebot](../../../docs/channelcore_onebot_akane_integration_v0.md)。图卡是绘制出的图片，入站 Ark/小程序是协议消息，两者不是同一层。

## 从输入到实际交付

`routes/qq → inbound/router/context_builder → commands 或 prepare/observations → turns/queue/runner → 共享引擎 → turns/streaming → delivery → onebot/transport`。`assembly` 连接每个 Bot 的组件；宿主通过 `gateway` 使用 QQ，包内实现直接导入实际 owner。命令可返回本地回复、图卡、继续聊天或外部接管，不必都进入模型。

- 群共享存储身份不等于真实发送者。事件中的可信作者/群角色、引用来源和本进程目标续跑授权各有独立边界；帮助菜单的可见性不是执行授权。
- 持久工单冻结已准入的目标/来源，恢复不是新 webhook；普通回合在 processing fence 前恢复图片并检查服务冷却。处理结果未知不能重投模型或发送，等待时间由原队列持有。
- 模型完成、材料登记、制品就绪、发送尝试和实际送达分别记录。`delivery/outcomes.py` 汇总真实叶子，部分成功不抹掉失败，unknown 不当成功；宿主通知不冒充模型正文。
- 回合与 Agent 的流式/终局共用交付逻辑，工作任务的交付目标不会随当前子代理选择改变。跨进程发送成功但 checkpoint 尚未落盘的窗口不保证 exactly-once。

## 跨模块交接

| 共享归属 | QQ 提供与消费 |
| --- | --- |
| [Conversation](../../conversation/README.md)、[Agent](../../agent/README.md)、[Jobs](../../jobs/README.md) | 已准入输入、真实身份和完成意图；共享协调器/队列负责领取与恢复，QQ 执行 handler 和发送。模型实际消费在真实请求/响应边界确认。无持久队列时保留原内存 FIFO 回退。 |
| [目标续跑](../../goals/README.md) | `plugin_turns` 只从有效续跑授权恢复原 actor；群投递坐标不授予主人身份。 |
| [材料](../../materials/README.md)、[视觉](../../vision/README.md) | QQ 保留作者/引用及 OneBot 私有来源；共享服务登记、下载、读取、校验和提供像素，QQ 负责准入、防抖与后续策略。 |
| [提示](../../prompts/README.md)、[回复](../../replies/README.md)、[MemCore](../../memcore_integration/README.md)、[私聊](../../conversation/private/README.md) | 可信会话范围和字段投影、事实与镜像；QQ 不另存摘要，也不把共享 profile 当权限。 |
| [模型配置](../../configuration/README.md)、[语音](../../voice/README.md) | `/模型` 是会话覆盖，`/预设` 是当前 Bot 配置。自动回复用固定 reply-TTS 准入；声线配置 profile 不改变群执行身份，通用工具/插件审批仍独立。 |
| [角色](../../characters/README.md)、[养成](../../care/README.md)、[绘制](../../rendering/README.md) | QQ 传真实操作人和动作，消费资源/交易快照并制作展示；发送回执属于 delivery。 |
| [插件](../../plugins/README.md)、[部署安全](../../host/security/README.md) | 当前 Bot 的 broker、可信引用和 webhook/账号授权；插件输入和后台完成复用原 QQ 队列。 |

## 验证与运行排查

按改动选相关测试，专题补充机制级入口。以下是定位表，不表示这些业务测试已经运行通过。

| 变更 | 优先测试模块（`tests/`） |
| --- | --- |
| 入口、身份和来源 | `test_qq_channelcore_admission`、`test_qq_nickname_addressing`、`test_qq_group_notices`、`test_qq_forward_source_binding`、`test_qq_rich_materials`、`test_qq_group_identity`、`test_qq_media_cache_cleanup` |
| 命令与会话选择 | `test_qq_command_dispatch`、`test_qq_commands`、`test_qq_command_authorization`、`test_qq_subagent_selection`、`test_qq_subagent_dialogue`、`test_multimodal_routing` |
| 队列与主动观察 | `test_qq_queue_processing_fence`、`test_qq_passive_memory_recovery`、`test_host_completion_batch`、`test_qq_group_attention`、`test_qq_group_settings`、`test_qq_initiative_delivery` |
| 文字、媒体和恢复 | `test_qq_text_unknown_delivery`、`test_qq_stream_replay`、`test_qq_agent_text_stream`、`test_agent_recovery_delivery_identity`、`test_qq_agent_leaf_delivery`、`test_qq_media_retry_safety`、`test_qq_delivery_identity_contract`、`test_qq_delivery_outcomes` |
| 声音与失败通知 | `test_qq_voice_delivery`、`test_tts_provider_selection`、`test_reply_voice_recovery`、`test_qq_voice_delivery_logging`、`test_memcore_delivery_outcome` |
| 协议/插件/多 Bot | `test_onebot_transport`、`test_qq_forward_authorization`、`test_onebot_action_tool`、`test_qq_plugin_runtime_wiring`、`test_plugin_qq_inbound_turns`、`test_plugin_artifact_delivery`、`test_qq_multi_bot_dispatch`、`test_qq_channel_profiles` |

先确认运行版本和 Bot，再看 `reason`、`delivery_status` 与真实回合结果：queued 是已入队，buffered 是防抖或后续已安排，ignored 是入站分流，send_failed 是交付失败。HTTP 不带快速 reply，避免显式发送后重复回复。耗时按 queue_wait、turn_processing、file_delivery、text_and_voice_delivery、emotion_delivery 等实际阶段分析，不能全部归到模型提供商；日志不输出凭据或媒体正文。后端更新按 [源码到运行实例](../../../docs/source_to_runtime_update_v1.md) 执行，纯 QQ 后端变更无需重建桌宠。
