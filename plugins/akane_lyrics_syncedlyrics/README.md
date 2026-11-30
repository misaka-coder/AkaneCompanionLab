# 默认同步歌词查询插件

`akane.lyrics.syncedlyrics` 提供版本化程序服务 `music_lyrics` v1 的 `search` 方法；没有模型工具，不唤醒模型，不管理缓存或播放器状态，只依赖公开 `akane_plugin` SDK。

输入必填宿主已规范化的 `query`（1–321 字符：标题160＋歌手160＋空格）和按原配置排序的 `providers`（沿原配置最多八项，每项非空，不新增名称截断），并支持可选结构化提示 `title`、`artist`、`duration_seconds`（宿主仅在所选提供商 `input_schema` 声明对应字段时透传，不破坏仅接受 `query`/`providers` 的同契约插件）。当提供 `title` 且加载真实 `syncedlyrics` 模块时，`NetEase` 与 `Lrclib` 对候选曲目做歌名/歌手分字段严格核验、过滤非原唱翻唱/伴奏并按时长优选；其余提供商或未传 `title` 时回退原 `syncedlyrics.search` 调用链。输出为 `{status, reason, lrc}`；status 为 ready、not-found 或 unavailable。LRC 最多 256000 字符，超限明确拒绝，不截成半份歌词。空歌词与服务失败分别报告，不泄露库日志或远端异常正文。

保留原 syncedlyrics 的 `synced_only=True` → `allow_plain_format=False` → 旧无格式参数三种 API 兼容顺序，仅 TypeError 进入下一兼容分支。歌曲匹配、LRC 解析、缓存路径、trackKey 和桌宠时间字段仍属于宿主音乐模块。插件可被另一份同服务契约的实现替换，不需要迁移缓存或让 UI 认识查询库。

权限为 `network.read` 与 SDK 服务声明自动加入的 `service.provide`，服务声明 network 效果，调用沿原服务绑定、准入、执行预算及取消。库调用是阻塞第三方 Python I/O；取消是否已停止底层远端请求须沿宿主真实回执区分，不能把丢弃结果当作远端强停。

开发测试：`python -m unittest discover -s tests -v`。更新走正式 `test_source` → `stage_source` → 审阅精确权限 → `install`；源码修改不自动更新运行中的插件。依赖准备与 Windows 首次安装统一走 `scripts/install_dependencies.py`，从随仓源码构建 SDK/插件正式 wheel，以所选供应源解析依赖后执行 `pip check`；backend/full 均供给 syncedlyrics，构建工具为 setuptools>=77 与 wheel。普通启动的 `scripts/install_bundled_lyrics.py` 只在依赖已备齐后离线补装插件，不能替代依赖准备。ReadOnly 启动只检查、不安装；既有禁用与选择覆盖保留。宿主仅从正式 entry point 发现；当前目录存在不证明已安装或已启用。
