# 歌词查询与音频时间线

两条链路分别消费歌曲元数据和已有音频材料；组件、共听和实际播放边界见[模块地图](../README.md)。

## 在线歌词与缓存

[routes/capabilities.py](../../routes/capabilities.py) 装配 [OnlineLyricsService](../lyrics/service.py)，注入配置、用户缓存根目录和 [LyricsPluginCaller](../lyrics/provider.py)。[音乐 HTTP 路由](../../routes/capabilities_runtime/music.py) 解析 profile/session，创建程序调用上下文并 await `resolve_lyrics_async()`；同步 `resolve_lyrics()` 与注入 search_func 可供独立调用方使用。

查询按以下次序处理：

1. 配置关闭优先返回 disabled；标题缺失返回 invalid_request。歌词搜索规则清洗标题/歌手（含常见播放器后缀、音频扩展名与 `(Live)`/`现场版`/`Official MV`/`Remaster`/`主题曲` 等版本噪声），歌曲身份规则仍归 tracks；默认在线源顺序为 `NetEase,Lrclib`（可通过 `MUSIC_ONLINE_LYRICS_PROVIDERS` 自定义覆盖）。
2. 按当前提供商快照确定缓存分区，默认先读缓存，再判断元数据可信度与服务可用性；传入 `forceRefresh` / `force_refresh` 为真时跳过缓存重查，但上游临时失败时绝不覆盖既有可用缓存。低可信度返回 low-confidence；缺服务或查询失败返回 unavailable，片段为空并保留原因。
3. `LyricsPluginCaller.search()` 消费 `music_lyrics` v1.search，仅在所选提供商 `input_schema` 声明对应字段时透传可选结构化提示（`title`/`artist`/`duration_seconds`），兼容仅接受 `query`/`providers` 的同契约插件。服务目录 ready 只表示契约可调用；查询库、候选曲目严格核验及外网请求由[默认歌词插件](../../../plugins/akane_lyrics_syncedlyrics/README.md)处理。结果返回时检查取消、来源 plugin_id、当前快照及 delivery_allowed，提供商退役/切换或撤销后的迟到结果不进入缓存。
4. [lrc.py](../lyrics/lrc.py) 解析多时间标签、去元数据/逐字标签、排序去重并限制片段和行长；无片段为 not-found，少于两句为 low-confidence，足够同步句才为 ready。公开结果保留 start/end，并从 start 补 time_seconds，兼容历史缓存与桌宠时间线读取。

[cache.py](../lyrics/cache.py) 将 schema=1 的 ready/not-found/low-confidence 保存到 profile 作用域目录，缓存键包含规范化标题、歌手、专辑和 provider：`ready` 正缓存长期有效；`not-found` 默认 3600 秒 TTL、`low-confidence` 默认 300 秒 TTL，超期或缺少时间戳的旧负缓存会自动失效重查，避免单次缺失永久锁死。默认提供商保留 `syncedlyrics` 来源键，其他插件按实际身份分区。临时文件在同目录写完后 replace 发布；缓存写失败不改变已经取得的查询结果。服务停用仍可读取已有缓存，配置关闭则在读缓存前返回，已有缓存文件保留。

[依赖安装](../../../scripts/install_dependencies.py)与[Windows启动](../../../scripts/bootstrap_akane_windows.ps1)通过[离线安装脚本](../../../scripts/install_bundled_lyrics.py)提供 wheel/entry point；[Bot插件装配](../../bots/bindings/plugins.py)只为已安装分发补默认选择，已有显式选择优先。ReadOnly 模式仅检查，不执行安装；插件启停和代次撤销归插件宿主。

## 时间线来源与调度

[DesktopMusicTimelineService](../timeline/service.py) 复用注入的材料服务、Store 和 BackgroundTaskRunner。来源由 [sources.py](../timeline/sources.py) 按活动中的 source_id/生成物/附件句柄逐个解析，要求当前 profile/session 可访问且文件真实存在；来源解析不会自行下载 URL。按 timeline_id 查找时也校验 profile/session。

`prepare_timeline()` 按 profile/session/source 查 [desktop_music_timelines](../../store/music_timeline.py)，用文件大小、mtime_ns 与 `music_timeline_vocal_v1` 版本判断可复用性：匹配的 ready，或最近 600 秒内更新的 pending/processing 直接返回。否则先落 pending；开启 `DESKTOP_TIMELINE_REUSE_TRANSCRIPT` 时尝试已有转录，剩余工作提交 runner 的 timeline lane。

