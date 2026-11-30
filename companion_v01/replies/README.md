# 共享回复开发地图

本模块把单次模型输出整理为客户端结果、显示文本与声音单元。生成和恢复由 [Agent](../agent/README.md) 组织，提供商协议与通用解析归 [model_runtime](../model_runtime/README.md)；实际发送、呈现、合成和播放归渠道与声音服务，规范化结果不是交付成功回执。

## 按问题定位

| 要改什么 | 入口 | 需核对的交接 |
| --- | --- | --- |
| 回复字段、默认值、工具决策或静默 | [normalization.py](normalization.py)：`normalize_reply_output` | Agent 的继续/终局判断；客户端能力与资源清单 |
| 成组 text/say/style/表情与显示兼容字段 | [utterances.py](utterances.py)、[fields.py](fields.py) | 语音输入与显示文本分离；段落解析使用 MemCore |
| QQ、桌宠或场景返回结构 | [client_projection.py](client_projection.py)、[state.py](state.py) | [渠道协议](../channels/protocol.py)；`RuntimeState` 是输出快照，不持有实际 UI 状态 |
| 增量 `<line>` 演出标记、声音单元与工具前置话语 | [streaming/markup.py](streaming/markup.py) | [模型流调用](../model_runtime/calls/streaming.py)消费增量，最终解析器产出统一单元结构 |
| 恢复后重复语音 | [streaming/replay.py](streaming/replay.py)：`VoiceEventReplay` | [声音流桥](../voice/thinking/stream_bridge.py)按阶段和终局调用同一重放对象 |
| 给模型看的紧凑历史 | [提示词地图](../prompts/README.md) | 历史投影与实际交付原文、say 分开维护 |

<a id="normalization"></a>
## 回复规范化与客户端投影

`normalize_reply_output` 的阶段顺序是字段依赖：显示/声音及静默事实 → 允许的工具决策与状态默认 → 显示正文及宿主交付字段 → 客户端限定字段、记忆与人格 → 视觉默认、资源清单 → 输出 adapter。修改顺序时检查 `test_reply_normalization_stages`，尤其是资源清单先于 adapter，合法并行工具载体不能被默认 speech 覆盖。

- **工具和静默**：`_apply_tool_decision` 仅保留调用方允许的 `_native_tool_call(s)`，绑定显式传入的冻结 selection；禁止工具时移除载体及 selection，正文 `tool_call` 被移除。原生动作与 provider 调用 ID 留在私有载体，真实性由模型调用边界保证；这里不执行 handler 或准备业务参数。有原生调用时不补默认 speech。显式空字符串 speech 在 QQ、允许静默或空 utterances 条件下生成宿主 `_deliberate_silence` 标记；缺失、错误类型和损坏 JSON 不能据此当成主动静默。
- **显示和声音**：每个 utterance 的 `text` 用于显示，`say/style` 用于声音；`speech/speech_segments` 是显示兼容投影。缺失或空 say 保持无声，历史归档占位符不产生语音。单元表情可以继承，style 不跨单元继承；连续声音切片仍受合成长度限制。显示规范化移除模型提供的 activity、reply_medium、delivery，交付方式使用可信入口的设置。
- **客户端和状态**：场景能力决定 beats，场景模式保留 code_snippet，CHOICES 能力决定 choices。QQ adapter 去除场景与角色等视觉载荷；桌宠服装使用本地默认，只保留适用的角色字段。资源清单规范化在 adapter 前完成；QQ 使用所传清单的表情规范化，其他客户端使用所传清单或 engine 清单。`OutputAdapterRegistry` 由 engine 持有，首次访问缺失时才创建。
- **跨模块结算**：`ReplyOutputMixin` 接入 engine 的回复服务；state_request 使用 [care/prompt.py](../care/prompt.py) 的规范化，人格结算归 [characters/persona_cards.py](../characters/persona_cards.py)，记忆字段和索引归 [记忆模块](../memcore_integration/README.md)。Agent 组织回合结算和终局事件；这些服务各自持有权威状态。

<a id="streaming"></a>
## 流式 `<line>` 标记与恢复去重

流解析器只属于当前输出；重放状态只属于一次生成及其恢复阶段。`LineMarkupStream` 增量解析 `<line emotion="..." style="...">展示文字<say>配音</say></line>`、`<silent/>`、`<code>...</code>`、`<thought>...</thought>` 与末尾 `<meta>{...}</meta>`，同时输出标准 `speech_units_v1` 事件（`speech_mode`、`ui`、`speech_chunk`、`speech_segment`、`speech_unit_text`、`voice_segment`、`voice_unit_end`）。它们不负责提供商 I/O 或内部孤立 JSON 任务解析。

- **部分结果边界**：正文内仅识别协议标签，普通尖括号（如 `a < b`、`vector<int>`、`<div>`）保持原样显示。`<say>` 开始时立即提交该句显示正文并冻结声音元数据，`</say>` 闭合时推送完整配音句界 `voice_unit_end`；未闭合 `<say>` 截断不强发半句配音。无协议标签的裸文本优雅降级为纯显示文本，同时仍拦截末尾 `<meta>`/`<code>` 避免泄漏到气泡。
- **工具前置话语**：模型流调用有原生工具调用时，以 `include_incomplete_remainder=False` 收尾；`extract_markup_preface_text` 与 `completed_tool_preface_text` 仅保留完整句界作为工具前置话语，避免把半句或原始 `<line>` 标签当成已交付内容。普通终局允许无标点尾句。
- **重放去重**：声音流桥收到 `speech_mode` 时 `begin_stage`，对 voice_segment 调用 `accept`，终局 utterances 经 `voice_segments` 后先 `begin_final`。重放键使用 style 与去空白文本，同阶段还比较事件 index；跨阶段只抑制已输出的前缀，保留有位置意义的重复句，并为接受的声音分配连续 index。终局按已交付声音的后缀匹配正文前缀，避免把工具前置语当成终局正文。

## 验证与生效

| 修改范围 | 主要已有检查（`tests.` 模块） |
| --- | --- |
| `<line>` 增量/终态解析、安全脱敏与模型运行时流/同步路径 | [test_line_markup_protocol](../../tests/test_line_markup_protocol.py)、[test_output_protocol_anchoring](../../tests/test_output_protocol_anchoring.py) |
| 阶段顺序、原生工具载体、客户端与静默 | [test_reply_normalization_stages](../../tests/test_reply_normalization_stages.py)、test_final_response_contract、test_desktop_pet_audio_activity_protocol |
| 成组文本/声音、流截断、语音前缀去重 | [test_speech_units](../../tests/test_speech_units.py) |
| 流增量、恢复与渠道重复输出 | test_llm_runtime_stream、test_llm_stream_recovery、test_stream_final_nonstream_fallback、test_qq_stream_replay |
| 损坏格式、文本或历史误输出 | test_final_json_repair、test_plain_text_recovery_schema、test_history_record_response_recovery |
| 历史及真实回合交接 | test_assistant_history_projection、test_turn_mainline_contract、test_voice_runtime_production |

例如 `python scripts/run_tests.py tests.test_reply_normalization_stages tests.test_speech_units`。按所改边界选择测试，覆盖部分输出后失败、合法并行调用、空 say、静默及重放。Python 源码更新后需重启后端才切换运行代码；真实声卡、QQ、桌宠和外部模型效果需相应实机验收。修改字段归属或流事件交接时同步核对本地图及对应模块地图。
