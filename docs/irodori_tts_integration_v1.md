# Irodori TTS 集成指南

本页说明宿主当前接缝；实现定位归[语音地图](../companion_v01/voice/README.md)、[合成与播放](../companion_v01/voice/docs/synthesis_playback.md)、[TTS 插件](../plugins/akane_tts/README.md)。[原集成和实验快照](archive/voice_delivery_history/irodori_tts_integration_v1.md)保留历史部署、真实样本及用户反馈，不代表当前机器已安装或运行。

## 配置与选择

- 角色声音选择使用 Irodori provider 和宿主 voice profile；profile 的 `irodoriVoiceId` 指向服务注册 speaker，不向请求传私有权重或参考音频路径，不通过 caption 换身份。
- [连接投影](../companion_v01/voice/tts/connections.py)从当前作用域配置读取端点和声线；[插件客户端](../plugins/akane_tts/src/akane_tts/irodori.py)只接受 HTTP(S) loopback 根端点，拒绝嵌入凭据、query、fragment 或其他 path。配置保存不证明服务在线、声线存在、插件激活或已经播放。
- `text/say/style` 是当轮表达意图；Irodori 用简短自然语言 caption，不把视觉 emotion 或旧固定 style 标签切成另一个声音。宿主 caption 最多80字符，过长、归档标记、旧短标签等有明确回退原因；执行回退不改写原模型回复和原始意图。
- 客户端当前固定32 steps、单 candidate、顺序 decode，非空 caption 才附 guidance 2.0；这些是当前适配参数，不证明任意外部 Irodori 版本都支持，也不授权现场调整。服务/声线不可用保明确失败，不自动换 GPT-SoVITS 或 Edge。

## 服务启动与状态

[scripts/start_irodori.ps1](../scripts/start_irodori.ps1)需显式 Python 和私有 JSON 配置；[server wrapper](../scripts/irodori_server.py)使用该环境加载外部 Irodori API。依赖、权重、声线文件与许可仍须按实际部署另行核验，不从历史固定机器路径推断。

- launcher 读取配置端口，已有 `/akane/status` 的 `ready=true` 可复用；这不是 PID、配置 hash、声线或整条宿主调用链身份核验。
- 新启动记录 PID/日志并等待 ready；超时保留进程且退出码2，不伪称失败已停止。不要盲目重复启动、杀掉不明服务或按历史步骤重装。
- wrapper 在 lifespan 加载模型并进行内部预热，预热结果非空且48k才置 ready；ready 仍不等用户听见。它不自动完成宿主插件安装、配置重载或角色切换。
- 该 wrapper 的单 lane 串行合成、排队上限与空闲清理是进程内规则，不是跨机器锁或操作系统沙箱。断开可丢弃排队或交付；已开始推理继续占 lane 直到真实调用/编码结束，不把 HTTP 取消说成 GPU 已停止。

## 分组、预算与播放

同 utterance／style／声线的相邻 say 保持组内连续；长内容按最多120字符分块，不跨不同表达意图合并。客户端直调允许的总文本4096、caption80、语音块120、HTTP timeout90秒及 connect3秒是不同边界，不替代宿主准入/预算；完整音频制品校验后才交付，不承诺流式 PCM 首帧。

Irodori 插件输出上限16MiB，宿主通用校验上限32MiB并不扩大插件上限。登记、合成完成、传输、开始播放和听到声音分别判断。桌宠气泡在真实播放开始更新对应整组显示，单 lookahead 的取消/迟到围栏见[客户端地图](../desktop_pet_next/src/pet/README.md)；不把它当逐字声学同步或首声延迟保证。

## 历史与当前回复分开

模型历史由[prompts/history](../companion_v01/prompts/docs/memory_budget.md#历史呈现)和[记忆投影](../companion_v01/memcore_integration/docs/projection.md#renderers)统一管理，原始表达/声音文本留存不等于在历史重复投放。当前默认是“过往发言”文本记录，JSON 比较分支仍保留；旧版本17或 `[archived]` 示例不是当前回复格式模板。

历史说明 notice 只解释缩略格式，不再次注入当前 JSON/style/语言 schema；它在真实宿主材料中按启用/压缩/重开规则管理，工作 Agent 禁用。旧投影升级需显式维护并保来源/冻结语义，不在普通查看时自动改写，也不在本指南执行生产库迁移。

## 验证

`tests.test_irodori_integration`、`tests.test_reply_voice_recovery`、`tests.test_assistant_history_projection`、`tests.test_memcore_history_notice`覆盖各自替身/临时数据边界；前端 `tts-presentation-smoke.mjs` 与 `speech-delivery-smoke.mjs`覆盖生产函数接缝。服务 fixture、字节一致、音高统计和 ASR 可懂度均不能代替日语音质/语气感知、真实 QQ 发送或设备播放验收。原实验成绩和不足留在历史快照，不作为当前 SLA。