`ok=true` 只表示准备请求形成了时间线结果；pending、scheduled=false 可以并存。缺 runner 或 submit 失败返回 scheduled=false，后台启动后再写 processing，结算 ready/failed。持久化和任务排空分别归 Store 与宿主 runner；当前复用判断基于状态/时间戳，不是跨请求任务锁或唯一执行凭证。

## 转录与质量

[preparation.py](../timeline/preparation.py) 通过共同能力端口调用 `akane.audio-separation.run.v1` 和 `akane.file-transcription.run.v1`，传当前 profile/session 的句柄与 `send_to_user=False`。这是 timeline 后台任务中的同步子操作；准入、资源限制和插件执行仍由共同能力链负责，文件交付与播放由各自服务负责。

准备结果须执行 succeeded、有 result 且 adapter_capability_status=ok，再从 generated_file_ready 事件取得产物句柄，在同一作用域解析。分轨 v1 合同规定第一个产物是 vocals；转录要求 JSON 不超过 8 MiB，且只有一个带 segments 的 transcript。缺插件、策略拒绝、资源耗尽、未确认执行、产物缺失或无法解析分别保留失败状态/原因。

`_transcribe_source()` 先拒绝纯伴奏，直接人声轨跳过分离；其他音频先分离人声并转录，人声不可用或为空时对原音频作 mixed 回退。配置中的模型/设备/语言等选项传给插件；质量标记为 vocal_asr 或 mixed_asr。`separation_reason` 随回退结果返回；服务最终持久化质量，失败时保存 error_message，不把质量标签当成播放证据。

[transcripts.py](../timeline/transcripts.py) 在同 profile/session 最近 ready 生成物中复用转录，兼容历史 `transcribe_media` 及插件 JSON：历史产物用 source_ids 匹配，插件 JSON 逐项检查 source.handle，避免把合并稿中其他来源的段落带入。读取大小上限 8 MiB，支持 JSON 与带时间区间的文本，统一清理文本/时间。复用片段经 ready 结算时默认标作 mixed_asr。

## 投影与提示

[views.py](../timeline/views.py) 选择进度附近片段：默认前 8 秒/后 10 秒、最多 3 段，优先靠近当前位置；窗口为空时取已有的前序片段。公开时间线只在 ready 时附片段，最多 1200 条，带 status/quality/ready_until_seconds 等字段。ready_until 是片段最大结束时间，不是实时播放进度。

滚动摘要与历史前缀兼容由 views 处理；[prompts/context/music.py](../../prompts/context/music.py) 的 `render_timeline_prompt()` 根据状态、质量和附近片段呈现正文，mixed ASR 提醒不确定性。`build_prompt_projection()` 委托该 renderer，回合准备将结果冻结为 MusicTurnContext；投影不足时保持缺少歌词的事实。

## 验证入口

| 范围 | 检查 |
| --- | --- |
| LRC、旧缓存、字段与 profile 隔离 | [test_music_lyrics_contract](../../../tests/test_music_lyrics_contract.py)、[test_backend_route_modules](../../../tests/test_backend_route_modules.py) 的音乐歌词用例 |
| 服务替换/停用、真实HTTP→程序服务、取消与迟到结果 | [test_lyrics_plugin_service](../../../tests/test_lyrics_plugin_service.py)、[test_local_capability_catalog](../../../tests/test_local_capability_catalog.py) |
| 离线安装与插件分发 | [test_bundled_lyrics_installation](../../../tests/test_bundled_lyrics_installation.py)、默认插件 README 中的独立测试 |
| 来源、触发、转录质量与提示片段 | [test_desktop_activity_runtime_contract](../../../tests/test_desktop_activity_runtime_contract.py)、[test_music_feature](../../../tests/test_music_feature.py) |
| 内部调用准入与转录产物 | [test_optional_media_binding](../../../tests/test_optional_media_binding.py)、[test_file_transcription_plugin](../../../tests/test_file_transcription_plugin.py)、[test_file_asr_consumers](../../../tests/test_file_asr_consumers.py) |

重点核对来源不匹配、缺能力、纯伴奏、人声为空、pending 未调度、用户切换、取消和提供商替换。隔离测试不等于外网歌词、生产插件/模型或真实播放器验收。
