# VoiceCore V1 状态机规格（索引）

VoiceCore V1 的权威状态机规格已经随唯一实现迁入独立 incubating 包：

[`voicecore/docs/voicecore_state_machine_v1.md`](../../voicecore/docs/voicecore_state_machine_v1.md)

Akane 保留本索引和[宿主集成入口](voice_runtime_v1.md)，不复制维护第二份 reducer 规则。
独立包的规格与版本不等于宿主产品已验收：包不拥有麦克风、ASR/TTS、模型、真实会话、存储或 UI。

当前宿主已装配 Bot 语音服务、每会话 Host、durable journal、文本／音频制品、
模型／TTS／播放命令端口及实时路由；最早 Slice A“默认未装配”的状态不再描述当前实现。
具体归属、版本协商、恢复和验证沿[语音地图](../companion_v01/voice/README.md)与
[Host 装配](../companion_v01/voice/docs/host_assembly.md)。播放和控制 ACK、模型消费、
历史投影分别核实，装配及隔离测试不能代替真实麦克风、扬声器或全量人体时序验收。

上方链接依赖相邻独立 VoiceCore 检出；发行安装不保证附带该源码目录。
此处只作可定位的规格导航，不从目录存在或包版本推定运行实例实际已加载更新。
