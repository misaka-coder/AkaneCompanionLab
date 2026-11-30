# AkaneCompanionLab

中文 | [English](README_EN.md)

> **Windows Alpha / 学习与研究预览**
>
> Windows 用户请先看[一键启动](#windows-一键启动)，按发行包或源码选择相应步骤。项目仍在迭代，不建议直接用于生产环境；没有原生 Linux / macOS 桌面发行版。

**AkaneCompanionLab** 是一个运行在本地电脑上的 **AI 桌面陪伴与长程工作系统**：底层由 Python / FastAPI 驱动自研记忆内核与统一能力底座，桌面端由 Windows-first 的 Tauri 2 / Rust / Vue 3 / PixiJS 打造，包含透明悬浮桌宠、**「她的书桌」**工作台、沉浸场景「片刻小屋」与角色工坊，并可选接入 QQ。

它想做的不是“更聪明的问答套壳”，而是把**有温度的日常陪伴**与**真正能干活的长程 Agent**放进同一个本地桌面空间里。下面列出的每一项都能在当前源码里对上号，没做完的不写进来。

<!-- 演示视频与实机截图就绪后可在此处插入预览图或视频链接 -->

## 它不太一样的地方

**桌宠与「她的书桌」彻底统一，一次回复是一场“表现”。**
透明悬浮桌宠与「她的书桌」角色会话共享同一套回合协议与事件流：不管你在桌宠悬浮输入框还是在书桌里发消息，思考与执行轨迹、分段气泡、立绘表情切换和双文本语音（例如屏幕显示中文、语音播报日语 TTS）都会实时联动。书桌还支持自定义壁纸（日夜双槽位持久化）与四套配色明暗磨砂质感，既适合长对话也适合干活。

**「她的角落」无框音乐画卷 & 「她的记忆」窗边时光手账。**
- **她的角落**：通过 Rust 原生读取 Windows SMTC 系统媒体播放状态（歌名、封面与进度），结合在线同步歌词插件、可折叠低语共听胶囊与桌宠停泊模式，陪你一起听歌。
- **她的记忆**：直接浏览 MemCore 沉淀的「时光手账」（阶段回忆）与「一直记得」（长期印象画廊），支持毫秒级快开、真实情绪余温筛选与关键词检索，并可一键挂回书桌继续聊。

**统一时间线记忆，而且记得“发生过什么”。**
普通对话、群聊发言、结构化事件、工具调用/结果和最终回复进入同一条 MemCore Unified Timeline V2；同一轮共享稳定 `turn_id`，并行工具用独立 `correlation_id` 配对。最近原话随上下文水位自动沉淀为阶段摘要和长期语义记忆，压缩不会拆散完整工具分支；同步和流式调用都保留真实 provider 原文并按 provider-native projection 恢复历史。当前接线与权限边界见[记忆接入地图](companion_v01/memcore_integration/README.md)。

**长程多 Agent 协作、工作区与前缀缓存友好设计。**
除了主角色，书桌支持按本地项目创建多个持久化工作助手并派发子代理协同，提供跨轮次与上下文压缩的 `Goals` 目标锚点、任务级总用时计时、以及每轮改完代码后的文件汇总便签（可原位展开真实 Diff）。输入框支持 **`/` 快捷技能预载**与 **`@` 回忆书签挂载**——通过当前用户消息尾部注入实现，不破坏静态系统提示词与历史前缀缓存。

**三层可扩展能力生态（Plugin / Skill / MCP）与脚本编排。**
- **工具闭环与三档曝光**：工具按 `resident` / `on_demand` / `catalog_only` 分级曝光控制上下文开销；调用前严格校验参数，支持同轮并行、后台长任务、需要确认的动作审批，以及基于嵌入式 V8 沙盒的 `capability_exec` 脚本编排。
- **独立进程插件（`akane_plugin` SDK）**：通过隔离进程与制品来源审计运行外部能力（如同步歌词、文档生成、图像生成、五子棋等）。
- **Skills 按需加载与热发布**：常驻目录只放稳定名称和适用场景，按需加载完整 `SKILL.md` 与脚本；主人可让助手在工作区编写、校验并原子热发布新 Skill，下一轮即生效，详见 [`docs/akane_skills_hot_reload_v1.md`](docs/akane_skills_hot_reload_v1.md)。
- **MCP 接入**：支持连接、发现并管理标准 MCP 服务。

**角色是你的，能表达什么由真实资源决定。**
表情、服装、场景与 BGM 均来自运行时的权威资源清单，输出会归一化到真实存在的文件，不会凭空编造不存在的表情。通过角色工坊可以创建或导入角色、配置人设、校准立绘与声线；不同角色的记忆默认隔离。Akane（`akane_v1`）是项目自带的默认演示角色。

**片刻小屋（沉浸场景与剧本）、受控电脑/浏览器协同与多端共享。**
- **片刻小屋**：伴侣可展开为全沉浸式场景窗口，支持昼夜光影流转与多幕互动剧本，创作者可用 Markdown 编写剧情（详见 [`docs/story_markdown_guide.md`](docs/story_markdown_guide.md)）。
- **Computer Use 与浏览器协同**：依托 Tauri 原生 Windows 能力，在安全控制租约、前台焦点交接和显式权限开关下观察与操作桌面窗口，同时提供托管 Playwright 浏览器与受控个人 Chrome 适配。
- **一套后端，多个端**：桌宠、她的书桌与可选 QQ（OneBot / NapCat）共享同一个回合引擎与记忆底座，各端按自身形态裁剪表现和工具。

## 当前状态

| 模块 / 能力 | 状态 | 说明 |
| --- | --- | --- |
| FastAPI 后端与 MemCore 记忆 | 可用于本地学习与日常实验 | SQLite 本地持久化、统一时间线、自动分级压缩与记忆检索 |
| Tauri 桌宠 + 「她的书桌」工作台 | Alpha（Windows / WebView2） | 桌宠与书桌角色会话同步、多 Agent、壁纸主题、`/` 技能、`@` 书签 |
| 她的角落（音乐画卷）& 她的记忆（时光手账） | Alpha（Windows / WebView2） | Windows SMTC + 同步歌词共听、毫秒级回忆浏览与情绪筛选 |
| 沉浸场景与剧本（片刻小屋） | Alpha | 昼夜房间、PixiJS 渲染与多幕 Markdown 剧本演绎 |
| 电脑操作（Computer Use）& 浏览器协同 | Alpha | Windows 本机受控设备、托管浏览器与个人 Chrome 桥接 |
| 角色工坊 | Alpha | 创建、校准、导入与切换自定义角色包 |
| 插件（SDK）/ Skills / MCP | Alpha | 独立进程插件审计、Skill 热发布与 MCP 接入 |
| QQ / NapCat 渠道 | 可选（默认关闭） | 共享同一后端与记忆，在「她的书桌」设置页启用 |
| TTS / ASR / 视觉 / 图像生成等 | 可选 | 支持 Edge-TTS、GPT-SoVITS、Irodori、ComfyUI 等外部或本地服务 |
| Windows 一键准备/启动 | 可用 | 自动建 `.venv`、装依赖并引导首次模型配置 |
| Windows x64 发行物 | 见 [GitHub Releases](https://github.com/misaka-coder/AkaneCompanionLab/releases) 的 Assets | 桌面成品与源码是不同的下载项；不提供原生 Linux/macOS 桌面安装器 |

未实现或不可用的能力会返回明确状态，不会为了演示伪装成功。详细桌宠模块状态见 [`desktop_pet_next/README.md`](desktop_pet_next/README.md)。

## 架构概览

```mermaid
flowchart LR
    subgraph Desktop["Tauri 2 桌面端 (desktop_pet_next)"]
        Pet["透明桌宠 & 片刻小屋 (PixiJS)"]
        Desk["她的书桌 (Vue 3: 对话 / 多 Agent / 音乐 / 记忆 / 设置)"]
        Device["无界面设备执行器 (SMTC / 桌面操控)"]
    end

    QQ["可选 QQ / NapCat (OneBot)"] --> API["FastAPI 本地大脑 (companion_v01)"]
    Pet <--> API
    Desk <--> API
    Device <--> API

    API --> Memory["MemCore / SQLite 统一时间线与记忆"]
    API --> LLM["可配置 LLM APIs (OpenAI / Gemini / DeepSeek / Anthropic / Ollama)"]
    API --> Caps["能力底座 (CapCore / V8 编排 / Plugin / Skill / MCP / Browser)"]
    API --> Media["可选外部服务 (TTS / ASR / 视觉 / ComfyUI)"]
    Creator["角色工坊"] --> Packs["本地角色包 (CharPack)"]
    Packs --> Desktop
    Packs --> API
```

仓库按源码、工具、文档和本地私有材料分层：

- `companion_v01/`：FastAPI 后端与核心运行时模块（详见[后端开发地图](companion_v01/README.md)）
- `akane_plugin/`：公开插件 SDK 与子进程契约（详见 [`akane_plugin/README.md`](akane_plugin/README.md)）
- `services/`：共享 LLM / TTS 等服务客户端
- `web/assets/`：后端与桌宠共用的图片资源（不是 Web 聊天客户端）
- `desktop_pet_next/`：Tauri 2 / WebView2 桌宠与「她的书桌」主线（详见 [`desktop_pet_next/README.md`](desktop_pet_next/README.md)）
- `desktop_pet_creator_kit/`：角色包样例与创建校准工具
- `skills/`、`plugins/`：内置 Skill 与随仓插件源码
- `tests/`：Python 回归与契约测试套件
- `docs/` / `documents/`：架构地图、设计与验收文档
- `scripts/` / `maintenance/`：启动、依赖安装、热替换、构建与验收脚本
- `local_research/`：本地私有研究资料，已被 Git 忽略

更详细的目录布局见 [`docs/repository_layout.md`](docs/repository_layout.md)。开发新工具、窗口或插件请从[开发入口](docs/DEVELOPMENT.md)与[项目地图](docs/PROJECT_MAP.md)进入。

## Windows 一键启动

**想直接使用，不想编译？** 到 [GitHub Releases](https://github.com/misaka-coder/AkaneCompanionLab/releases)，展开目标版本的 **Assets**。有 `AkaneCompanionLab-…-windows-x64.zip` 时下载这一项，而不是 GitHub 自动生成的 **Source code (zip)**。完整解压到可写目录后双击 `启动_Akane.bat`。Windows x64 成品使用随包解释器和已编译的桌宠，不要求安装 Python、Node.js 或 Rust；桌面窗口仍依赖 Microsoft Edge WebView2 Runtime，使用云模型仍需自备服务与凭据。没有 Windows 附件的旧版请走下面的源码流程。

**从源码启动或参与开发：**

1. 安装 Python 3.11 或更高版本，并在安装器中勾选 `Add Python to PATH`。
2. 双击 `启动_Akane.bat`。
3. 首次运行会自动创建 `.venv`、安装 Python 依赖并生成高级配置用的 `.env`。
4. 如果尚未配置模型，桌面端会自动打开**「她的书桌」设置页（模型配置）**。选择服务商、检测模型、测试 API 后保存即可生效。

之后日常使用只需双击同一个 `启动_Akane.bat`。想要体验全屏沉浸剧场时，双击 `启动_片刻小屋.bat`。

> 旧入口 `start_akane_next.bat`、`start_akane_local_test.bat`、`start_akane_local_qq_test.bat`、`start_akane_local_capabilities.bat` 和 `启动_Akane桌宠.bat` 在无参数双击时均会自动转发到同一公开入口（显式传参时保留原开发/验收行为）。QQ 是同一运行环境中的可选渠道，直接在书桌设置页启用即可，不会拆出另一套角色、模型或记忆。

**配置与数据存放**：
- 可视配置支持 OpenAI、DeepSeek、Google Gemini、Anthropic、Ollama 及其他 OpenAI 兼容服务；API Key 仅保存在被 Git 忽略的 `%LOCALAPPDATA%\Akane\users_data\_local\model_service.json`（前端接口只返回 `hasApiKey`，不回传明文密钥）。`.env` 继续作为服务器部署和 CHAT / AUX / TEXT / VISION 高级分工入口。
- 角色包、记忆库、桌宠状态和运行日志统一保存在 `%LOCALAPPDATA%\Akane\`，卸载或迁移只需处理这一个目录；高级部署可通过 `AKANE_DATA_ROOT` 指定其他绝对路径。

**启动器模式与生命周期管理**：

启动器默认使用 `Auto` 模式：已有本机构建产物时直接启动；首次无构建产物且具备 Node.js 与 Rust 时自动构建 Tauri 桌宠（后续更新请显式传 `-Rebuild`）；工具链缺失时明确报错，不悄悄降级。

```powershell
.\start_akane.bat -Mode Backend   # 仅启动后端，不打开桌面窗口
.\start_akane.bat -Mode Desktop   # 明确启动桌宠模式
.\start_akane.bat -Action Status  # 只读查看后端、设备和桌宠 UI
.\start_akane.bat -Action Doctor  # 只读检查实例清单和运行标记
.\start_akane.bat -Action Stop    # 仅停止当前实例拥有的进程
.\start_akane.bat -Action Restart # 排空写入并重启前后端
```

重启前启动器会先请旧后端优雅收尾（排空队列和记忆摘要写入），不会强杀仍在写记忆的进程；如确需在关闭窗口后强制重启，可使用 `.\start_akane.bat -ForceRestart`（未落盘写入可能丢失）。`Stop` 不会误杀端口上的未知进程或其他实例。

只准备环境或只做环境自检：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass `
  -File .\scripts\bootstrap_akane_windows.ps1 -PrepareOnly

powershell -NoProfile -ExecutionPolicy Bypass `
  -File .\scripts\bootstrap_akane_windows.ps1 -CheckOnly -Mode Backend
```

### 第一次启动会发生什么

每一步都会在终端打印 `[INFO] / [OK] / [WARN] / [FAIL]`；看到 `Compiling …`、`Downloading …`、`Resolving …` 属于正常下载或源码编译。

| 阶段 | 你会看到什么 | 预估耗时 |
| --- | --- | --- |
| 准备 Python 环境 | `Creating .venv with Python …` / `Installing Python dependencies…` | 首次 3–8 分钟（视网速） |
| 准备桌宠依赖 | `desktop_pet_next/node_modules not found. Running npm install...` | 首次 1–3 分钟 |
| 构建 Tauri 桌宠 | 进入 `[首次构建提示]` 后开始 cargo `Compiling akane_desktop_pet_next…` | 首次 5–15 分钟（仅首次） |
| 启动后端 | `Starting backend with: …` / `Backend log: …` | 数秒 |
| 启动设备执行器 | `Desktop device executor PID: …` / `is online …` | 数秒 |
| 启动桌宠 | `Starting Akane Next for instance …` / `Desktop UI is ready …` | 数秒 |
| 配置模型 | 「她的书桌」设置页自动打开模型配置 | 保存后立即生效 |

- 默认后端地址为 `http://127.0.0.1:9999`（健康检查 `/health`）；启动排障可先看终端最后一行 `[FAIL]` 以及 `%LOCALAPPDATA%\Akane\logs\akane_backend.local-default.log` / `.err.log`。
- 桌宠每次最多等待 120 秒上报界面就绪，超时未初始化会自动清理并仅重试界面一次（保持后端与设备执行器运行），失败记录保存在实例目录的 `run/desktop-ui-startup-failure.json`。详见[窗口保护地图](desktop_pet_next/README.md#立绘与窗口保护)。

## 平台与客户端边界

| 能力 | Windows | Linux | macOS |
| --- | --- | --- | --- |
| FastAPI 后端 | 主要验证平台 | 源码可运行（手动安装） | 源码可运行（手动安装） |
| Tauri 桌宠 / 她的书桌 / 角色工坊 | Alpha，Windows-first | 未承诺 | 未承诺 |
| QQ / NapCat | 可选 | 取决于外部 NapCat 环境 | 取决于外部 NapCat 环境 |
| Windows 系统音乐（SMTC）/ 窗口操控 | 支持或结构化降级 | 不支持 | 不支持 |

当前“多端”指 Windows 桌宠、她的书桌和 QQ 共享同一后端与角色包协议，不表示每个桌面系统均具备同等完成度的原生客户端。项目不捆绑本地大模型；云端 API 硬件门槛最低，本地推理可通过 Ollama 等兼容端点接入。

开源与打包发布门槛见 [`docs/open_source_readiness_v1.md`](docs/open_source_readiness_v1.md) 和 [`docs/productization_release_gate_v1.md`](docs/productization_release_gate_v1.md)（其中能力状态表为 2026-06-16 历史快照，现行状态以各模块地图和最新验收为准）。

## 最小后端安装与独立包生态

建议使用 Python 3.11。基础后端不要求 Rust、Node.js、QQ、CUDA 或本地 Embedding 模型。

Akane 的核心内核（`memcore-kernel`、`capcore` 系列、`charpack-core`、`promptpack-core`、`voicecore`、`channelcore-onebot`）已拆分为独立版本化发行包（锁定于 `requirements-packages.txt`），不依赖维护者本机源码路径。首次安装默认从已锁定的[官方内部包与对应源码](deploy/public-package-supply.json)按 SHA-256 校验安装，也支持本地 `package_wheels/`、`-PackageWheelhouse` 或自定义包索引。完整说明见[后端安装](docs/backend_installation_v1.md)与[Linux 能力表](docs/linux_backend_capabilities_v1.md)。

### Windows 手动启动后端

```powershell
python -m venv .venv
.\scripts\bootstrap_akane_windows.ps1 -PrepareOnly -Mode Backend
Copy-Item .env.example .env
# 编辑 .env 配置 LLM API，最小部署可保留 EMBEDDING_PROVIDER=hashed / ENABLE_VECTOR_MEMORY=false / QQ_BRIDGE_ENABLED=false
.\.venv\Scripts\python.exe launch_akane_memory_v01.py
```

### Linux / macOS 后端

```bash
python3.11 -m venv .venv
./.venv/bin/python scripts/install_dependencies.py --profile backend
cp .env.backend.example .env
# 编辑 .env 配置模型 API，再启动：
./.venv/bin/python launch_akane_memory_v01.py
```

`--profile backend` 跳过文档/媒体工具、Playwright 与本地 ML；需要完整宿主可选能力时改用 `--profile full`。

<details>
<summary>维护者参考：独立包发布契约、跨包 Smoke 与历史 Petdesk 兼容工具链</summary>

- **独立包维护与审计**：
  - `memcore-kernel` 的导入名为 `memcore`，作为当前主记忆后端；抽包回填规则见 [`docs/package_reintegration_policy_m63.md`](docs/package_reintegration_policy_m63.md)，独立性契约见 [`docs/package_artifact_independence_m64.md`](docs/package_artifact_independence_m64.md)，生态组合与宿主蓝图见 [`docs/extracted_packages_ecosystem_v0.md`](docs/extracted_packages_ecosystem_v0.md) 与 [`docs/ai_product_host_blueprint_v0.md`](docs/ai_product_host_blueprint_v0.md)，OneBot 边界见 [`docs/channelcore_onebot_akane_integration_v0.md`](docs/channelcore_onebot_akane_integration_v0.md)。
  - 升级 `requirements-packages.txt` 精确版本时，须同步部署已验收 wheel 并更新 `package_wheels/` 或 `deploy/public-package-supply.json`；清单版本与锁文件不一致时会明确报 `package_supply_public_lock_version_mismatch`，不绕过摘要核对。
  - 常用维护者校验：

```powershell
.\.venv\Scripts\python.exe .\scripts\smoke_extracted_package_ecosystem.py
.\.venv\Scripts\python.exe .\scripts\smoke_ai_product_host_turn.py
.\.venv\Scripts\python.exe .\scripts\audit_extracted_packages_release.py
.\.venv\Scripts\python.exe .\scripts\build_extracted_package_wheelhouse.py
.\.venv\Scripts\python.exe .\scripts\verify_extracted_package_independence.py
```

- **历史外置 Petdesk release runtime 兼容入口**（非当前 `desktop_pet_next` 公共主线；当前主线见[Next 地图](desktop_pet_next/README.md)，已接线兼容协议见[Petdesk owner](companion_v01/channels/desktop/docs/materials_and_petdesk.md#petdesk)）：

```powershell
.\start_akane_petdesk_release.ps1
.\start_akane_petdesk_release.ps1 -BuildFirst
.\scripts\check_petdesk_release.ps1
.\scripts\accept_petdesk_release.ps1
.\scripts\export_petdesk_release_bundle.ps1 -CheckOnly
.\scripts\audit_petdesk_release_bundle.ps1 -BundleRoot <bundle>
.\scripts\release_petdesk_bundle.ps1 -CheckOnly
.\scripts\stop_petdesk_runtime.ps1
```

  完整构建、启动、doctor、acceptance、bundle 导出/审计、release pipeline、smoke、dry-run、停止与排障见 [`docs/petdesk_operator_guide_m54.md`](docs/petdesk_operator_guide_m54.md)；收尾边界见 [`docs/petdesk_release_closeout_m61.md`](docs/petdesk_release_closeout_m61.md)（后续重点转向 Live2D 产品化）。

</details>

## 测试与验证

维护者运行仓库测试前，先在 `.venv` 中安装开发测试依赖（普通用户的 `backend` / `full` 安装不包含）：

```bash
python -m pip install -r requirements-dev.txt
```

仓库统一验证入口为 `scripts/verify_akane.ps1`：

```powershell
.\scripts\verify_akane.ps1 -Tier Quick       # 快速隔离回归（不联网、不启真实后端；旧入口 .\run_quick_regression.ps1 仍兼容）
.\scripts\verify_akane.ps1 -Tier Full        # 与 Windows CI 对齐的完整回归（Python、桌宠构建与 smoke、Tauri、公开导出审计）
.\scripts\verify_akane.ps1 -Tier Acceptance  # Full + 真实双实例与生命周期验收
```

首次运行 Full / Acceptance 前请先执行 `npm --prefix desktop_pet_next ci`；可配合 `-CheckOnly` / `-Json` 预览阶段计划。QQ 工坊能力与本机依赖自检可运行 `.\run_qq_workshop_self_check.ps1`（说明见 [`docs/qq_workshop_capabilities_v1.md`](docs/qq_workshop_capabilities_v1.md)）。

## 使用 AI 协助部署

你可以让 AI 编程助手先阅读 `README.md` 和 `desktop_pet_next/README.md`，再结合本机环境执行安装与诊断。请始终：

- 自己确认命令作用后再授权执行；
- 不要把真实 `.env`、API Key、Cookie、聊天数据库或私人角色包发给模型；
- 不允许助手用假结果代替缺失依赖；
- 先确认后端健康与 `npm run doctor`，再排查桌宠问题；
- 未明确配置 NapCat 前保持 `QQ_BRIDGE_ENABLED=false`。

## 公开发布与素材

本地开发目录可能包含仅供开发测试、未确认再分发权的媒体资源，请勿直接公开原始 Git 历史。使用安全导出脚本生成无历史公开快照：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass `
  -File .\scripts\export_public_alpha.ps1
```

默认演示角色 Akane（`akane_v1`）的立绘随包可分发；其余需要图片的位置使用中性占位图保持构建路径。详见 `ASSETS_LICENSE.md`、`THIRD_PARTY_NOTICES.md`、`PUBLIC_RELEASE.md` 与 `docs/productization_release_gate_v1.md`。

## 🌟 写在开源之后：想和大家一起把她变得更好玩

坦白讲，我并不是什么资深工程师，只是一名普通的热爱二次元的大学生。这个项目的起步，全凭一腔对“真正能融入日常的桌面伴侣”的执念，以及这一路和 AI 伙伴结伴探索、一步步调试出来的成果。

在底层逻辑和系统流程上，我尽量用最严谨的态度去打磨它——让记忆不穿帮、让工具调用不发疯、让日常相处有真实的连续感。这些硬核的机制现在已经运转得很平稳了。

但我自己**并不擅长现代化前端、视觉动效和 UI 艺术设计**。看着桌角小小的桌宠和慢慢搭起来的书桌，我依然常常冒出很多天马行空的脑洞：
- 想要更灵动的互动小表情、更细腻自然的动作反馈；
- 想要把“片刻小屋”和桌面小角落做得更有趣，甚至能和她一起玩更多桌面小游戏；
- 想要更唯美的光影、桌面小挂件，以及更多甜甜的日常互动剧本……

光靠我一个人的审美和精力，很难把这些浪漫的构想都打磨到位。这也是我决定把它开源的最大原因——**我相信开源社区里一定有许多和我一样喜欢二次元、喜欢桌面伴侣的朋友。**

**无论你是：**
- 🎨 **前端 / 动效小伙伴**：懂 Vue、Tauri、PixiJS 或 CSS 动效，想帮这片桌面小屋换上更惊艳的装潢与动效；
- ⚙️ **Python / 后端与插件开发者**：Akane 原生自带插件 SDK、Skill 与 MCP 能力协议，你可以轻松接入第三方 API、扩展新工具、连接游戏或外部生态；
- 🎮 **剧本创作者**：喜欢讲故事，想用直观的 Markdown 剧本系统写一段有趣的互动剧情；
- 🖼️ **画师 / 素材同好**：想设计更多可爱的原创角色包、差分表情或背景插画；
- 💡 **点子王 / 普通玩家**：只要你觉得“要是她能这样做就更好玩了”，随时来提想法！

如果你也期待桌面上能有一只真正有灵魂的陪伴角色，**欢迎随时加入进来！** 提个 Issue 聊聊天、写一个趣味插件、改一行样式、或者一起添砖加瓦都无比感激。让我们一起把她打造成最好玩、最温暖的开源桌面伴侣！

## 可选：音频分离环境

`separate_audio_stems`（人声/伴奏分离）和 `clean_voice_track`（AI 人声净化）是可选工具，需要本地 `ffmpeg` + `torch` + `demucs` + `deepfilternet` 环境（默认不开）。使用 NVIDIA GPU 时请安装 **CUDA 版 PyTorch**（详见 <https://pytorch.org/get-started/locally/>）：

```powershell
python -m pip uninstall -y torch torchvision torchaudio
python -m pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128
python -m pip install -U demucs
```

验证：`torch.cuda.is_available()` 返回 `True` 且 `python -m demucs.separate --help` 正常运行即就绪。

## 许可证

除非文件另有说明，项目有权授权的源码、脚本、测试和原创技术文档采用 **Apache License 2.0**。

角色、美术、场景、音频、Live2D 模型、商标和第三方素材不自动包含在 Apache-2.0 授权中。参见 `LICENSE`、`NOTICE`、`ASSETS_LICENSE.md` 和 `THIRD_PARTY_NOTICES.md`。
