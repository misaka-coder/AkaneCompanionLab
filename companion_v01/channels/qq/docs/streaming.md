# QQ 文字流、阶段恢复与终局对账

角色 JSON 与工作 Agent 纯文本共同使用 [delivery/text.py](../delivery/text.py)、[QQTextReplyStream](../delivery/stream.py)。模型解析及恢复资格归 [Agent](../../../agent/README.md)，本层只接已有事件与真实渠道回执；完整回合及文件/声音发送见[交付](delivery.md)。

<a id="text"></a>
## 展示与分句

`plain_reply_text` 清理正文标题、强调和装饰线，围栏代码、缩进、行内代码、URL/glob、C#及计算符号保留字面意义，不改权威 speech、记忆或文件。`reply_text_segments` 用 MemCore 标点分句，技术行/围栏整体保留。[messages.py](../delivery/messages.py) 已有 speech_segments 时只清理展示，不再拆分；只有 speech 时分句。超过 QQ_REPLY_MAX_SEGMENTS 合并尾文，不丢内容；气泡只隐藏普通尾部中文句号，问叹与标点簇保留。

<a id="stream"></a>
## 即时发送与按次数对账

`consume` 接 speech_segment、speech_reset、assistant_stage_decision、turn_stopped 和 final工具回执。角色与工作 Agent读取同份 `QQ_STREAM_REPLIES_ENABLED/QQ_STREAM_IMMEDIATE_SEGMENTS`，0 为即时不限句数；纯语音和显式单条通知不即时发文字。句段产生即发送，超额或明确失败正文放 deferred，unknown/execution_unknown 留正文与回执但不补发，也不加入 streamed。

这里只处理模型实际产生的 speech，不保证每次工具调用前后都生成进度说明；阶段决策事件本身不补造正文。即时发送、文件登记、渠道成功回执与用户实际收件分别判断，不因最终模型完成而推定全部已送达。

`_StageSpeechReplay` 只剔除跨阶段已经接收过的前缀；同阶段合法重复保留次数。`speech_reset` 结束恢复匹配阶段，不是 final/工具结算，不清成功计数、失败和延期正文。恢复已剔除规范化前缀另存 recovery_replayed，以免 generation 合并 final 又补回一份。`remaining` 从 final 按出现次数扣除真实工具文字、streamed、延期、unknown正文及恢复重放，不用全局字符串集合吞掉重复话语。

工具文字只有当前会话真实成功 `qq_visible_action_receipt` 才扣 final；媒体/卡片/提及不能猜成纯正文。turn_stopped 丢弃 pending/deferred，不补发未发送句。每次状态事件与终局聚合均保留旧 unresolved_results，不能因这次没新发送就把 unknown 改为 recorded/sent/not_requested。

<a id="recovery"></a>
## 执行代次、检查点和旧快照

[agent_replies.py](../delivery/agent_replies.py) 从 prior_delivery 恢复完整流状态，事件 execution_epoch 或宿主 `_agent_execution_epoch` 来自 HostJob.attempts；首次执行保留 legacy cursor，恢复领取才以 sequence_identity_version=2 重置数字 last_sequence。旧 epoch、同 epoch 重复序号返回拒绝，连随事件文件也不能继续投递。执行领取 epoch 与同轮 provider `speech_reset` 是不同边界。

新领取的 text_receipt_start 隔离终局正文位置，但保留旧成功/unknown及对应 text、工具已送文字、文件 handle/mode 回执和待补内容；旧正文按次数扣除，不把新运行的第0段误用成旧终局第0段。完整快照由 [Agent dispatch](../../../agent/completions/dispatch.py) 存 Jobs checkpoint，不依赖公开过程40条上限，也不随人类切换当前子会话改投递目标。普通正文直接发送，不添加宿主名字前缀。

snapshot 保留 ok/status/原因码/正文/消息ID、事件游标与重放状态，不存 OneBot参数、凭据。旧无 status 失败仅本地 `empty_target_or_message` 可确认为未发送，其余降 unknown，空原因用 legacy_text_receipt_unresolved；旧显式 failed仍可补偿。未知却无正文身份时仅阻止该旧流自动终局补发，不锁其他运行。它不是事务发送台账，不承诺发送成功后、checkpoint落盘前崩溃的 exactly-once。

<a id="settlement"></a>
## 角色流的终局与通知

[turns/streaming.py](../turns/streaming.py) 顺序消费模型事件、冲刷pending、必要时原非流式回合、采纳frame/合并文件事件、发送受管文件、最终正文/声音、未完成通知和流/停止回执合并、表情、文件反馈/note、贴纸，最后返回模型状态与 delivery_summary。generation消耗含工具与流式QQ发送，turn_processing_ms不是纯服务商耗时。

流回执按实际尝试合并，纯unknown即使成功句数为0也必须进入text_result；不能被成功TTS/其他叶子遮掉。明确失败流句只有延期正文非空且每条最终待发文字均有成功回执才算补偿，failed原叶子仍留；部分补偿或任何unknown不提升全成功。双发TTS准入/合成失败即便没传输叶子也保留聚合失败。

正常 final 已有正文而文字发送未知时，未完成通知返回 skipped/text_delivery_unresolved，不诱导“模型没完成，请再试”。真正无final/模型失败保留原通知，但插件事件由调用者处理结构化失败，不额外刷交互提示。仅宿主自撰识图不可用或 provider_timeout 帧复用其公开 speech，保留可操作原因；其他失败用原通用通知，不泄露原服务诊断。错误通知发出不把模型失败或 input_turn_completion_failed 写成成功，原部分文字/文件传输事实仍独立保留。

## 验证入口

- [unknown文字](../../../../tests/test_qq_text_unknown_delivery.py)：混合sent/failed/unknown、旧快照、重复final、Jobs重开、正常final不发误导通知。
- [恢复链](../../../../tests/test_qq_stream_recovery.py)、[阶段重放](../../../../tests/test_qq_stream_replay.py)：真正provider事件到恢复/消费，前缀与合法重复、迟到、失败延期。
- [共同流](../../../../tests/test_qq_agent_text_stream.py)、[执行代次](../../../../tests/test_agent_recovery_delivery_identity.py)：长任务快照、epoch2 seq0放行、旧事件零发送、取消不补发。
- [正文与文件边界](../../../../tests/test_subagent_artifact_delivery.py)、[MemCore结果](../../../../tests/test_memcore_delivery_outcome.py)：代码字面值、保尾、实际交付与模型/持久化分别结算。网络隔离替身不证明真实QQ耗时或送达。
