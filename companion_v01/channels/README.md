# 客户端协议与渠道开发地图

本层保存 QQ、桌宠及场景入口共用的客户端声明，以及各渠道自己的接入/交付适配。模型执行归 [Agent](../agent/README.md)，业务状态归对应共享服务。

## 按问题定位

| 要改什么 | 入口 | 交接边界 |
| --- | --- | --- |
| 客户端 mode/能力的 wire 值、默认能力或输入规范化 | [protocol.py](protocol.py) | 只声明客户端能接收/呈现什么，不替代入口鉴权和工具权限 |
| 实际使用哪个 mode、未实现或能力缺失时如何回退 | [modes.py](modes.py) | engine 持有 ModeProfileRegistry，结果送提示、工具与回复 |
| QQ 消息、指令、队列或 OneBot 发送 | [qq/README.md](qq/README.md) | QQ 私有适配；共享业务不搬进发送模块 |
| 桌宠后端桥接、状态视图或设备通道 | [desktop/README.md](desktop/README.md) | 前端、卫星端和后端端口边界 |
| 场景快照、动作、逐句呈现/回执或剧情 | [scene/README.md](../scene/README.md) | 独立场景服务/HTTP 接线，复用共享模型和养成 |
| 不同客户端最终收到哪些输出状态字段 | [replies/client_projection.py](../replies/client_projection.py)、[state.py](../replies/state.py) | 协议输入与回复投影分开；此处不执行实际发送 |

## 协议对象与当前模式

| 文件 | 职责 |
| --- | --- |
| [__init__.py](__init__.py) | 包说明，导入不创建客户端。 |
| [protocol.py](protocol.py) | ClientMode、ClientCapability、四组默认能力、mode/能力规范化、ClientProtocolContext 和 model_to_dict。 |
| [modes.py](modes.py) | ModeProfile 与 ModeProfileRegistry；保留 payload 解析、required_capabilities、implemented、fallback 与回退原因。 |

| wire mode | 当前注册状态 | 输出/提示入口 |
| --- | --- | --- |
| `scene_static` | 默认模式；要求 speech_segments、background、static_sprite | 场景资源提示与 SceneStaticOutputAdapter；scene_presentation_v1 可选择场景专用 beats 适配 |
| `scene_live2d` | 已声明、尚未实现；回退 scene_static | requested_mode 与 degraded_from/degrade_reason 仍能说明请求和回退 |
| `desktop_pet` | 已实现；要求 speech_segments | 桌宠提示与 DesktopPetOutputAdapter |
| `qq_text` | 已实现；要求 speech_segments | QQ 提示与 QQTextOutputAdapter，随后由 QQ 交付层发送 |

未知 mode 和历史 `gal` 别名按规范化规则归 scene_static。能力输入支持 dict/list/tuple/set/string 形态，过滤未知项并去重；空或无效能力使用该模式默认值。required_capabilities 缺失时按登记的 fallback 返回，不补造客户端实现。

`resolve_from_payload` 优先读取 `client_mode`；仅在它为 None 且 `mode` 是已知 wire 值时才使用 `mode`。`normalize_client_mode` 支持传入默认值；通常默认为 scene_static。回退只选择已登记输出/渲染 profile，保留原能力列表和原因，不补齐能力、不递归验证 fallback。`ClientProtocolContext.to_public_dict` 通过 `model_to_dict` 兼容 Pydantic 序列化入口，mode 转 wire 字符串、能力 tuple 转 list。

`voice_output` 是本轮是否真的说话的独立开关，由 `voice_output_enabled` 显式声明，`normalize_voice_output` 只认布尔、数字和有限真值词。`speech_units_v1` 能力只说明客户端能渲染 utterance，不构成语音请求；声明能力而没开语音仍走纯文字契约。QQ 由 `to_turn_payload` 按已冻结的 `reply_mode`（`voice`/`both`）写入该字段，桌面端由 `chat.js` 发送 `state.voiceEnabled`，实时语音回合在 `engine.process_voice_turn_stream` 直接置真。生成契约与实际投递介质因此来自同一判定，不各算一遍。

## 一轮数据怎样流转

```text
QQ / 桌宠 / HTTP / 场景构造请求
  → prompts/context/environment → engine.mode_profile_registry.resolve_from_payload
  → ClientProtocolContext（requested/effective mode、能力、回退证据）
  ├─ prompts/profiles：提示块与 context 模块
  ├─ tools/exposure：按 mode、可信来源、发现状态和已有权限选择工具
  └─ Agent → replies/normalization → client_projection → state
       → QQ delivery / 桌宠事件 / 场景 Presentation
```

能力列表是呈现声明，模型工具的可见性、执行授权和实际可用性仍在 [tools](../tools/README.md) 与 [execution](../execution/README.md)。修改客户端枚举不意味着工具已经接好。QQ 的 directed 入口只是选择本次可信对话目标，目标和记忆域归 [conversation/targets.py](../conversation/targets.py)。

模式注册表由 engine 装配；协议类与回复状态都是数据对象，导入模块不启动会话或后台任务。场景房间/剧情、桌宠播放、QQ 发送和 MemCore 使用各自状态，不写入 ClientProtocolContext。

## 验证与生效

协议/回退选 test_client_protocol、test_client_mode_architecture_docs；提示/工具交接选 test_prompt_builder、test_response_context、test_tool_exposure_wire、test_native_tool_schema；回复选 test_final_response_contract、test_speech_units、test_desktop_pet_audio_activity_protocol。渠道、场景和可信目标的检查见各自地图。

覆盖缺能力、未知 mode、空输出、回退和不同客户端字段裁剪。源码更新需运行进程重新加载后生效；隔离测试不代表真实 QQ、桌宠原生 UI、声卡或外部模型已验收。修改协议交接时同步本地图和消费方地图。
