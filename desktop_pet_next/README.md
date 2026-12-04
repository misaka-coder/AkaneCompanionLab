# Akane Desktop Pet Next

桌宠使用 Tauri/WebView2，源码开发使用本目录的 Vite、浏览器测试与 Tauri。
先看 [开发入口](../docs/DEVELOPMENT.md)，交互插件参考 [五子棋完整链路](../examples/desktop_features/gomoku/README.md)。

## Quick Start

普通用户使用根目录 `启动_Akane.bat`。本目录命令用于源码开发：

公共入口的 active profile、普通 Start 受管排空重启与显式后端复用，统一见[源码到运行实例指南](../docs/source_to_runtime_update_v1.md)；`start_akane_next.ps1` 分别等待真实后端健康、设备 online 和 UI ready，不以进程存在代替各阶段结果。设备执行与视图连接的协议 owner 见[桌面通道](../companion_v01/channels/desktop/docs/transport_and_delivery.md)。

只打开 Agent 工作台可双击根目录 `打开_Akane工作台.bat`，或使用桌宠右键“打开工作台”。已有新版客户端时聚焦同一工作台，单纯打开窗口不重启后端；使用方法与数据流见[工作台地图](src/workbench/README.md)。

```powershell
# 仓库根目录；另一个终端运行后端
python launch_akane_memory_v01.py

cd desktop_pet_next
npm install
npm run tauri -- dev
```

独立源码后端默认 `http://127.0.0.1:9999`。已运行的命名实例使用自己的端口，开发前确认连接的后端与当前实例/Bot 一致。
`npm run doctor` 检查 Node、Rust、WebView2 和后端可达性；具体功能接线检查见下文。

## 当前入口

