# Windows x64 便携包（维护者）

用户说明见[使用说明](使用说明.md)。发行包免编译，**首次使用需同意联网，不是全离线版**。只从新的、已审计 public export 构建，不从开发机 `.venv` 或既有 exe 复制运行环境。

1. 对固定提交执行 `scripts/export_public_alpha.ps1 -SourceRef <完整提交号> -OutputPath <新目录>`，通过公开源及资源审计。以只读输入在独立目录编译 `desktop_pet_next`；保留输入清单、exe SHA、锁文件及适用的前端许可证。未决许可不得随二进制分发。
2. 构建机需 full wheelhouse、独立校验的 `SHA256SUMS`、公开供应锁指定的 internal ZIP、与输入逐条相符的官方 PyPI 来源清单（`wheel`、`wheel_sha256`、`wheel_url`），以及锁定的 Astral Python 归档。构建机有这些文件**不代表**它们都进入包。原第三方 wheel、取证目录和 Python 运行时均不随 ZIP 分发。
3. `py -3.11 -B scripts/portable_windows/build.py --public-source <审计导出> --source-ref <完整提交号> --wheelhouse <full-wheelhouse> --wheel-sums-sha256 <SHA256SUMS哈希> --internal-bundle <内部wheel压缩包> --upstream-inventory <wheel-provenance.json> --python-archive <官方tar.gz> --frontend-exe <新exe> --frontend-sha256 <摘要> --frontend-notices <核准的前端许可目录> --output <不存在的目录> --version vYYYY.MM.DD-alpha.N`。构建时按公开锁分离内部 wheel 和上游下载项，编译 SDK 与歌词插件；任何未分类项目均失败。
4. 从最终 ZIP 解压到中文带空格的新目录，先验证拒绝联网不会初始化。再从 `启动_Akane.bat` 完成首次联网安装；自动化明确同意可使用 `bootstrap.ps1 Start --accept-downloads --port <空闲端口>`。核查桌宠、后端、设备及停止后端口释放；Status/Stop 不触发安装。另核验 ZIP 白名单和匿名下载的哈希；不要把无模型凭据的界面验收当作模型对话测试。

### 本机 QQ 首配（便携实例）

`portable.py` 负责冷启动时把所选 QQ 配置绑定到本实例的 manifest 和进程环境；`portable_qq.py` 是包内同目录的标准库模块。新实例默认允许接入，但在主人填号之前运行时桥仍关闭，聊天启动不探测 NapCat。旧 manifest 的关闭状态保留；自定义部署引用不由向导接管。

宿主在核验本机实例后，使用包内隔离 Python 运行 `portable.py QQProfileStatus|QQProfileSave|QQProfileDisable --instance-id <本实例> --port <后端端口>`。保存通过 stdin 接受 JSON：`botQq`、可选 `masterQq`、可选 `onebotPort`（默认 3003）；端点固定为 IPv4 loopback。返回只含公开状态和是否需要重启，密钥不经 HTTP、参数或 stdout。两项凭据独立生成，以 Windows CurrentUser DPAPI 封装保存在 `user-data/config`；不应分发使用过的目录，NapCat 自身配置及备份也需保护。更换 Windows 用户后可显式重新保存并重新配置 NapCat。

保存或关闭只改下次启动配置。不强停正在运行的服务；使用同一端口完整停止便携实例、重新启动后再检查。可用 `python -B -m unittest scripts.portable_windows.test_packaging scripts.portable_windows.test_qq` 验证首次、重复、关闭、复用和错误恢复路径。与实际登录、消息收发的人工验收区分。
