# 音乐、歌词与共听开发地图

本目录负责歌曲身份、已有播放状态的组装、共听记录、在线歌词和音频时间线。设备采集与播放归桌宠通道，文件生命周期归材料服务，分轨与转录归插件，模型循环和提示正文分别归 Agent 与 prompts。

## 按问题定位

| 要改什么 | 先读 | 交接与状态归属 |
| --- | --- | --- |
| 回合何时准备音乐事实、同轮重复处理 | [feature.py](feature.py)、[装配与回合准备](#装配与回合准备) | Agent 初始准备 → MusicTurnContext → 提示渲染 |
| 跨平台歌曲身份、播放来源、歌词可信度 | [tracks.py](tracks.py)、[activity.py](activity.py)、[models.py](models.py) | context 组装当前事实 |
| 共听计数、冷却、账户隔离、近期歌曲 | [context.py](context.py)、[歌曲身份与共听](#歌曲身份与共听) | listening 仓库使用 Store 连接 |
| 控制开关、桌宠执行回执 | [控制设置与执行边界](#控制设置与执行边界) | profile 偏好与设备执行分别处理 |
| 在线歌词搜索、解析、缓存与提供商替换 | [歌词与时间线专题](docs/lyrics_and_timeline.md#在线歌词与缓存) | 路由装配 OnlineLyricsService，查询通过程序服务 |
| 音频来源、后台调度、转录质量和提示投影 | [时间线来源与调度](docs/lyrics_and_timeline.md#时间线来源与调度) | 同一时间线服务、后台 runner、Store 和材料服务 |

## 装配与回合准备

[engine.py](../engine.py) 把 Store、材料服务、共同 program_capabilities 和 BackgroundTaskRunner 注入 `MusicFeature`。组件创建一份 `DesktopMusicTimelineService`，以 [timeline/preparation.py](timeline/preparation.py) 的 partial 回调绑定分轨/转录；共听组装器惰性创建并复用。时间线服务缺失时，`prepare_timeline()` 返回 `timeline_service_unavailable`。

[agent/turns/preparation.py](../agent/turns/preparation.py) 在初始输入阶段调用 `MusicFeature.prepare_turn()`。输入须为桌宠且具有 AUDIO_PLAYBACK 能力，活动类型为 `audio_playback` 或 `vocal_performance`。只有无前端当前/下一句歌词、非系统媒体的活动才进入时间线投影：状态为 running/paused/interrupted 或已有进度时先尝试准备，否则只读投影。共听组装仅用于 audio_playback；可选准备或历史读取失败仍允许普通回合继续。

返回的 [MusicTurnContext](models.py) 仅携带 `timeline_prompt` 和 `co_listen`。提示层 [activity.py](../prompts/context/activity.py) 消费准备好的事实，同轮工具续调复用初始上下文；渲染不启动任务或增加共听记录。HTTP 时间线入口 [routes/desktop_pet.py](../routes/desktop_pet.py) 则直接调用 `prepare_timeline()`，以路由解析的 profile/session 定位材料。

## 歌曲身份与共听

`MusicContextAssembler.assemble()` 接收已有 audio_playback payload：经 tracks 去除前端拼接的歌手后缀、规范化标题/歌手/专辑，再用 activity 判断来源和歌词可信度。`TrackIdentity.key` 实际由规范化标题、歌手、album_hint 三部分组成；共听身份规则与歌词搜索清洗分别维护。low/none 可信度会清空 `lyric_window`，未知播放器保持 unknown；当前循环次数与收听模式只使用实现提供的 0/unknown。

[listening/repository.py](listening/repository.py) 将历史存入现有数据库 `co_listen_history`，主键为 profile + identity_key。组装器的播放判定是 status=running：播放时触达记录，其他状态读取单曲摘要。默认进度至少 30 秒才计数，同曲重复计数间隔 300 秒；触达总会刷新 last_listened_at，未过阈值可形成零次记录。近期查询只取正计数记录、排除当前歌曲并按最近触达排序。Store 不可用时组装器返回空历史，而非虚构次数。

[listening/summary.py](listening/summary.py) 为“我们的共听”提供 now/recent JSON 与相对时间标签，只查询、不登记播放。[音乐 HTTP 路由](../routes/capabilities_runtime/music.py) 组合该视图与权限设置；提示正文由 [prompts/context/music.py](../prompts/context/music.py) 渲染，共听表写入不属于 MemCore 对话持久化。

## 控制设置与执行边界

[preferences.py](preferences.py) 在调用方 Store 连接上按 profile 保存 pause/next/prev/recommend；缺少记录默认启用，显式 enabled=0 才撤销。批量保存是部分更新，未提供项保留，未知控制名跳过；实际设备能力和客户端作用域另行判定。

[tools/handlers/local_music.py](../tools/handlers/local_music.py) 适配模型请求，[bots/bindings/conversation.py](../bots/bindings/conversation.py) 接入 [LocalMusicControlService](../channels/desktop/music_control.py)。后者持有控制锁、pending 和完成去重：同 profile/session/pack/invocation 复用请求，卫星交付后等待客户端 claim 与执行回执。过期、取消或重复 claim 会被拒绝，未确认执行返回 execution_unknown；queued/交付成功不等于播放成功。

下载与文件登记由 [materials](../materials/README.md) 管理；时间线只消费已有作用域材料。分轨/转录的内部准备使用 `send_to_user=False`；生成文件、歌词 ready 和 ASR 质量标签都不能证明文件已发送或音乐正在播放。系统媒体控制、QQ 分享和搜索走各自渠道与工具入口。

## 验证与生效

| 修改范围 | 主要检查 |
| --- | --- |
| 组件装配、准备触发、同轮冻结 | [test_music_feature](../../tests/test_music_feature.py)、[test_turn_mainline_contract](../../tests/test_turn_mainline_contract.py)、[test_instance_writer_shutdown](../../tests/test_instance_writer_shutdown.py) |
| 身份、来源、共听、提示 | [test_music_context](../../tests/test_music_context.py)、[test_co_listen_route](../../tests/test_co_listen_route.py)、[test_desktop_activity_runtime_contract](../../tests/test_desktop_activity_runtime_contract.py) |
| 控制设置与真实回执边界 | [test_music_control_store](../../tests/test_music_control_store.py)、[test_music_control_permissions_route](../../tests/test_music_control_permissions_route.py)、[test_local_music_control](../../tests/test_local_music_control.py) |
| 歌词、提供商、时间线及插件产物 | [专题验证](docs/lyrics_and_timeline.md#验证入口) |
| 提示装配与开销 | [test_prompt_context_lifecycle](../../tests/test_prompt_context_lifecycle.py)、[test_tool_turn_prompt_snapshot](../../tests/test_tool_turn_prompt_snapshot.py)、[test_prompt_hotpath_efficiency](../../tests/test_prompt_hotpath_efficiency.py) |
| 宿主路由与集成 | [test_multi_bot_desktop_routes](../../tests/test_multi_bot_desktop_routes.py)、[test_bot_runtime](../../tests/test_bot_runtime.py)、[smoke_core_backend](../../scripts/smoke_core_backend.py) |

按修改范围覆盖空输入、缺能力、用户切换、重复播放/回执、失败、取消、过期和同轮冻结。真实播放器、外部歌词网站、音频设备和生产模型需另做现场验收；后端源码在进程重启后加载。
