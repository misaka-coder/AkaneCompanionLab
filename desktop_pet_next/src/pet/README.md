# 桌宠主窗口：聊天输入与运行控制

主模块总入口与其他控制器定位仍见 [桌宠 README](../../README.md)。本页维护聊天输入、准确停止、录音与播放及工作台的交接，不取代总模块地图。

## 状态归属与文件关系

- `ui.js` 的关闭按钮和菜单调用 `window.js:closePetWindow`。它发起语音清理并立即请求原生 `close_pet_app` 隐藏窗口。等待隐藏回执期间合并重复点击，随后由仍存活的 WebView 保存状态，允许启动器重新唤起。`npm run test:pet-window` 覆盖清理和保存未完成时的关闭与重入。
- [调用] `ui.js` 的立绘单击经 `interaction.js:scheduleLocalClick/showLocalInteraction` 显示角色包本地短句，仅作临时气泡和非持久表情，不请求后端、不新增记忆；调度前检查发送、语音、正式回复及菜单/输入可见状态。双击取消待触发的单击并打开输入框。此边界只适用于本地短句交互，不代表正式聊天或其他桌面动作的持久化规则。[依据](interaction.js)：`scheduleLocalClick`、`showLocalInteraction`；[事件](ui.js)：`bindUi`。
- [调用] `settings.js:handleSettingsCommand` 执行命令后单独发送 `SETTINGS_RESULT_EVENT`（定义于 [shared/settings-events.js](../shared/settings-events.js)），不受状态快照 debounce 或同命令较新 revision 抑制。书桌工作台 [transport/host.ts](../workbench/transport/host.ts) 在发命令前按 `operationId` 注册结果监听；普通 `buildSettingsSnapshot` 不保存最后命令槽。结果事件带完成时观察，用于原有成功/失败及停止后的状态复核；运输失败不改写执行结果，请求方超时保留未确认。验证入口见[总地图](../../README.md)。
- [调用] `settings.js:executeSettingsCommand` 接收 `window.js:setHitTestEnabled` 的明确结果；点击区域写入按提交顺序调用原生 `invoke`，仅成功后更新状态、菜单与持久化。原生命令返回 unit/null，不能用 `platform.tauriCall` 的 null-on-error 包装判断成功。失败保留旧状态且结果事件携带原因；浏览器预览或已退出窗口返回不可用。
- [调用] `chat.js:processThinkStream` 与 `bubble.js:renderPayload` 将同一 `turnToken` 交给 `attachments.js` 的浏览器打开处理；`plugins.js:drainPluginAgentEventFrames` 使用实际 `deliveryId`。去重键为运行作用域、请求标识和 URL，最多保留最近 512 条；同请求的流事件与最终载荷不重复打开，下一请求可打开同一网址，失败也不在当前请求自动重放。无请求标识拒绝执行，历史恢复不投递工具副作用；原生返回后作用域已变化不覆盖新状态。打开成功以 `invoke` 完成为准，不表示网页已加载或已被阅读。

