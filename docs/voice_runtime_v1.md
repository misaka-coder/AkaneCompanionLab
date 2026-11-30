# Akane 语音运行时入口

本页连接当前宿主契约、独立 VoiceCore 规格与历史设计。按问题沿模块地图核实现，不把旧 Slice 状态或设计验收表当运行实例／设备已验收的证明。

## 当前职责与协议

- [语音开发地图](../companion_v01/voice/README.md)负责 ASR、生成、TTS、传输、播放 ACK、持久事实及生命周期的实际 owner 与验证入口。
- [VoiceCore 状态机索引](voicecore_state_machine_v1.md)指向独立包的 reducer／事件权威；Akane 不复制第二份状态机。宿主的配置、可信会话、提供商、设备与存储不是 VoiceCore 自身能力。
- [Host 装配](../companion_v01/voice/docs/host_assembly.md)说明 Bot 服务、每会话 Host、journal replay、命令路由和生产串行包装。durable journal、文本／音频制品及真实路由已有装配，不再沿用最早 Slice A“默认未装配”的状态。
- [实时协议](../companion_v01/voice/docs/realtime.md)区分单轮兼容与 call-scoped 连续通话、PCM、endpoint、提交前安全降级、旧轮身份及播放归属；服务端发送、客户端入队、播放开始和播放终态各需证据。
- [生成与推测](../companion_v01/voice/docs/thinking.md)区分正式 source／turn、语义 pulse、不可播放候选、final 校验和取消／恢复。推测候选不暴露 native tools；旧路线“可做只读预取”不是已获执行工具权限。
- [输出协议](../companion_v01/replies/README.md)负责当前 `speech_units_v1`、`utterances`、展示 `text` 与朗读 `say/style`；语音桥消费 `voice_segment`，展示分段不再制造第二份语音正文。旧单一 `speech` 自然标点分句示例不是当前全部模型输出契约。
- [合成与播放](../companion_v01/voice/docs/synthesis_playback.md)负责容量、取消后结果、ACK 与控制；[台账与制品](../companion_v01/voice/docs/storage_ledger.md)负责持久后推进、immutable artifact、pending outbox 和真实未知结果。未知效果不盲重合成或重播。
- [桌宠地图](../desktop_pet_next/README.md)与[主宠录音／播放](../desktop_pet_next/src/pet/README.md)负责真实麦克风、音频资源、token／revision、气泡／表情与设备交互。

生成正文、临时播放观察、正式 MemCore 投影与客户端 ACK 分别核验。生成成功、音频 ready、发送成功都不能替用户听到背书；取消请求和线程关闭边界也不证明远端效果撤回。当前实际能力与失败原因沿 owner 解释，不根据设计字段补 native realtime provider、独立 backchannel 或工具播报调度。

## 设计与追溯

- [V1 原设计及实施演进快照](archive/voice_runtime_v1_20260727/voice_runtime_v1.md)：完整保留原1093行路线、阶段先后、真实有限样本与未验限制；不按其中的下一片重新施工。
- [2026-07 前沿调研](voice_runtime_frontier_review_2026-07.md)：保当时外部资料和设计推论，不是当前外部服务能力清单或 Akane 实现证明。
- [低延迟与日常修复历史](archive/voice_runtime_20260908/voice_latency_optimization_20260908.md)：保后继用户反馈、隔离档纠正、取消与现场未验限制。

保留本页与调研原路径，是因为已观察到相邻独立 VoiceCore 规格的真实入链；不修改外部包，也不声称已审完其状态机或所有外部消费者。治理的核读、验证、已知失败与未审范围见[执行记录](plans/documentation_governance_20261107.md)。
