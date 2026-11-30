# Windows x64 便携包（维护者）

用户说明见[使用说明](使用说明.md)。发行包免编译，**首次使用需同意联网，不是全离线版**。只从新的、已审计 public export 构建，不从开发机 `.venv` 或既有 exe 复制运行环境。

1. 对固定提交执行 `scripts/export_public_alpha.ps1 -SourceRef <完整提交号> -OutputPath <新目录>`，通过公开源及资源审计。以只读输入在独立目录编译 `desktop_pet_next`；保留输入清单、exe SHA、锁文件及适用的前端许可证。未决许可不得随二进制分发。
2. 构建机需 full wheelhouse、独立校验的 `SHA256SUMS`、公开供应锁指定的 internal ZIP、与输入逐条相符的官方 PyPI 来源清单（`wheel`、`wheel_sha256`、`wheel_url`），以及锁定的 Astral Python 归档。构建机有这些文件**不代表**它们都进入包。原第三方 wheel、取证目录和 Python 运行时均不随 ZIP 分发。
3. `py -3.11 -B scripts/portable_windows/build.py --public-source <审计导出> --source-ref <完整提交号> --wheelhouse <full-wheelhouse> --wheel-sums-sha256 <SHA256SUMS哈希> --internal-bundle <内部wheel压缩包> --upstream-inventory <wheel-provenance.json> --python-archive <官方tar.gz> --frontend-exe <新exe> --frontend-sha256 <摘要> --frontend-notices <核准的前端许可目录> --output <不存在的目录> --version vYYYY.MM.DD-alpha.N`。构建时按公开锁分离内部 wheel 和上游下载项，编译 SDK 与歌词插件；任何未分类项目均失败。
4. 从最终 ZIP 解压到中文带空格的新目录，先验证拒绝联网不会初始化。再从 `启动_Akane.bat` 完成首次联网安装；自动化明确同意可使用 `bootstrap.ps1 Start --accept-downloads --port <空闲端口>`。核查桌宠、后端、设备及停止后端口释放；Status/Stop 不触发安装。另核验 ZIP 白名单和匿名下载的哈希；不要把无模型凭据的界面验收当作模型对话测试。