- [装配] `application.js` 只为 [desktopFeatures](../desktop-features.js) 中声明真实控制器的项目注入原端口并登记桥接；普通窗口只登记元信息与已有 windowPort 打开动作。`ui.js` 和 `panel.js` 从同一描述生成/路由菜单，原保存与快照步骤仍归 window.js；生成按钮随监听退出而删除，重入不保留第二份按钮。五子棋 state/scope/请求仍归 `gomoku.js`，描述不保存运行时状态。[依据](application.js)：`featurePorts`、`registerNativeBridges`；[UI](ui.js)：`bindUi`；[面板](panel.js)：`registerPanelBridge`；[窗口动作](window.js)：`openWorkspaceWindow`、`openWorkshopWindow`。构建及原生检查见[总地图](../../README.md#小型窗口的构建时组装)。
- [装配] `application.js:createPetApplication` 将 `goal.js:createGoalController` 绑定到 `goalPort` 并注入 `input.js`；打开输入框调用 `refresh`，可见时每 10 秒只读刷新。`application.js` 的身份 Proxy 在 instance/backend/Bot/profile/character/session 切换时调用 `reset`，立即清空旧运行快照并 abort 旧请求。[依据](application.js)：`createPetApplication`、`collectElements`。
- [调用] `goal.js:refresh` 只读取 `/workbench/state`，为已有发送/停止按钮提供准确运行快照；携带当前桌宠 user/real_user/character 身份，角色 agent 留空。scope ticket、generation 和 AbortSignal 拒绝迟到、已切换或已关闭的响应；同运行旧 epoch/数值 revision 不覆盖新快照，opaque 角色 revision 仅原样回传。读取失败清除可停止快照；不再轮询目标和待答问题。[依据](goal.js)：`refresh`、`reset`。
- [调用] `chat.requestActiveTurnStop` → `goalPort.stop` → `POST /workbench/stop`：先取得可停止快照并带原 `run_id/expected_execution_epoch/expected_revision`；重复触发去重，受理或冲突后复读。无准确快照明确未确认，不回退身份式 `/think/stop` 误停新运行。受理不代表终态，本地订阅/播放取消仍留在原聊天控制器。[依据](goal.js)：`stop`；[聊天实现](chat.js)：`requestActiveTurnStop`。
- [调用] 工作台从原右键菜单打开，目标编辑、问答和运行诊断留在工作台；桌宠输入区不常驻目标、恢复或维护摘要。[依据](ui.js)：`bindUi`；[窗口实现](window.js)：`openWorkbenchWindow`。
- [调用] `input.js:submitChatInput` 将空草稿且有运行/播放活动的提交交给 `chat.interruptReply({announce:true})`；有文字或已就绪附件时仍调用 `chat.sendMessage`，运行中的后者走 `/think/steer`。附件导入期间不吞草稿。[依据](input.js)：`submitChatInput`；[聊天实现](chat.js)：`sendMessage`。
- [依赖] `status.js:updateActivityControls` 读取 `chat.isReplyActive`、文字与附件状态，提供圆按钮 Stop/Send/插话状态；带草稿时菜单 Stop 仍可停止，且不发送、不清空草稿。目标行及其独立 Stop 已移除。[依据](status.js)：`updateActivityControls`；[输入事件](ui.js)：`bindUi`。
- [联动] 修改工作台 endpoint/DTO 或桌宠身份时，核对 [共享认证传输](../desktop-conversation-transport.js) 的 `conversationTarget` 白名单与 [工作台 API](../workbench/transport/api.ts)。目标、授权和问题仍归后端，不写 localStorage；`settings.js:buildSettingsSnapshot` 同步透出只读 `currentVisual` 与 `desktopActivity`，供书桌角色会话对齐桌宠形象与共听上下文，书桌角色流经既有 `_desktop_turn_event`（`plugins.js` → `chat.js:backgroundTurns`）同步驱动桌宠表情、分句气泡与受 `voiceEnabled` 控制的配音。[依据](goal.js)：`refresh`；[平台端口](platform.js)：`createPlatform`；[快照](settings.js)：`buildSettingsSnapshot`。

## 录音、普通配音与真实播放

- [voice.js](voice.js)装配 `voice/recording.js`、`call.js`、`single-turn.js` 与 `presentation.js`。录音和通话共用 [captureMicrophone](../voice-capture.js)，默认 15 秒有界等待；abort 不撤销操作系统权限请求，取消／超时后迟到流逐 track 关闭。输入 revision、controller 与 disposed 检查阻止旧结果改新状态；`opening` 显示取消，不代表已获设备或已建立通话。
- [tts.js](tts.js)负责普通配音队列、合成预取和本地播放 token；第一句可先预览，后续文本在对应音频开始回调中展示。晚到分句唤醒当前 token 拥有者的唯一下一句合成槽，不额外开第二个预取请求；停止、静音或新回复使旧结果失效并释放 URL。`waitForTtsAudio` 先装结束／错误监听再 `play()`，启动与播放均有等待上限，取消释放等待；旧播放仅释放自己的 object URL，不清理后继音频。合成／设备失败保留可见状态与文字阅读降级，不能把排队或 WAV 成功当实际播放。
- 双文本队列保留所属组完整 `displayText` 和 presentation key；同组音频细分不重复重置气泡，下一组预取/合成完成不提前切字幕，失败或仅显示组仍保顺序。当前组级随播放呈现不是跨语种逐字/声学时间对齐；历史“显示与配音两条流”不能抹去组级播放边界。声音 style 与视觉 emotion 分开，配置/服务选择见[合成专题](../../../companion_v01/voice/docs/synthesis_playback.md#speech-units)。
- `hasLocalTtsPlayback` 与实时语音各自的播放事实汇入 [settings.js](settings.js)快照，再经控制中心 view-model 显示 speaking；合成等待可停止，但不直接算正在说话。客户端开始回调也不证明扬声器可闻，静音、设备与听感仍需现场核验；首句请求耗时和预取调度估算不是端到端首声或实际句间空白。

隔离验证：`node scripts/voice-capture-smoke.mjs`、`node scripts/tts-presentation-smoke.mjs`、`node --test scripts/pet-voice-controller.test.mjs`；主窗口模块、媒体和网络端口由测试装配，不能代替原生麦克风、扬声器与 GPT-SoVITS 真模型验收。服务启动与推理维护归[语音地图](../../../companion_v01/voice/README.md#本地-gpt-sovits-启动与维护)，旧现场样本和后继用户听感完整见[2026-09-08 历史](../../../docs/archive/voice_runtime_20260908/tts_idle_cleanup_repair_20260908.md)。

## 屏幕观察与媒体目标

[activity.js](activity.js)只执行宿主下发的音乐工具命令：复核当前身份、scope和期限，先claim，再核播放器状态并complete；普通回复JSON中的activity不是播放副作用入口。[music/snapshot.js](music/snapshot.js)从当前本地/系统媒体选择活动，后端[提示渲染](../../../companion_v01/prompts/context/activity.py)仍有桌宠与AUDIO_PLAYBACK门禁，并区分视频/未分类媒体。音乐准备、时间线和持久共听归[音乐地图](../../../companion_v01/music/README.md)，不由纯提示渲染触发，也不能用[早期V0](../../../docs/archive/desktop_visual_activity_foundations/desktop_activity_runtime_v0.md)的“不做/不写长期记忆”概括整个现行系统。命令入队、claim、complete及实际可闻播放仍分层。

新桌宠回合不隐式读取剪贴板或附带窗口标题；手动粘贴文字、图片/文件附件仍走明确输入链。书桌感知设置页 [PerceptionPage.vue](../workbench/settings/pages/PerceptionPage.vue) 与 [隔离retirement检查](../../scripts/desktop-perception-retirement-smoke.mjs) 执行生产迁移、保存、请求构造及旧命令拒绝。按需窗口工具仍经绑定设备与能力权限准入，关闭屏幕共享只停止采样，不等于撤销独立设备工具权限；历史兼容字段的解析归[后端提示](../../../companion_v01/prompts/context/desktop.py)，不能因此恢复前端自动采集。

[screen-observation.js](../screen-observation.js) 持有按范围隔离的有界采样与准备状态；时间拼图按采样先后纵向排列，末帧已在最后一格，不重复附送。共享授权、拒绝、停止、切角色/会话和迟到请求处理在 [perception.js](perception.js)；后端每图时间标签与原图路径见[视觉地图](../../../companion_v01/vision/README.md)。图片没有声音，采样时间不等播放器进度或回复送达时刻；图像标签不保证模型正确理解画面。

[media-awareness.js](../media-awareness.js) 保守区分歌曲、浏览器媒体和视频；浏览器的系统 Music 标签不自动触发歌曲情绪或歌词。[system-media.js](system-media.js) 投影进度/倍率与 `hasTimeline`、`hasCover`/`coverKey`，并在视频切换或位置跳变时清旧采样、请求中断旧主动回合；没有可用系统时间线时保留未知（`positionSeconds: null`、`hasTimeline: false`），完整歌词仍可展示但不编造高亮位置，不能保证精确进度或撤回已说出的内容。主动观察排除暂停歌曲，普通控制仍可选择暂停目标。专辑封面按曲目身份通过原生命令 `get_system_media_cover(expectedTrackKey)` 按需拉取，带字节上限（512 KiB）、格式校验与双端 LRU 缓存；歌词与封面异步结果均校验当前 `trackKey` 与请求序号防切歌串台。

跨窗媒体状态按全量与轻量分离：[settings.js](settings.js) 的 `SETTINGS_SNAPSHOT_EVENT` 仅在切歌、播放态/歌词/封面更新、窗口初始化或 `requestSnapshot` 重连时携带完整歌词 `segments` 与 `systemCover`；播放期进度校准走 `SETTINGS_MUSIC_PROGRESS_EVENT` 轻量载荷（状态、时间轴锚点、时长、`hasTimeline`、`lyricsRevision`、`coverRevision`，不含歌词全文或图片）。本地播放音量 `musicVolume` 与角色配音音量 `voiceVolume` 独立持久化（未实现的 `musicVolumeNormalization` 开关已移除，历史状态读取时忽略）；本地音轨无 `.lrc` 时优先查询轻量的 `/capabilities/music/lyrics`，未命中再回退后端音频时间线。

隔离检查：`node scripts/screen-observation-smoke.mjs`、`node scripts/media-awareness-smoke.mjs`、`node scripts/media-command-smoke.mjs`、`node --test scripts/pet-music-controller.test.mjs scripts/system-media-lyrics.test.mjs`。这些使用浏览器/原生端口替身，不操作真实播放器或验证扬声器；现场记录见[2026-09-12 观察与时延](../../../docs/archive/desktop_readiness_20260912/desktop_observation_media_20260912.md)，旧重复末帧布局与少量冷热样本不作为当前配置或性能保证。

[media-control.js](../media-control.js) 的媒体命令队列用当前控制器内存 Map 复用同 operation ID 的 Promise，动作冲突拒绝，串行执行且保留失败／unknown，不自动重发；两个新 ID 仍代表两个动作。`system-media.js` 的伸手动画与媒体 IPC 并行，不等600毫秒动画峰值。该队列与 Broker／Satellite 各自的去重不能合成跨进程持久统一媒体账本或全局 exactly-once；有限真实切歌、隐藏／重开及退出冷启动成绩见[2026-09-11 现场记录](../../../docs/archive/tool_latency_202609/latency_and_desktop_completion_20260911.md)，不是当前设备在线状态或本次验收。

## 验证

在 `desktop_pet_next/` 运行：

- `node --test scripts/pet-goal-shell.test.mjs`：单次运行快照读取、失败/空态、scope 切换、dispose、圆按钮与菜单 Stop；角色队列 opaque CAS、重复停止/冲突复读、无准确快照不写。
- `npm run check:pet-runtime`、`npm run smoke:pet-runtime`：named-port 契约、装配、生命周期和既有聊天回归。
- `npm run smoke:pet-browser`：真实主页面没有目标状态行，不轮询目标/问题；输入布局、圆 Send/Stop/插话与菜单 Stop 保留草稿。HTTP 来自隔离 fixture，不代表真实后台任务验收。
- `node --test scripts/pet-native-effects.test.mjs`、`node scripts/pet-native-effects-browser-smoke.mjs`：点击区域原生失败/慢请求/连续写入及明确完成回执；浏览器同回合流与最终载荷去重、下一回合重开、失败重试、历史与切换作用域。原生调用是隔离替身，不操作个人浏览器或真实窗口点击区域。
- `npm run build`；`git diff --check`。

原生工作台窗口打开/重开、真实授权与模型续跑由工作台和后端验收覆盖；浏览器 fixture 不证明原生窗口或真实模型链路。

角色恢复由 `backend.ensureBackendSession` → `/workbench/bootstrap`，沿 `platform.backendFetch` 的Bot短期凭据。恢复只展示latest_final，不重复发送工具效果；409角色冲突才生成新物理session，旧响应仍被scope票据拒绝。历史查询归workbench，无 `/sessions` 兼容入口。