| 需要修改什么 | 实现 |
|---|---|
| 主窗口初始化、控制器组合 | `src/main.js` → `src/pet/application.js` |
| 聊天、流式回复、工具轮 | `src/pet/chat.js` |
| 桌宠聊天输入与发送/准确停止分流 | `src/pet/goal.js`、`input.js`、`status.js`；领域详情/问答与继续原运行复用工作台，见 [桌宠控制器地图](src/pet/README.md) |
| 气泡、表情、语音表现 | `src/pet/bubble.js`、`voice.js`、`tts.js`、`src/visual-renderer.js` |
| 气泡主题与工坊选择 | `src/bubble-themes.js` 维护主题标识和标签，`src/pet-surface.css` 实现外观；`src/workshop/calibration.js` 保存当前服装的选择 |
| 拖动、抛掷、碰撞及交互表情释放 | `src/pet/window.js`；静止后的表情恢复交给 `src/pet/music/emotion.js` |
| 屏幕采样、自动观察停滞、评估结果与暂缓原因 | `src/pet/perception.js`、`src/screen-observation.js`；状态经 `settings.js` → 控制中心 perception 视图 |
| 客户端状态、切换与旧响应 | `src/pet/state.js`、`scope.js`、`lifecycle.js` |
| 设置 | `workbench.html?settings=1` → [src/workbench/settings/](src/workbench/README.md)；主窗口命令在 `src/pet/settings.js`，共享事件定义在 `src/shared/settings-events.js` |
| 工作区 | `workspace.html` → `src/workspace/`；[状态与交接](#工作区与角色工坊) |
| 角色工坊 | `workshop.html` → `src/workshop.js` → `src/workshop/application.js`；[状态与交接](#工作区与角色工坊) |
| Agent 工作台 | `workbench.html` → [src/workbench/](src/workbench/README.md)；她的书桌：真实角色/工作会话、工具观察、资源和独立原生窗口；外观原位升级，`?demo=1` 仅开发环境隔离样例 |
| Artifact 图片验收 | `src/artifact-blob.js` 统一实例/完整性头、禁止重定向、有界流与 SHA-256；工作台提供作用域、鉴权、MIME 与 24 MiB 预算，Rust 下载独立校验 |
| 菜单、独立面板 | `src/pet/ui.js`、`panel.js`、`src/panel.js` |
| 动态立绘独立试用 | `mesh-trial.html` → `src/mesh-trial/`；`src/desktop-features.js` 的 `meshTrial` → `src-tauri/src/pet_windows/mesh_trial.rs`，只开独立透明置顶窗口，不改变主宠或连接后端 |
| 五子棋与构建时窗口接线 | `src/desktop-features.js` → 两处菜单、`vite.config.js`、`src/pet/application.js`；游戏仍在 `gomoku.html`、`src/gomoku.js`、`src/pet/gomoku.js`、`plugins/akane_gomoku/` |
| 原生窗口、命令和桥接 | `src-tauri/src/main.rs`、`pet_windows/`、`backend/` |
| 设备操作台账与阻塞原生调用 | `device_operation_ledger.rs`、`desktop_connection/execution.rs`；[关系与验证](src-tauri/docs/device-operation-runtime.md)：旧设备 epoch 回收、同 epoch 安全预算、blocking worker 去重与未知结果 |
| 电脑工具参数契约与哈希 | `src-tauri/src/computer_use/protocol.rs`；与后端 `computer_use/contracts.py` 同步，说明文本也参与哈希，见[联动关系](../companion_v01/computer_use/README.md#动作协议与诊断) |
| 个人 Chrome 连接、许可等待、任务标签与阅读/截图 | `src-tauri/src/personal_browser/{mod,session,mcp}.rs`；`observation.rs` 管理 AX 阅读投影、去重与分页；`tabs.rs` 管理任务标签归属、两阶段新建/关闭、同 key 回执查询及点击发现；书桌设置系统页 `settings/device-control.ts` 与 `SystemPage.vue`；`mcp_tests.rs`、`tabs_tests.rs` 是不接触 Chrome 的隔离 JSON-RPC 测试 |
| WebView2 运行中退出、透明空窗口与恢复 | `src-tauri/src/runtime/webview_guard.rs`、`runtime/launch.rs`；`startup.rs` 安装原生失败事件 |
| 多页打包、窗口权限 | `vite.config.js`、`src-tauri/capabilities/*.json` |

设置入口统一收敛到「她的书桌」（`workbench.html?settings=1&settingsPage=<id>`），`open_settings_window` 唤起/打开工作台并切到对应设置页。
设置命令与完成确认分开传输：`src/pet/settings.js` 每次执行完成发送 `SETTINGS_RESULT_EVENT`，携带自己的 `operationId`、结果与完成时观察；普通 `SETTINGS_SNAPSHOT_EVENT` 只传当前状态，可以合并。书桌 `src/workbench/transport/host.ts` 在发命令前先按 `operationId` 注册 `SETTINGS_RESULT_EVENT` 监听，`live.ts` 等待快照真值确认。
定向验证：`npm run test:settings-events`（验证 `src/pet/settings.js` 按 `operationId` 独立回报）、`npm run workbench:test`、`npm run smoke:settings-shell`。
程序调用插件服务可用 `src/pet/plugin-service.js`；小型无边框窗口可用 `src-tauri/src/pet_windows/docked.rs`。

实例、后端、Bot、主人、角色和会话六个身份字段统一在 `src/pet/scope.js` 的 `RUNTIME_SCOPE_FIELDS` 维护。请求票据按此顺序生成 key，`application.js` 的原状态 Proxy 也消费该列表，在身份写入时推进 revision 并清空旧运行快照；切走再切回仍使旧请求失效。各控制器继续持有自己的请求、播放和取消状态。

### 工作区与角色工坊

工作区由 `src/workspace/application.js` 管理生命周期、范围版本和刷新队列，`events.js` 管理 DOM/native 订阅及释放，平台访问集中在 `host.js`。`transport.js` 捕获目标并验证后端实例，`projects.js` 管项目列表/操作锁，`files.js` 管文件动作，`items.js`、`music.js`、`view.js` 管显示。范围切换（含 A→B→A）推进版本、取消 HTTP 并隔离旧结果；关闭时释放监听和计时器，迟到注册立即释放。摘要按 bot、用户和会话读取，角色包用于前端归属及写操作，不额外提供摘要按角色过滤。已提交的原生动作不能靠 HTTP abort 撤回；打开/定位/导出检查实际 `ok`，音乐命令已发送也不等于播放确认。聊天授权复用 `createDesktopConversationFetch`。

工坊由 `src/workshop/application.js` 显式组装每窗口独立的 `state.js` 状态与控制器；`selection.js`、`write-guards.js`、`catalog-controls.js` 管目标、写锁和按钮状态。角色包/设定/资料/剧本分别在 `catalog.js`、`persona.js`、`context-libraries.js`、`stories.js`；立绘、缓存、抠图与校准在 `portraits.js`、`asset-cache.js`、`portrait-cutout.js`、`cutout-jobs.js`、`calibration.js`。慢读取和写入完成须核请求、导航/目标及弹窗归属，旧图片读取失败只删除自己的缓存请求。`test-chat.js` 与 `test-transport.js` 使用隔离试聊 session/profile；校准及试聊沿用既有预览，原生文件与后端请求经注入的平台/传输边界执行。

### 原生命令与角色文件

书桌「另存为」：`src/workbench/transport/file-actions.ts` → Rust `workspace_files/downloads.rs`，沿当前书桌身份和鉴权下载，拒绝重定向，核对实例、大小、MIME 与 SHA-256 后进入 `workspace_files/saved_files.rs`。Windows 阻塞线程显示原生保存框、使用系统同名覆盖确认，取消不写文件；成功回执提供实际路径。「保存到桌面」保留原导出与自动避重名逻辑。「打开所在位置」只接受书桌近期已成功保存的路径，不重新下载或定位临时缓存。定向测试：`cargo test workspace_files::`（在 `src-tauri` 中运行）与 `npx vitest run src/workbench/transport/file-actions.test.ts`；原生弹窗外观与 Explorer 仍需 Windows 手工验收。

`src-tauri/src/main.rs` 注册命令，`startup.rs` 管界面初始化，`desktop_connection/device_runtime.rs` 管无界面设备运行。运行目录/配置在 `runtime/`；状态持久化与角色激活在 `pet_state/persistence.rs`；HTTP 实例验证与管理请求在 `backend/`。工作区上传/下载在 `workspace_files/{imports,downloads}.rs`，导出发布及命名冲突在 `local_files/exports.rs`；系统媒体执行/结果确认在 `native_system/media/`，窗口位置在 `pet_windows/placement.rs`。设备握手、会话和准入在 `desktop_connection/{handshake,session,validation}.rs`，协议声明在 `contracts.rs`。

角色包文件状态归 `character_packs/`：`paths.rs` 校验安全相对路径，`storage.rs` 独占创建本次临时文件，写入完成后替换，失败只清理本次文件，旧格式在成功替换后清理。归档读/校验/安装/导出在 `archive_*.rs`，身份与设定在 `authoring.rs`、`profile.rs`，资料库在 `context_libraries.rs`，立绘读写、编辑和校准在 `portrait_*.rs`、`appearance.rs`。这些原生命令由工坊调用；真实目录、平台动作及设备效果的验收独立于浏览器 fixture。

### 小型窗口的构建时组装

`src/desktop-features.js` 登记五子棋、手边物品、角色工坊及动态立绘试用的页面、窗口/命令名、各菜单位置和文案。五子棋使用 docked 窗口与真实控制器工厂；手边/工坊使用 standard 窗口，打开动作明确调用已有 windowPort，保留保存、状态提示和快照步骤。动态试用是独立 standard 原生命令入口，不保存主宠状态，不创建控制器或空桥接。`application.js` 只为确有控制器的描述注入原端口并在原时点登记桥接；业务状态和清理由原 owner/lifecycle 持有。

动态立绘试用 `meshTrial` 也使用 standard，显式 `openMode: "native"` 复用直接原生命令路径，不调用主宠的保存/快照或控制器。`open_mesh_trial_window` 以互斥锁串行创建/聚焦 `mesh-trial`，关闭后可新建；窗口为 420×720、透明无边框、可调整大小、置顶。独立 `capabilities/mesh-trial.json` 仅声明 close/start-dragging，不加入默认 HTTP 能力；页面通过 `getCurrentWindow()` 关闭或拖动自身，权限声明本身未额外限制目标 label。`requiresEvents: false` 声明该窗口不使用跨窗事件，checker 不要求事件权限。菜单发起方仍使用原有 panel → main 分发链，不给试用页增加桥接。

主窗口 `ui.js` 和独立 `src/panel.js` 在 `data-feature-menu="<surface>-<id>"` 的原位置生成按钮，主窗口退出时同时移除按钮与监听。面板仍沿原直接窗口命令及 `panel:action` 两步打开；主窗口的 action 分发使用描述绑定的原业务打开动作。Vite 从同一列表派生页面 input，移除描述会省略其菜单、实际控制器和页面入口。

原生实现、`main.rs` 的 `generate_handler!`、`pet_windows/mod.rs` 与 `capabilities/*.json` 继续显式登记。`scripts/desktop-features-check.mjs` 检查每个实际命令体：docked 核对停靠调用与事件两侧，standard 核对 WebviewWindowBuilder 的 label、页面及聚焦 label；公共检查覆盖脚本、菜单、模块和权限，无事件独立页显式声明免除事件权限要求。它供 Vite 与根目录 `check_desktop_feature.py` 复用，不生成 Rust 或权限。验收入口是 `test:desktop-features`、`scripts/desktop-features-browser-smoke.mjs`，以及显式提供构建 EXE 后的 `scripts/desktop-features-native-smoke.mjs`。

## 现有能力与边界

主窗口通过既有后端聊天链路处理文本、工具、语音、表情和记忆；当前模型输出由后端解析后交给表现层。
静态透明立绘配合 CSS 动效。角色资源优先由当前角色包提供，资源入口以 `src/pet/character.js` 为准。
发送与等待模型时，`bubble.js` 用小型动态三点表示正在处理；请求接收、等待秒数与重试原因保留在菜单运行状态，不反复写入对白。真实回复、工具前说明与失败提示继续使用正文气泡，回复或结束时清除等待表现；系统减少动态效果时三点静止。
气泡主题包括轻语、信笺、通透、墨色、樱花和月夜，在角色工坊 → 显示校准中选择并保存。主题继续使用角色包 `layout.outfits.<服装>.bubble.style`，桌宠与工坊预览共用同一套渲染和 CSS；旧主题标识保持有效，未指定时使用轻语，不自动覆盖已有选择。
拖动结束、取消或丢失鼠标捕获时，`window.js` 释放上次抛掷的表情占用；正常松手可以立即开始下一段抛掷。物理运动停止时先释放占用，再由共享恢复调度等待回复、语音等结束并选择当前待机表情。旧物理帧的原生异步返回不能重新设置已结束的交互表情。
屏幕共享负责采样，适度主动负责定期评估，两个开关独立。自动观察复用 `chat.beginTurn/endTurn` 的普通回合占用，不占用实时语音请求的标记；开口、未开口、失败和中断后均可继续调度。控制中心显示下一次评估、最近结果与暂缓原因，未共享屏幕时明确说明不接收画面；未开口不生成提示气泡。
实时语音、音乐与歌词、屏幕观察、主动搭话、工作区、商店和五子棋各有自己的控制器，新增交互复用这些入口。
浏览器预览能检查页面布局；原生权限、桌面操作、窗口和实际模型链路在 Tauri 中验收。

控制中心工具展示兼容三档：常驻原生、按需加载、仅目录（`catalog_only`）；来源组与单工具共用既有 click → `abilities.toolExposure.save` → `tool-exposure.js` → 后端会话选择保存链。仅目录收起简表，不卸载、不更改执行权限；用户操作与模型管理共用发布边界，普通改档等待记忆压缩或能力集合/公共契约变化触发重建。当前状态与目标偏好仍分别显示，不把保存偏好当作声明已发布。
工具展示页只编辑明确所选会话（session+character+profile），使用不透明内容revision做冲突校验；单工具/来源组发送set+精确ID，reset仅恢复本会话例外。无用户级默认/搜索控件，不清兄弟会话。普通改档待压缩或集合变化重建。旧显示字段只在首次显式写入无损归档，公开DTO不含恢复副本。

个人 Chrome 的“允许使用”只保存开关，不代表已连接。控制中心“连接 / 检查连接”通过既有设备控制桥异步启动连接器并检查 Chrome 许可；“断开连接”不关闭浏览器，停用会保存关闭选择。状态区分本机连接器启动/就绪、等待 Chrome 许可、已连接与失败；连接器 stderr 只作有界固定码分类，不向页面输出原日志、路径或凭据。检查仅保留标签数量，不保留/展示标题、地址或正文。超过 10 秒的许可请求保留同一连接器与请求，下一次检查继续收取结果；检查期间仍可断开、停用或操作电脑的停止按钮，旧代结果不能覆盖关闭后的状态。模型网页动作仍走原 broker、scope/epoch/lease 与输入权限，不通过设置检查取得页面证据。

个人 Chrome 的 `new_tab(url, request_key)` 与 `close_tab(tab_id)` 都是输入动作，经过 Host prepare/execute 与设备上的绑定复核；它们不要求无关页面的 observation，但不会绕过停止或输入开关。个人 Chrome 以浏览器 RPC 定位页面，不启动或依赖全局输入监视器，也不因其他窗口的鼠标键盘活动暂停；`control_lease.rs` 在 claim/check 两处按工具区分活动代次，仍共享 scope/epoch、互斥、停止与显式 handoff。页面动作复查文档 root UID/URL；click/fill 还要求已返回的原稳定 UID 与目标语义一致，不按树路径重绑，无关时钟/弹幕/同级插入不阻断。导航只需已选公开页与目标 URL，不要求无关 observation。浏览器观察不会确认 PCUse 的输入代次，handoff 回 PCUse 后仍需按原流程选窗/观察恢复。PCUse 的全局活动检测与观察确认不变。`new_tab` 的 8–64 位字母/数字/`_`/`-` key 在同 scope、epoch、浏览器会话内复用原操作台账；`status(request_key)` 只读取原回执，超时或未知结果不得换 key 重放，也不凭标签差集认领。固定 1.9.0 适配器成功 `new_page` 响应中的唯一内部 selected 标签才可成为 owned；该内部选中不是系统前台，有自动 fallback 提示时拒绝认领。创建成功但后续观察失败仍返回 `action_state=executed` 与 `tab_id`。仅当前会话确认创建的 owned 标签可关闭；关闭回执还要确认响应中目标已消失，不能把普通 RPC 成功当成关闭成功。断开、停用、换 scope 或真正重连会丢弃归属，不自动关闭任何页。

个人模式普通观察默认文字。`observation.rs` 按动作生成一次投影：snapshot 结构、elements 语义控件、read_text 带 ref/状态的 AX 文字；只抑制相同父子标签，不合并不同控件或评论的同名内容。结构每页至多 128 行，文字至多 7800 字符/512 行，二者另受约 24KB 字节预算约束；总捕获至多 8192 节点。超长文字分块续读，超大结构行明确标明 details_omitted 并提示 read_text。Host 将 next_cursor 包装为完整 continuation；续读继续原 view 的缓存行，不重新取页面/遍历整树，已展示 ref 可操作。新文字观察会替换旧 cursor。

screenshot / 显式 visual 直接采已选页面像素并核对前后 URL，不依赖 AX，也不宣称刷新元素 ref（input_ready=false）；此前有效 AX 可用于后续复查。hybrid 额外附图，图像错误/4 秒超时保留 AX 并返回 partial；主截图失败则明确失败，最多等待 8 秒。原生每请求总预算 24 秒、普通 RPC 最多 8 秒，Host 每阶段派发 30 秒。`mcp.rs` 保留一个未决 RPC 和一槽迟到完成，未知效果不得重发，后续只读请求有界排空后恢复；`connection_recovery` 仅报告迟到 RPC 结果，不改写原 action_state 或创建归属。明确断连仍清理会话。私有传输为 1.3.0/schema 3（输入不变，输出投影更新），需同步升级 Host 与桌宠，旧 offer 不匹配。

点击前后会刷新标签集合，新增的公开页面仅返回 `discovered_tabs`（`source=unconfirmed`、`owned=false`），不会自动选中、归属或关闭；需要显式 `select_tab` 后再观察。新建归属和点击发现均由 `session.rs` 调用 `tabs.rs`，底层 `mcp.rs` 只执行固定适配器契约，不能把来源未确认的页面提升为任务所有。

## 立绘与窗口保护

主宠的[薄渲染边界](../docs/desktop-pet-visual-renderer.md)仍是静态图片与CSS动效，`live2d_pending`不是SDK、模型或口型已经接通；独立mesh试用不改变该状态。[透明立绘与待机指南](../docs/desktop_pet_resting_portraits_v1.md)维护角色包阈值、alpha缓存、眼睛遮罩及取消/旧加载边界；其中素材安装、哈希和现场成绩保留原日期，不代表当前运行实例。待机选择归`src/pet/music/emotion.js`，资源与渲染分别归`character.js`及`src/visual-renderer.js`；主窗口命中返回码不能替代其他进程收到实际点击的验收。

启动阶段由[根启动器](../start_akane_next.ps1)的`Start-AkaneDesktopUi`与`Wait-AkaneDesktopReady[State]`核相同实例/PID回执；失败清理同时核PID启动时间，只处理该次UI。默认每次等待120秒，只有首次超时且从未看到匹配回执、确认原UI退出后才再启动UI一次；见过初始化进度、明确失败或进程退出不自动重放。结构化超时诊断`run/desktop-ui-startup-failure.json`成功后保留，不能把无回执恢复当WebView底层根因已修。

运行中故障另由`src-tauri/src/runtime/webview_guard.rs`监听主WebView的browser/render退出及render无响应，`runtime/launch.rs`使展示失效并拒绝迟到ready/激活；隐藏失败时尝试忽略鼠标。已可展示且距上次失败至少60秒才可UI-only恢复，否则退出；诊断读取/绑定失败也不强行恢复。GPU、utility和iframe退出不当主页面丢失。`run/desktop-ui-failure.json`保最后故障，后端与无界面设备进程不随UI恢复重启。原10-04/10-15/10-29反例、实际隔离进程及原入口恢复与未明原因完整见[历史记录](../docs/archive/desktop_visual_activity_foundations/desktop_pet_startup_visibility_guard_v1.md)。

隔离入口：`node --test --test-concurrency=1 scripts/resting-expression.test.mjs scripts/portrait-hit-regions.test.mjs scripts/portrait-idle-animation.test.mjs`、`node scripts/visual-renderer-smoke.mjs`。启动保护测试`tests.test_desktop_startup_guard`会创建并结束自建进程；原生`tests.test_desktop_webview_recovery`需显式提供EXE和隔离实例，不能对用户运行进程直接复演。旧现场成绩、替身断言与本轮新测试分别记录；真实Windows穿透、休眠触发和已安装EXE另验。

## Commands

```powershell
npm run doctor
npm run build
npm run tauri -- dev
npm run tauri -- build --no-bundle
npm run start:release
```

`npm run build` 生成前端。发布 EXE 用 Tauri 构建，把前端页面嵌入程序；单独 Cargo 编译仅适合 Rust 检查。
`start:release` 对缺失或早于源码的发布 EXE 自动重建，`-Rebuild` 可显式重建，`-NoBuild` 保留现有产物。
根目录普通启动器会复用已有产物，其更新行为与这个开发脚本不同。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/start-next.ps1 -Rebuild
```

若仅修改了 `desktop_pet_next/` 前端或原生代码，且目标命名实例的后端已在运行、不想重启后端或改动 NapCat 配置，可在仓库根目录使用热替换脚本（支持 `-DryRun` 只读预检、`-SkipBuild` 复用已编 EXE、`-VerifyWorkbench` 先跑工作台单测与构建）：

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/replace_petdesk_frontend.ps1 -DryRun
pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/replace_petdesk_frontend.ps1
```

源码目录、构建目录和运行目录可能是三处；诊断运行 EXE 与发布产物是否一致后，再确认进程是否重启。
修改插件后在设置中源码安装更新已安装版本。

## 按改动选择验证

| 范围 | 命令 |
|---|---|
| 控制器边界、组合运行时 | `npm run check:pet-runtime`、`npm run smoke:pet-runtime` |
| 主窗口浏览器交互 | `npm run smoke:pet-browser` |
| 桌宠目标只读投影、身份切换与发送/停止 | `node --test scripts/pet-goal-shell.test.mjs`、`npm run smoke:pet-browser`；目标/问题状态属于后端领域，不存本机台账 |
| 拖动/抛掷后的表情、取消与异步收尾 | `npm run test:pet-window`、`npm run smoke:desktop-window-physics`；实际 DOM 与立绘：`node scripts/cecilia-portraits-browser-smoke.mjs` |
| 自动观察调度、忙碌释放与开口/安静状态 | `npm run test:pet-perception`、`npm run smoke:screen-observation`、`npm run smoke:pet-runtime` |
| 六种气泡主题、工坊保存、长文与缩放 | `node scripts/visual-renderer-smoke.mjs`、`node scripts/visual-layout-browser-smoke.mjs`、`node scripts/reply-aside-browser-smoke.mjs`、`npm run smoke:workshop-browser` |
| 五子棋与服务身份绑定 | `npm run test:gomoku` |
| 构建期功能描述、移除装配、接线错配 | `npm run test:desktop-features`、`node scripts/desktop-features-check.mjs` |
| 功能菜单 DOM、重入与原生窗口 | `node scripts/desktop-features-browser-smoke.mjs`；设置 `AKANE_NATIVE_UI_EXE` 后 `node scripts/desktop-features-native-smoke.mjs`，沿用 `AKANE_PLAYWRIGHT_MODULE` / `AKANE_BROWSER_CHANNEL`，使用隔离实例和拒绝连接的后端，finally 关闭自建进程；不连接个人 Chrome 或运行实例 |
| 工作区 | `npm run test:workspace`、`npm run smoke:workspace-modules`、`npm run smoke:workspace-import`、`npm run smoke:workspace-browser` |
| 角色工坊 | `npm run smoke:workshop-modules`、`npm run smoke:workshop-state`、`npm run smoke:workshop-browser`；角色文件行为测试在 `src-tauri/src/character_packs/`，隔离目录不能替代真实包/设备验收 |
| Agent 工作台 | `npm run workbench:check`、`npm run workbench:test`、`npm run smoke:workbench-browser`、`npm run smoke:workbench-live`、`node scripts/workbench-appearance-browser-smoke.mjs`、`node scripts/workbench-v10-reading-browser-smoke.mjs`；共享基座与原生重开见工作台地图 |
| Artifact 图片传输与预览生命周期 | `node --test scripts/artifact-blob.test.mjs`、`node scripts/chat-image-preview-smoke.mjs`、`npm run smoke:desktop-conversation-auth`；工作台 API/取消/迟到结果由 `workbench:test`、真实图片与沙盒由 `smoke:workbench-live` 覆盖 |
| 实时语音 | `npm run test:realtime-voice`、`npm run test:pet-voice` |
| 音乐 | `npm run test:pet-music`、`npm run smoke:pet-music-browser` |
| 设置页面 | `npm run verify:workbench`、`npm run smoke:settings-shell` |
| 工具三档展示、偏好保存与隔离浏览器按钮 | `npx vitest run src/workbench/settings/capabilities.test.ts` |
| 个人 Chrome、电脑操作与任务标签 | `npx vitest run src/workbench/settings/device-control.test.ts`；`cargo test --manifest-path src-tauri/Cargo.toml personal_browser -- --test-threads=1` 覆盖隔离 JSON-RPC 新建/关闭、无权页、key 去重/冲突、超时、观察失败、并发新页/fallback、点击发现与过期/停用，以及物理输入不阻断浏览器但页面变化/明确停止仍拒绝；`cargo test --manifest-path src-tauri/Cargo.toml control_lease -- --test-threads=1` 验证活动策略、跨会话与 PCUse handoff（真实 Chrome 测试保持 ignored） |
| 原生编译 | `npm run tauri -- build --no-bundle` |

Windows 原生退出回归（仓库根目录）：将 `AKANE_NATIVE_UI_EXE` 设为本次
release EXE 的绝对路径后，运行 `python -m unittest tests.test_desktop_webview_recovery`。
测试创建临时实例和独立 WebView 数据目录，实际结束该实例的浏览器/渲染进程，
核对恢复和空窗口消失；不连接正在运行的后端、QQ 或记忆数据。
运行中崩溃的原因保存在实例的 `run/desktop-ui-failure.json`，启动就绪后也保留。

新交互窗口的只读诊断（仓库根目录）：

```powershell
python scripts/check_desktop_feature.py gomoku
python scripts/check_desktop_feature.py gomoku --backend-url http://127.0.0.1:12001 --running
```

多 Bot 追加 `--bot-id`。不指定后端时只检查源码/产物，运行状态显示 SKIP。

## Daily Smoke Test

按本次改动检查实际状态：

- 启动后立绘、菜单、输入和资源正常，连接到预期后端/Bot。
- 发消息后文本、表情与语音沿正常链路到达；工具操作以实际结果为准。
- 窗口能打开、拖动、关闭；重新打开显示当前状态。
- 慢请求、重复点击、失败、切换角色/会话时，旧响应不覆盖新界面。
- 修改原生或嵌入页面后，实际运行 EXE 已更新。

`git diff --check` 与相关检查通过后再交付。全套仓库验证使用 `scripts/verify_akane.ps1`，具体范围遵循当前任务与 AGENTS.md。

桌宠会话恢复与书桌工作台统一走 `/workbench/bootstrap` 和 `/workbench/history?view=conversation`；工作台默认 history 仍只读观察前历史。工作台 `workbench/transport/host.ts` 与桌宠 `platform.js` 共用 `desktop-conversation-transport.js` 的明确路径识别和真实 Bot 短期 token，设置写入仍走管理员桥接。验证：`tests.test_workbench_bootstrap`、`scripts/workbench-bootstrap-transport.test.mjs`、`npm run workbench:test`。
