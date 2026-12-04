# 她的书桌 · Agent 工作台

`workbench.html` → `main.ts` → `App.vue`。这里提供角色聊天、具名工作会话、实际工具轨迹和材料预览，与控制中心、`workspace.html` 手边物品分别维护。正式入口原位升级，不另建新版页面；实施收口见[迁移执行单](../../../docs/plans/her_desk_migration.md)。后端入口见[工作台契约](../../../companion_v01/channels/desktop/workbench/CONTRACT.md)，建设与验收见[执行单](../../../docs/archive/desktop_workbench_202610/desktop_agent_workbench_execution_plan_v1.md)。

## 打开与使用

附件也可拖到工作台窗口上传，输入框支持粘贴截图、剪贴板图片或剪贴板提供的文件；普通文字粘贴照常，混合文字与图片保留文字。原生文件拖放使用 Tauri `onDragDropEvent` → `import_dropped_files`，浏览器拖放/粘贴使用 `FormData` → 原 `/workbench/attachments`，共用既有附件登记与发送 ID。剪贴板只在用户粘贴时读取事件内容，不主动读取系统剪贴板；资源管理器复制文件是否提供 FileList 取决于 WebView/系统，未提供时请拖放或使用加号。上传期间显示状态并暂禁发送，成功后可逐个移除，再填写文字发送，不自动交题。上传结果归属发起时的会话，身份变化后丢弃旧界面结果；部分失败保留已成功附件并提示未导入数量。

- 双击仓库根的 `打开_Akane工作台.bat`，或使用桌宠右键“打开工作台”。重复打开聚焦同一实例的工作台；关闭窗口不停止后端已受理的任务。
- 直接启动允许桌宠隐藏。已有新版客户端时只激活窗口；冷启动复用既有后端启动管理。旧客户端尚无工作台激活事件时会明确提示需要更新，不能为了打开窗口强制重启任务。
- 左侧角色会话使用当前桌面角色；“新建工作会话”填写名称并可选项目，不请求模型。改名保留身份，归档保留历史和任务，从“归档会话”恢复。
- 输入框 `Enter` 发送、`Shift+Enter` 换行，`+` 从本机选择附件。草稿按实例/Bot/桌面身份/角色/Agent 隔离保存到本机，重开窗口继续；同一作用域的在途提交禁重发，切到其他会话可独立发送，切回原会话仍等待原回执，不取消真实请求。发送失败保留草稿并只在原输入区显示错误；响应不确定时相同输入复用请求 ID。成功回执只清除未改动的原文字和已提交附件，期间更改文字或附件后保留下一份草稿。停止按钮作用于原运行。
- 运行中没有文字和附件时右下圆按钮为停止，有文字时为发送插话，旁边仍保留独立停止；发送插话不自动中断运行。当前消息契约要求非空文字，只有附件时主按钮禁用并提示填写消息，不把附件输入误作停止；独立停止仍可用。输入框上方目标只占一行，展开浮层查看完成标准、进度、下一步、阻碍和清单；编辑、暂停/继续、完成和取消通过领域修订 CAS 校验，冲突保留编辑内容，目标状态不冒充执行结果。
- 单选、多选和自由回答以聊天内问题卡显示。问题待答不占用会话，也不意味着授权；提交结果“已记录”不等于模型已消费。相同回答失败重试复用 `answer_id`，切会话/身份废弃迟到读取和交互结果。
- 主动打开“轨迹”后的恢复明细只取 `/state`，随正文滚动，普通对话和输入区不显示此面板：分别显示短重试、等待服务恢复、需要手动处理、恢复中和真实队列阶段，不把冷却原因或预计时间推导成自动恢复。SDK 实际准入次数不是 HTTP 次数。只有快照允许且持有准确运行票据时才能停止/继续原运行；受理回执不代表停止或恢复成功。上下文维护另列状态，原始历史保留与摘要完整提交分别展示，维护成功不冒充本轮模型回复成功。
- 工作台记录的人类输入可“编辑并创建分支”，通过 MemCore 原生 `native_prefix` 继承编辑点前记录到独立存储并进入新工作会话，原路线保留；不是旧文本快照。已持久的同轮追加输入也可定位，不能仅因原回合未闭合就断言不可编辑；缺少可验证持久人类输入时明确拒绝。它不回滚文件、外发消息等现实操作，不复制运行中任务或执行锁。分支与原会话复用左栏选择，不引入第二套会话身份。
- 右上「外观设置」管理浅色/深夜/系统与暖米、鼠尾草、雾蓝、灰玫瑰四套配色。背景共用整窗场景，可选暖咖/中性日夜、纯色和临时本机 PNG/JPEG/WebP（20MiB）；强度、模糊、遮罩即时调整。外观偏好不含身份或图片数据，本机背景不上传、不持久化，关闭窗口释放。主题仍归原 `app/theme.ts` 唯一 key。
- “对话 / 轨迹”均保留真实 final 正文。事件只预置正文开头，渲染时自动续读到全文，读者不需要再点一次；同一运行的相邻助手步骤共用过程标题，不跨人类插话、事件或 final 合并；思考、工具和逐次编辑不重复署名。`run-disclosure.ts` 按精确当前运行的 `/state`、已观察 `run_end`（或明确带终态的最终交付）判定结束，final 仍在外；缺状态的 final 和 model_end 不推断运行成功。未手动干预的已结束过程默认收起，保留整轮失败/停止状态，已结束过程不再重复标注历史工具异常，具体调用可在展开后查看；任何时刻显式过程开关优先，状态更新不能强制展开。已手动展开的思考/请求/编辑/工具保留阅读偏好，轨迹模式默认保留过程。旧工具运行中快照不推翻已结束的本轮状态，也不把真实后台进程改成成功。所有工具（包括运行中的长命令）默认折叠，仅手动打开才读取参数/输出；已打开且有真实运行中进程回执时约 400ms 续读，折叠、隐藏、切换会话、失败或终态停止轮询。进程快照不改写原工具结果。调用异常按结构化回执判断，不扫描输出正文；已知编辑前置条件不满足显示「文件未修改」，进程退出码单独呈现，诊断细节可展开原始回执查看。
- 等待、思考和输出状态取自真实模型调用；只有供应商返回的思考文本/摘要才可展开，不展示私有签名。活跃时约 160ms 获取事件，空闲时约 1.2s；状态/用量约 800ms 更新且不阻塞事件。没有新事件时不重新投影全部历史；消息使用稳定对象。到达的增量按帧展开，Markdown 约 25fps 重排，思考和命令输出贴底跟随，往上读时保留位置；减少动效时直接显示全文。首帧不闪出全文再回退，切会话会废弃旧动画帧。实际网络和提供商批量返回仍可能造成空档。输出间歇不单独提示，也不把静默判为失败。请求结束后以 `model_end` 为准，可选 `failure_kind` 区分读取超时与响应流中断，旧记录不猜原因。失败请求的已收片段与本轮最终交付分开保留。验证：`app/projection.test.ts`、`node scripts/workbench-disclosure-browser-smoke.mjs`。
- 工具行右侧显示工具总耗时，包含准入、等待、执行与结果处理；上方秒数属于模型请求。新记录详情可查看已有 admission/business_execution/foreground_wait 计时，等待包含业务执行，不能把三项相加，也不能把业务执行当纯磁盘读取。旧记录缺少阶段值时只显示总计。
- 每条工具（含并发）使用状态、固定中文类别、摘要、耗时四列；通用工具类别为“调用”，名称在摘要里。不显示尾部ⓘ或箭头，点击摘要行或聚焦后按Enter仍独立展开/收起详情；失败不在末尾重复文字，状态图标与展开原因保留。参数尚未读取时显示加载态，不用初始化 `{}` 冒充参数；已读取的空文本与真实空对象均可缓存。模型请求仍保留ⓘ及自己的布局行，不用零高度绝对定位覆盖下一条工具。
- 工具尚未返回时显示等待状态和本次调用的实际经过时间；回执加载中、成功空页和读取失败分别展示，不渲染空白输出框或空复制按钮。真实进程快照提供已运行时间、捕获字节数和无新增输出时长，未知值不补零。工具正文错误和进程查询错误分别保留，成功读取正文不清除进程错误；重复刷新共用在途请求，切会话废弃迟到结果。交互验收：`node scripts/workbench-process-browser-smoke.mjs`（可通过 `AKANE_PLAYWRIGHT_MODULE` 指向已安装的 Playwright）。
- 每次模型请求可展开首响应/正文开始耗时和用量；输入底栏为本会话 token 摘要及模型信息，存在已上报输入/输出时汇总展示已上报合计（按 `k/M/B` 缩写）与缓存命中百分比（仅以有报告缓存的输入作分母），存在未上报请求时在弹窗底部以简短脚注注明缺报次数或覆盖数，不制造未报告字段，也不展示无意义的占位行。它不是当前上下文长度，也不包含独立 MemCore fork；旧请求没有记录的数据不补猜。
- 点击文本文件打开右栏；图片使用整窗原生模态，底层会话模糊但不挤压布局，支持fit/原尺寸/滚轮缩放/拖动与Esc/空白关闭，返回原焦点。图片仍只消费完整性验收后的URL；Markdown 支持阅读/源码；代码块和源码有语法高亮、行号，复制保留原文。高亮只使用明确语言或文件后缀，未知语言为纯文本；大正文仅对前 32K 字符内的完整行高亮，剩余原文仍完整显示。右上「会话文件」与左栏入口直接打开本会话文件列表，不重放上次预览。从列表打开再关闭会还原滚动与焦点；从聊天打开则返回聊天。原文件操作通过宿主材料桥接：「另存为…」自选文件夹和名称；取消不报错，仅保存成功后显示「打开所在位置」；「保存到桌面」保留为快捷操作。导航回归：`node scripts/workbench-files-navigation-smoke.mjs`。“改动”按未暂存/已暂存、文件分组折叠，支持展开/折叠全部，显示增删数和新旧行号，范围仍是整个所选 Git 工作区。未跟踪文件只显示状态。
- `workspace_write/workspace_patch` 成功后记录已有前后字节的当次差异，会话里默认折叠，点击文件名展开；轮询不重置手动折叠选择。失败/回滚不记为成功，差异不回传给模型。Shell 写文件的逐次差异不自动捕获；可从工作区查看。新旧行号来自真实统一差异，过大/敏感配置/非 UTF-8 明确省略或截取。
- 当次编辑摘要与工具类别/内容列对齐；折叠时不读取差异正文。展开后按真实剩余长度自动续读到底（逐页、禁重复触发），读者只需滚动；失败保留原预览、错误与显式重试，不静默截断。切会话后的迟到正文不覆盖当前选择。
- HTML 作品默认只展示源码，点击后在独立沙盒运行；关闭面板、切换资源标签或会话会卸载预览。它不是带宿主权限的 AI 浏览器。
- 左下角齿轮在书桌内原地切入设置视图：左侧会话列换成设置二级导航，中右显示该页内容，沿用同一 `.workbench` 背景、遮罩与配色令牌，不新开 Tauri 窗口、不跳控制中心；设置打开时「手边」禁用，再点齿轮回到对话。连接的实例、Bot 和角色来自受信桌面状态；断连显示真实错误，可重新连接，不通过 URL 自报身份接管 QQ 会话。

项目路径显示在会话标题下，点击可选择已登记项目或输入本机绝对路径；空建会话也可选择。运行中切换只改变下一次运行，弹窗同时显示当前目录，标题标记“下次生效”。新派 Agent 继承发起轮的实际目录，已有 Agent 继续使用自己的默认。项目选择不改变权限。工作 Agent 的根 AGENTS.md 在运行开始读取并固定，子目录规则按需读；主角色不常驻注入开发规则正文。

这里的“下次生效”指工作台对忙碌会话的默认项目改绑，不将提示坐标快照变成整轮不可变的工具目录。模型工具显式 select/close 后的新命令、源码与登记按当前选择和显式执行绑定解析，显式 cwd 覆盖当次操作；已受理 Job 与活动进程保留原目录。跨模块契约见[项目交接](../../../companion_v01/channels/desktop/workbench/CONTRACT.md)。

聚焦窗口静默校验身份；只有身份实际变化才清空旧视图。后台会话状态约 2.5 秒刷新，不读取其完整历史。正文与工具输出支持复制；代码块有单独复制按钮，截断内容的按钮明确标为“已加载”。用户输入保留原文。贴底时逐帧跟随底边，向上阅读时保留滚动位置，底部按钮提示新内容并可回到底部。

会话管理写入也保留发起意图：`App.openDialog('create')` → `live-state.beginCreate/create`，同一表单、名称和项目的失败重试复用创建 key；成功、改输入、重新打开表单或切身份开始新意图，不按同名永久去重。归档/恢复刷新侧栏后，只在原连接与原选择代次仍有效时导航；`archive` 返回值同时约束 `App` 关闭资源面板，不影响期间新选的会话。`GoalBar` 新建仅采集领域 create 支持的目标、完成标准、进度、下一步和清单，阻碍在已有目标编辑中提交；不以增加后端兼容字段掩盖表单错配。验证：`app/live-state.test.ts`、`conversation/GoalBar.test.ts`，真实 App/SFC/HTTP fixture 交互用 `node scripts/workbench-session-intents-browser-smoke.mjs`（`AKANE_PLAYWRIGHT_MODULE` 可指定已有 Playwright）。浏览器 fixture 不触及真实会话或任务。

往上接近顶部自动读取更早事件，接完再读工作台启用前的聊天；显示加载状态，失败时提供重试。补入时按真实可见消息定位，保持阅读锚点；期间到达的新事件合并保留，切会话后的旧请求不覆盖当前界面。

- 左栏以真实项目摘要分组，ID优先、目录后备；摘要缺失显示「项目待确认」，不猜未绑定。每次轻量列表批量读取绑定与catalog元数据，不展开完整Agent历史或逐目录探测；摘要不覆盖选中会话的完整项目状态。角色聊天置顶，左下身份取真实角色名。头像经已连接 HostState 的 characterPackId → 原生 list_pack_assets/convertFileSrc 读取当前包首个合规栅格图，仅表示角色包、不冒充当前表情；Rust 校验路径及角色目录 assetProtocol 范围。断连、无图或失败回退名字首字，迟到结果不跨包覆盖。正文与角色侧栏共用 SessionAvatar；工作会话侧栏仅显示真实名称与状态，不再显示首字头像，不用原型人物代替真实角色。
- 角色背景立绘独立使用 `useCharacterPortrait`：受信 characterPackId → `list_character_packs` manifest 的 `appearance.default_outfit/default_emotion` → `list_pack_assets` 双 ID 精确匹配 → `convertFileSrc` 与图片解码。只接受非空且不超过24MiB的PNG/JPEG/WebP；不取首图、不拼路径、不借原型立绘，也不冒充桌宠实时表情。缺配置、断连或读取/解码失败保留纯渐变和安全错误提示。换包同步清旧URL并取消解码，包ID与递增代次共同拒绝迟到结果（含A→B→A）；URL只在会话内传给 appearance，不持久化。
- 放大镜或Ctrl+K打开搜索浮层，仅搜索已加载的会话名称与当前会话文件，不声称全历史全文搜索。归档结果仍使用原会话身份；切身份关闭旧搜索。
- 正文15px、供应商思考13px中性纯文本；工具详情最高220px局部滚动，实时进程块另保留原贴底/暂停跟随。底栏 ModelSelector 打开自动读取快照与当前有效供应商候选，提供可搜索列表和“跟随默认”；点击选项立即 CAS 保存，明确成功后打勾并关闭，不另设保存表单。保存中禁重复选择，失败/结果未知留菜单，未知只复读核对不盲重发。最近实际模型不冒充新运行偏好。角色仍走原 Bot 共享设置入口，demo不读写。新选择不更换在途模型，忙时插话仍沿原运行；人工继续的显式确认遵循原恢复协议。
- 左侧窄功能栏四个入口复用真实对话/资源/外观/设置动作，不保留点不开的占位按钮；设置九页均已接真实数据，没有“尚未接通”页。背景使用整窗连续遮罩，侧栏及顶栏不另叠厚底；新默认强度80%、模糊1px、遮罩78%，不覆盖已有显式偏好，可点“恢复 V10 背景层次”。窄屏覆盖面板保留不透明阅读底色。
- 左侧窄功能栏四个入口复用真实对话/资源/外观/设置动作，不保留点不开的占位按钮；设置十页均已接真实数据，没有“尚未接通”页。背景使用整窗连续遮罩，侧栏及顶栏不另叠厚底；新默认强度80%、模糊1px、遮罩78%，不覆盖已有显式偏好，可点“恢复 V10 背景层次”。窄屏覆盖面板保留不透明阅读底色。

- 左栏书签打开「她的记忆」窗边手账，沿用整窗壁纸和配色；窄屏在目录与阅读页之间切换。`memory/HerMemoryView.vue` 只读复用工作台短期鉴权下的 `/workbench/memory/{conversations,cards,card,sources}`，进入时并行拉取来源与默认卡片、消费后端预带的首卡与长期印象详情，并用 `memory/memory-cache.ts` 按作用域/来源/页签缓存最近快照实现切页瞬显与后台静默刷新。角色可切换已授权记忆来源，所选工作会话单独浏览当前域；切换来源立即清空旧数据并丢弃迟到响应。无关键词浏览按全局时间倒序分页并默认展示全部近况，也可按月筛选、按真实记忆情绪胶囊筛选或关键词检索；点「聊起这段」通过 `memory/composer-memories.ts` 在输入框挂载可移除的回忆书签胶囊（上限 2 项、按会话隔离，不强塞固定话术），发送时只透传 `{ memory_id, conversation }` 由后端校验权限后做同代际尾部注入，并在 `UserMessage.vue` 展示轻书签徽章。「一直记得」可追溯关联手账；对话原话按需读取，不展示工具轨迹。隔离 `demo=1&memory=1` 只展示有标记的示例。验证：`scripts/workbench-memory-browser-smoke.mjs`、`memory/HerMemoryView.test.ts`、`memory/memory-cache.test.ts`、`memory/composer-memories.test.ts` 与桌面鉴权烟测。
- 左栏「协作」书签懒加载 `rooms/AgentRoomsView.vue`（含 `CreateRoomDialog.vue`、`RoomMembersDrawer.vue`、`P2pOverviewPane.vue` 与 `rooms/types.ts`），复用桌面短期鉴权白名单下的 `/workbench/collaboration/...` 接口：支持建群、拉人/移出（行内二次确认）、编辑群公告、归档/解散（二次确认）、`@` 成员自动补全与快捷点名、按顺序轮流/并发唤醒浮层、活跃唤醒状态条，以及只读 P2P `agent_message` 往来总览（列表零 `host_jobs` 索引快照 + 点击详情实时核对）与一键跳转原会话；兼容旧后端 404/405 优雅降级。验证：`rooms/rooms.test.ts`、`scripts/workbench-collaboration-browser-smoke.mjs` 与 `scripts/workbench-navigation-browser-smoke.mjs`。
  - 群消息「发送」旁的按钮仅管本条：主人默认「唤醒全员」，可切「只同步」。选中 `@` 成员后只点名这些人；取消点名恢复草稿原选择。群列表切换保留各自草稿，切身份或关闭面板不持久化。`rooms/message-draft.ts` 生成 `RoomPostBody`，`app/live-state.ts` → `transport/api.ts` 原样传递 `wake_policy` 或点名 membership ID，不据前端成员列表模拟全员。确认提交后仅复位原群草稿；发送未确认时，同一意图重试复用 `request_id`。提交不代表成员已回复，也不额外调用轮流发言接口。
- 同一会话再次打开 `/` 技能选择器时保留已有列表并后台刷新；刷新失败不清空既有列表，首次读取失败仍显示重试入口。输入 `@`（行首或空白后，忽略邮箱）或点击工具栏书签按钮可呼出清透回忆书签浮层（`conversation/composer-memories-trigger.ts` + `ComposerView.vue`），调用 `GET /workbench/memory/cards?match_scope=summary` 毫秒级倒序快筛「时光 / 一直记得」并挂载至多 2 枚回忆书签胶囊（与 `/` 技能互不干扰）。验证：`conversation/composer-memories-trigger.test.ts`、`scripts/workbench-slash-skills-browser-smoke.mjs` 与后端 `tests.test_workbench_memory_journal`。
- 角色会话（`agent_id=""`）发送 `/workbench/messages` 时经 `app/role-turn-context.ts` 校验身份并透传桌宠实时快照中的 `voice_output_enabled`、`current_visual` 与 `desktop_activity`（工作助手会话保持隔离），使书桌与桌宠共用同一提示词/语音协议并双向同步表情、气泡与对话流。验证：`app/role-turn-context.test.ts` 与后端 `tests.test_desktop_role_workbench_sync`。

## 按职责定位

| 位置 | 职责与交接 |
| --- | --- |
| `App.vue` | 页面装配、选中会话、面板开关/宽度、窗口聚焦静默校验连接，原视图保持显示。 |
模型页用最小请求体套用预设或改主模型，新建与编辑预设共用同一张 `pages/PresetEditor.vue` 竖版卡片（原生 `<dialog>` + `::backdrop` 模糊，照 `ui/AppearancePanel.vue` 的写法与焦点管理）：新建必须发 `presetSource: "new"`，否则 `prepare_preset_edit` 会退回「当前生效配置」、只换个名字就存下来；编辑改发 `presetId`，只覆盖卡片里提交的字段，视觉沿用该预设原值，密钥留空时仅当地址未变才沿用已存的那把。卡片里还有子代理区（`blankSubagentDraft`/`subagentBody`）：`inherit` 只发 `{mode}` 以便覆盖掉旧的独立连接，`shared_service` 只发子模型与思考预算（连接、密钥仍取主模型），`independent` 才发自己的 `providerId`/`protocol`/`baseUrl`/`apiKey`；子代理密钥同样只在连接未变时沿用，`clearApiKey` 是有意的清除；预设改名的入口就是这张卡片的名字字段，没有单独的改名请求；
| `transport/host.ts` | 原生启动绑定与后端实例验证；复用桌面短期鉴权传输、设置和文件桥接；原生拖放事件订阅、释放与所选路径共用导入。 |
| `App.vue`、`settings/pages.ts`、`transport/host.ts` | 支持 `?settings=1&settingsPage=<id>` 深链和 `akane-workbench-open-settings` 事件直达设置页；侧栏「设置」入口与窄栏齿轮统一打开内置设置；提示文案不再指向控制中心。 |
| `settings/memory.ts`、`settings/pages/MemoryPage.vue`、`settings/pages/MemoryContextProfilesSection.vue`、`settings/pages/CharacterPage.vue` | 记忆页支持角色会话（桌宠、书桌对话、私聊、QQ 群聊）与工作会话独立配置 MemCore 压缩触发线与记忆窗口，并在开关或上下文配置存在 `pendingRestart` 时通过 `memory_backend_restart` 检测并执行受控一键重启；角色页提供 `open_workshop_window` 直达角色工坊按钮。 |
| `settings/messages.ts`、`settings/qq-groups.ts`、`settings/pages/MessagesPage.vue`、`settings/pages/QqGroupsSection.vue` | 消息页接入 `GET/POST /control-center/qq-groups`（主人鉴权、`no-store`），支持在线热切全局默认主动搭话模式与逐群调节主动搭话/识图/表情/本群角色/恢复默认及按群号添加，并兼容旧后端 404 降级提示；验证：`settings/qq-groups.test.ts`、`scripts/workbench-qq-groups-browser-smoke.mjs` 与后端 `tests.test_qq_group_settings`。 |
| `settings/qq.ts`、`settings/qq-profile.ts`、`settings/pages/QqProfileForm.vue` | 消息页通过受绑定的 `local_qq_setup` 原生命令读取/保存/关闭便携实例的 QQ 配置（不传密钥）；非便携实例保留原 NapCat 检测和扫码路径。保存后按回执提示整实例重启；OneBot 自检不发送消息。见[本机接入](../../../docs/local_qq_setup_v1.md)；验证：`settings/qq-profile.test.ts`、`scripts/workbench-qq-onboarding-smoke.mjs`（隔离浏览器与模拟命令）。 |
| `settings/rhythm.ts`、`settings/pages/ExecutionRhythmPage.vue` | 执行节律页读写 `GET/POST /control-center/execution-rhythm`（CAS revision 校验），配置总开关、四条触发规则（阈值/冷却/上限/适用场景/状态抑制/注入方式/提示词模板）与最近命中/抑制日志。 |
| `settings/model.ts`、`settings/pages/ModelPage.vue`、`settings/pages/PresetEditor.vue` | 模型候选按主/视觉当前生效服务读取，点击后立即保存该模型名；失败保留选择可重试。快捷/展开编辑共用同一模型名草稿，保存一块只重置已提交字段，连接草稿收起后仍保留；全部保存将含连接表单的未保存字段一次提交、先校验再写。切服务商不清空已有 URL、不强改手动协议；密钥保留判定与后端 `same_credential_endpoint` 一致。连接/销毁代次隔离迟到读写，读取失败保留已有草稿；手动重新读取/套用预设明确回填整页，重新进入页面仍读后端真值。 |
| `settings/voice.ts`、`settings/pages/VoicePage.vue` | 声音页除实时开关外，接入 `POST /capabilities/providers/{id}/tts-test` 合成试听（带 epoch 与 Blob URL 清理）及 `VoiceBindingPort`（`set_character_voice_profile` / `clear_character_voice_profile` + `refreshCharacterPacks`）绑定/清除当前角色声线。 |
| `settings/capabilities.ts`、`settings/pages/CapabilitiesPage.vue`、`settings/data.ts` | 能力页接入折叠式高级配置：插件连接配置（PUT）/回滚/卸载（DELETE）/市场与本地源码或 wheel 安装（`pick_local_plugin_path`）、Skills 目录（`GET /capabilities/skills` + `open_managed_skills_folder`）、MCP 新增/编辑/发现/移除，以及本地服务与 ComfyUI 工作流绑定/校验；主页面保持简洁，高级表单默认折叠按需加载。 |
| `settings/device-control.ts`、`settings/pages/SystemPage.vue` | 本机「电脑操作」与「个人 Chrome」通过 `DeviceControlPort` 直连 Tauri 原生命令，不依赖后端实例或模型队列；对错误码白名单投影并隔离标签标题/URL 与迟到轮询。 |
| `transport/api.ts` | Bot scoped HTTP、身份、事件/正文分页、剪贴板/浏览器文件 multipart 上传和材料内容请求；上传沿原 24 文件/单文件 300 MiB/总计 600 MiB 边界。图片调用共享 `../../artifact-blob.js` 验收后才创建 blob URL，保留 24 MiB 与原 image MIME 策略。无执行队列。 |
| `app/live-state.ts` | 真实会话/输入、轮询与恢复、附件作用域、分页窗口、迟到请求防覆盖、资源释放。`send` 成功返回是否可清除原文字草稿（附件快照未变且原连接仍有效），失败抛出；boolean 不表示请求未受理。 |
| `app/recovery.ts`、`conversation/RecoveryBar.vue` | `/state` 的运行/恢复/维护只读投影、准确 CAS 票据与稳定继续意图 key；轨迹滚动区按需投影阶段、失败安全 DTO、SDK 准入次数与服务端时间，不创建本地恢复队列。 |
| `app/collaboration-state.ts` | 独立非阻塞读取领域目标/执行状态与问题；原 `transport/api.ts` 的 Bot/桌面鉴权请求 → `/goal`、`/questions`、`/questions/answer`，CAS、同意图回答 key 与切对象防覆盖；不本地持久化领域状态。 |
| `app/projection.ts` | 将有序展示事件投影为正文、工具和资源；仅后端核实的 `initial_input` 可移到同运行输出前，后续输入按到达顺序显示；终局替换同段增量，不重复最终正文。 |
| `app/typing.ts` | 把轮询批到达的正文/思考按帧展开成打字机节奏；只改显示，不缩短原正文，减少动效时退化为直接显示。 |
| `app/theme.ts`、`app/appearance.ts`、`app/wallpaper-store.ts`、`ui/AppearancePanel.vue`、`ui/appearance.css` | 唯一主题状态、四配色与整窗背景；偏好白名单仅存标量到 localStorage，本机壁纸经类型/魔数/解码校验后存于本机 IndexedDB（上限 6 张，支持浅色/深夜双槽位自动切换、重启恢复与缩略图实时构图焦点预览）、候选代次取消与 blob 精确撤销；不上传、不向偏好或日志写入本机图路径/内容。 |
| `settings/settings-surface.css` | 全部 10 个内置设置页的同源磨砂卡片、衬线页头、控件焦点反馈与深夜微光表面，保持 `.settings-main` 透明背景与 `SettingsView` 非缓存挂载契约。 |
| `app/drafts.ts` | 本机草稿的精确作用域键与存取失败说明，不保存附件路径或连接凭据。 |
| `conversation/CustomPromptPanel.vue`、`app/custom-prompts.ts` | 输入栏「提示」按需读取当前会话启用项与常用模板；模板选用仅填草稿，应用、修改、结束才改当前会话。`live-state.promptApi` 通过绑定身份的 workbench transport 读写 `/custom-prompts`；两张列表分别校验 revision，写后重读，不重放未知结果。独立编辑器不写消息草稿、不触发模型，切会话清空并隔离迟到回执。验证：`app/custom-prompts.test.ts`、`scripts/workbench-custom-prompts-smoke.mjs`。 |
| `corner/` | 「她的角落」（`HerCornerView.vue`、`MiniPlayerPill.vue`、`co-listen-chat.ts`、`her-corner.css`、`music-state.ts`、`corner-prefs.ts`、`companion-portrait.ts`、`demo-corner.ts`）：消费主宠跨窗推送的 `SETTINGS_SNAPSHOT_EVENT` / `SETTINGS_MUSIC_PROGRESS_EVENT` 与 Rust `get_pet_dock_state`/`set_pet_docked`/`akane-pet-dock-changed`，渲染《櫻ノ詩》风格纯净音乐画卷（高清壁纸 + 单侧暗角 + 衬线排版 + 1px 光点进度细线 + 可选悬浮黑胶 + 电影字幕/景深歌词卷双模与纯手工滚动 3.5s 恢复跟滚 + 右下角可折叠磨砂陪伴低语小胶囊，支持原地共听轻聊气泡流与可选附带当前曲目/正在唱歌词语境 + 静止自动 PV 态 + 歌单/词源与独立音量抽屉 + 非输入态 `Space`/`ArrowLeft`/`ArrowRight` 播放快捷键），并在非角落页的顶栏提供跨页迷你唱机胶囊 `MiniPlayerPill` 一键跳回角落与播停/切歌；`corner-prefs.ts` 仅在 localStorage 存标量视图偏好。 |
| `app/models.ts` | 页面 DTO 与状态标签；原 Jobs paused 显示“已暂停”，不猜成未知，不创建第二套 Agent 身份或任务台账。 |
| `sessions/` | `grouping.ts`按稳定项目身份分组；Sidebar的`scopeKey`变化清折叠，`openSearch`打开SearchDialog。搜索仅加载范围内名称/文件；创建、项目切换、改名与归档/恢复仍走真实服务。 |
| `conversation/` | 作者、时间、Markdown 正文、按作用域持久草稿、自动增高、逐附件移除和输入受理回执；`ComposerView` 按草稿 key 保存窗口内在途锁/发送错误，App 将发送结果回传原回调，不写跨会话 notice；不套 QQ 文字清理。 |
| `conversation/run-disclosure.ts`、`ConversationView.vue` | 基于 projection 的真实 `isFinal/turnStatus` 分离过程与最终正文；真实终态默认收起、异常摘要可发现、手动选择最高优先，不用“最后一条消息”猜 final。精确当前run的非idle `/state` 优先于历史 `run_end`，后者优先于明确terminal `final.status`；`model_end`仅结束单次请求。 |
| `conversation/ModelSelector.vue`、`app/model-selection.ts`、`trace/UsageSummary.vue` | 输入底栏的模型偏好/最近实际模型与 token 摘要。live-state注入稳定的scope API，模型浮层按需读取snapshot/options/CAS，epoch隔离迟到响应；失败清旧候选但保留选择，未知保存先GET核对不重发。角色共享设置交回App的Host桥接；部分缺报时展示已上报合计、缓存命中率与缺报脚注，不制造未报告字段。 |
| `ui/NavigationRail.vue`、`sessions/SessionAvatar.vue`、`sessions/character-avatar.ts` | 窄功能栏与安全角色包图源，包/连接代次拒绝迟到资源；头像组件只消费可信图源，加载失败首字回退。 |
| `conversation/GoalBar.vue`、`QuestionCard.vue` | 单行目标与按需编辑浮层、聊天问题表单；仅采集显式用户动作，状态/权限与最终校验属于后端领域。 |
| `trace/ToolActivity.vue` | 紧凑工具行、按需展开和分页读取；多行命令目标跳过常见样板行以生成展示摘要，原始目标保留在悬停标题与原参数详情；进程最新状态独立于原工具结果。 |
| `trace/ModelFeedback.vue`、`UsageSummary.vue` | 真实调用阶段、可折叠供应商思考、请求耗时及本会话累计用量；不推测未报告字段。 |
| `app/artifact-preview-cache.ts`、`resources/Thumbnail.vue` | 所有可见/近视口附件（含未知类型句柄）先取元数据并自动显示真实名称；仅服务端image MIME进入验收图片路径，非图片为metadata-ready且不取图片字节。加载态不显示内部句柄作标题，慢/失败图片仍保留已取得名称。与全窗预览共用租约、在途去重与URL owner。2并发/32项/64MiB含预留，单图24MiB；满额明确错误、显式重试，切会话/身份/销毁清空。候选MIME/扩展名不代替内容校验。 |
| `resources/ResourcePanel.vue`、`ImageViewer.vue` | 按来源在文件列表与预览之间导航；文本/Markdown/代码、工作区 diff、手动 HTML 沙盒维持原行为。`AttachmentPreview.vue` 展示可播放媒体、PDF、限量 CSV/TSV 表格与未知格式提示；`preview-policy.ts` 集中格式判定与内嵌大小限制。ImageViewer 只呈现已验证 URL，不 fetch 或拥有 URL。App管理原文件导出busy/error及发起作用域，关闭/换对象不能把迟到错误写到新预览。 |
| `resources/AttachmentPreview.vue`、`preview-policy.ts` | 仅打开预览时取媒体/PDF 内容；共享完整性 reader，单文件预算音频 32 MiB、视频 64 MiB、PDF 16 MiB。PDF 校验文件头后只向懒加载的本地 PDF.js worker 提供字节，逐页绘制有界画布（最多 500 页），不创建文件浏览上下文、表单或链接。切换/关闭停止播放、释放解码器和独占 blob URL。CSV/TSV 展示后端有界表格，不执行单元格；无阅读器、不支持的编码和未知文件均可用系统应用打开。 |
| `resources/diff.ts`、`DiffView.vue` | 解析统一差异，按文件折叠、增删统计与双行号；会话当次编辑和工作区共用展示。书桌外观的「差异配色」沿用外观偏好键保存 `diffPalette`，旧值缺失或无效时跟随主题。`ui/diff-palettes.css` 统一预览、差异行和摘要计数，不改变工具成功/失败颜色；四套书桌配色及日夜组合在 `scripts/workbench-appearance-browser-smoke.mjs` 验证。 |
| `ui/markdown.ts`、`ui/RichText.vue`、`ui/rich-text.css`、`ui/CopyButton.vue` | 安全Markdown/本地公式/明确高亮与显式角色旁白；RichText保留40ms流式节流和原文复制，解析不执行HTML或自动外链图。代码高亮/行号继续复用highlight。 |
| `ui/highlight.ts`、`ui/CodeBlock.vue`、`ui/code-reading.css` | 本地 Highlight.js 明确语法、转义、渲染预算与独立行号栏；完整原文仍用于复制。code-reading.css归属共享代码阅读样式，经CodeBlock与rich-text引入；DiffView自身维护差异行局部样式，全局布局CSS不重复覆盖阅读规则。 |
| `ui/FollowOutput.vue` | 思考/命令文本块贴底跟随；用户往上滚时停止跟随，组件退出释放观察。 |
| `ui/workbench.css` | 页面布局、响应式覆盖面板、焦点与可读宽度；html/body/#app和工作台根容器禁止根页面溢出与滚动链，正文/代码/工具各自在局部容器滚动。 |
| `app/demo-fixture.ts`、`demo-state.ts` | 仅开发环境显式 `?demo=1` 的隔离布局fixture；发布环境禁用，断连页不提供第二入口。 |

对话区与轨迹视觉精修：`ConversationView.vue` 的 `.run-work-timeline` 只负责展开过程的轻引导线与内部间距，不改终态/折叠判定；历史异常提示不等于最终运行失败，原始失败工具仍可展开。`ComposerView.vue` 从单行自动增高，附件填写提示在工具栏内，文件类型图标仅依据名称用于装饰，不作为 MIME 校验；回底按钮在视口右下侧停靠。`rich-text.css` 只柔化行内代码，不增加正文底色或覆盖 V10 块级阅读规则。验收入口：`ToolActivity.test.ts`、`workbench-disclosure-browser-smoke.mjs`、`workbench-composer-browser-smoke.mjs`、`workbench-composer-toolbar-browser-smoke.mjs` 与 `workbench-v10-reading-browser-smoke.mjs`；主题与验证记录见[本轮精修](../../../docs/plans/conversation_trace_polish_20261122.md)。

任务过程的显示节奏：`projection.ts` 将观察到的 `run_start/run_end` 投影为运行时间边界，同一 run 恢复时保留首次起点（墙钟用时，含等待）；只为 `/state` 确认的当前活动运行走表，终态冻结，缺起点/终点不猜。`ModelFeedback.vue` 在日常对话隐藏已结束逐轮请求明细，`detailed` 轨迹视图保留；思考折叠行展示首句预览。`run-edits.ts` 从当前相邻运行分组内的真实 `file_change` 汇总文件，重复编辑累计增删而非工作区净差异；优先使用提交时记录的增删行数，独立于 diff 分页；历史记录缺统计时只用完整差异，部分已知的累计值注明「已统计」。`RunEditsSummary.vue` 在结束回复下方显示轻便签，打开文件后复用分页规则续读，失败显式重试，不重复请求未增长页面；展开仅展示该文件最近一次变更。验证入口：`projection.test.ts`、`run-edits.test.ts`、`workbench-run-summary-browser-smoke.mjs`（真实组件、计时启停、对话/轨迹切换、diff分页重试、八种明暗配色与窄窗口），以及原有 disclosure/inline-detail/V10 烟测。

`/` 轻量技能唤起与预载标记：`composer-skills.ts` 仅在行首或空白后识别不含二次斜杠的 `/query`（避免误伤 URL 与路径），支持最多 3 个技能的规范化去重。仅对当前目录已有的 `subagent-delegation` / `agent-room` 提供「子代理」/「协作群」中文搜索与展示；可独立或组合选择，胶囊与历史徽章显示中文，`requested_skills` 仍传原始技能名，不改正文。`ComposerView.vue` 提供清透磨砂 `/` 浮层、工具栏 `✦` 开关、行首轻主题色技能标记与光标空首 `Backspace` 秒删；`live-state.ts` 按会话懒加载 `GET /workbench/skills`（需同时登记在后端 `channels/desktop/auth.py` 与前端 `src/desktop-conversation-transport.js` 精确路由白名单；失败仅限浮层提示，不污染全局错误），并在 `POST /workbench/messages` 仅于非空时附带 `requested_skills` 且保持发送中新增技能不被误清。`projection.ts`、`live-state.ts`（`/history`）与 `UserMessage.vue` 将已选技能以轻量徽章还原在用户消息顶部，不污染复制正文或编辑重发。验证入口：`composer-skills.test.ts`、`projection.test.ts`、`live-state.test.ts`、`smoke:desktop-conversation-auth` 与 `workbench-slash-skills-browser-smoke.mjs`。

原生窗口在 `src-tauri/src/pet_windows/secondary.rs`；冷启动/已有实例激活在 `runtime/launch.rs`；右键入口在 `src/pet/ui.js`、`window.js`。根启动器 `-OpenWorkbench` 优先激活已运行客户端，普通启动的显式重启语义不变。

正式正文支持 `$...$`、`\(...\)`、单行或独立多行 `$$` 公式与 `==高亮==`。KaTeX 0.19.1（MIT）和字体随前端离线打包，`trust:false/strict:error/maxExpand:200/maxSize:10`，金额/未闭合片段及错误公式保留原文，不伪造正确结果。`SessionView.kind → ConversationView → MessageStep → RichText` 明确传递旁白资格：仅角色会话的assistant普通文本括号紫灰，工作会话/代码/链接/公式/思考不套色；不是动作语义识别。正文、代码和块LaTeX各自复制原文并显示真实失败。

V10阅读规则区分会话正文15px/1.85与独立Markdown文档14px/1.85，不能用文档样例覆盖会话字号。`ImageViewer` 的非Ctrl横向主导滚轮用于平移；普通纵向滚轮与触控板Ctrl+wheel捏合按指针锚点缩放，不每次回中。dialog拦截滚轮默认行为与传播（包括工具栏、加载态），stage局部裁剪并限制平移边界；拖动/关闭释放捕获、切图重置，配合根页面overflow保护防止背景跟随滚动。不将Ctrl+wheel支持描述为原生双指触屏手势实现。

## 数据流与边界

人类输入在原位置编辑重发，支持同轮追加、回答及旧聊天。后端使用 MemCore 0.1.16 原生继承点前上下文；展示沿同一排他边界保留前文，隐藏旧后文，嵌套编辑仍能读取继承的正文。新路线继承名字和项目，旧工作路线归档，头部提供“编辑前的对话”入口。真实副作用不回滚。没有历史目标 checkpoint 时不复制当前目标；已复制的非终态目标暂停，终态不复活。

独立的「从这里分支」由 `conversation/ForkAfterButton.vue` 接 `app/live-state.ts`：仅当 input/final 的 `data.fork_after_available === true` 或历史人类/助手行提供相同能力位，才呈现入口。合并展示的回复用实际 final 的 sequence，不用气泡起点。纯分支请求 `POST /branches` 携带 `mode:fork_after`、节点及请求 ID，不传 `text`；无锚点不回退为重发。编辑和纯分支都会立即显示等待状态，会话内不并发写；未知写结果用原请求 ID 重试，已获回执但列表读取失败只重读；后台轮询复用确认中的同一份列表读取。仅在分支明示 `prefix_history_available` 时，首屏并行读取本分支 `/events?view=local` 与 `/history?view=fork_prefix`。前者仅展示本路线后续事件，后者按独立游标逆向读冻结切点前的对话，显示为只读原话，不当作可编辑事件或附件授权。旧后端仍走本路线原有事件/历史接口，不改向父会话取历史。新会话确实出现在列表且期间没有切换选择才跳转；编辑失败保留草稿。验证：`app/live-state.test.ts`、`scripts/workbench-branches-browser-smoke.mjs`（隔离 Edge / 模拟慢后端）。

`conversation/UserMessage.vue` 负责原文气泡、长文折叠、悬停/聚焦操作及内联编辑；`MessageStep.vue` 负责一条过程消息、工具和 diff 的按需挂载。`ConversationView.vue` 通过 `run-disclosure.ts` 按真实终态折叠已结束的过程，异常在摘要保持可发现且不覆盖手动选择，final正文独立显示；工具详情始终按手动选择展开，另展示待回答及已保存但交接未确认的问题。`GoalBar.vue` 不固定显示终态目标，空态入口在输入工具栏；字段按需展开。`projection.ts` 增量处理新事件，`live-state.ts` 保留稳定响应对象，旧页插入时重建投影；状态查看不修改模型历史或请求缓存。`collaboration-state.ts` 在真实写回执后立即更新领域状态，旧读请求不能覆盖回执或编辑草稿。

```text
原桌面状态/启动绑定 → host 验证实例 → 受信 HTTP → Bot 的 DesktopWorkbench
人类输入 → 原持久会话队列 / AgentMessageService → 共享 Agent、工具、Jobs、MemCore
真实模型/工具/交付事件 → 同一 HostJobStore 展示记录 → 页面按序轮询/分页
资源句柄 → 原 materials / artifact broker → 按需内容或原生完整性校验下载
```

执行与查看分开：窗口断开不撤销已受理任务，停止始终带准确运行引用；迟到回复写原会话。MemCore 压缩不删除独立展示正文。旧聊天只读取首次观察边界之前的原历史，避免新回复重复；旧历史已有的附件引用可继续读取，未保存的早期工具明细不凭空补造。

- [调用] `live-state.readSnapshot` → `transport/api.request('/state')` → `recovery.applyRunSnapshot`：连接/选择代次、每会话读取票据及同运行 epoch/数值 revision 排序防止旧读覆盖；显式 `recovery={}` 会清空状态。事件只负责轨迹，不写恢复投影。角色队列 revision 是 opaque 字符串，只原样回传不数值排序。[依据](app/live-state.ts)：`readSnapshot`、`loadSelection`；[投影](app/recovery.ts)：`applyRunSnapshot`。
- [调用] `/events`、`/state` 的只读请求由 `transport/api.ts` 限时 10 秒，覆盖响应头及 JSON 正文；超时终止原读取并拒绝其迟到结果，原轮询继续从已收游标重试。切换/关闭仍由原 signal 取消，传输忽略 abort 时也解除等待；不为 `/messages` 等写入增加自动重试或超时成功推断。[验证](transport/api.test.ts)、[轮询恢复](app/live-state.test.ts)。
- [调用] `RecoveryBar` 与 `ComposerView` → `live-state.controlRun` → `/stop` 或 `/continue`：携带原 `run_id/expected_execution_epoch/expected_revision`；继续另带按身份、会话与准确运行意图稳定派生的 `request_id`，不调用 `/messages` 或重放输入。重复触发锁定，受理/冲突后复读 `/state`，切对象后的结果不写当前视图。[依据](app/live-state.ts)：`controlRun`；[稳定 key](app/recovery.ts)：`continueRequestId`。
- [依赖] `RecoveryBar` 仅在主动打开“轨迹”时进入正文滚动区，普通对话与输入框上方不挂常驻面板；分别读取 `SessionView.recovery` 和 `maintenance`；仅 `maintenance.state=compacted && committed=true` 显示摘要完整提交。角色队列 `attempts` 不充当 SDK 准入次数，`actual_attempts=null` 不补猜。[依据](conversation/RecoveryBar.vue)；[桌宠同身份投影](../pet/README.md)。

页面初始渲染最近 100 条消息，往上阅读时扩大连续窗口，已经加载的后半段保留；新消息不挤掉阅读中的首条，回到底部时恢复最近窗口。工具列表先显示最近 100 条，较早部分显式展开。事件列表不包含完整大正文。文本预览最多 256 KiB、图片最多 24 MiB；超出或非 UTF-8 格式可打开原文件。图片只读原作用域内容端点，禁用重定向；共享 Artifact reader 核对实例、size/MIME/SHA-256 头、元数据 size/MIME 和实际流字节后才发布 blob URL。控制中心仍为 8 MiB 栅格图，工作台保留原 image（含 SVG）策略，不把 HTML 当图片。重复打开不重发同一待完成读取；切换资源、会话、身份或关闭时取消旧读取，迟到的成功/失败不能覆盖新选择。HTML 沙盒不授予同源与宿主权限，禁止连接请求；关闭时卸载 iframe、释放全窗图片租约；仍被可见缩略图引用的已验证blob不撤销，无消费者条目按有界LRU淘汰，切会话/身份或销毁清空并撤销。原生下载仍由 Rust 独立校验。不要添加强制软件渲染参数。

运行与模型状态取自该次请求的实际事件，配置表单用于编辑设置。逐会话选模的 `GET/POST /workbench/model` 与 `POST /workbench/model/options` 必须同时登记在共享 `src/desktop-conversation-transport.js` 的精确路由白名单，才能由原生签发的桌面短 token 认证；不透传管理凭据，也不放宽为整个 `/workbench/model/*`。验证 `npm run smoke:desktop-conversation-auth` 覆盖三个真实传输入口、Bot 前缀及错误方法/相似路径拒绝。

`collaboration-state.ts` 沿服务端 `next_offset` 读完待处理页，切对象后停止旧续页。`QuestionCard` 将已保存答案与交接状态分开；失败/未知可在重新进入会话后显式重试，复用服务端原 answer_id/question_revision/selected/custom，不能改写为新答案。交接 accepted 后卡片退出待处理列表，不表示模型已读。验证 `collaboration-state.test.ts`、`workbench-live-browser-smoke.mjs`（分页、失败后重入、原身份重试）。

## 验证

在 `desktop_pet_next/`：

```powershell
npm run workbench:check
npm run workbench:test
node --test scripts/artifact-blob.test.mjs
node scripts/chat-image-preview-smoke.mjs
npm run smoke:desktop-conversation-auth
npm run smoke:workbench-browser
npm run smoke:workbench-live
node scripts/workbench-media-preview-browser-smoke.mjs # 隔离媒体/PDF 像素测试，需 FFmpeg 和 Edge
node scripts/workbench-her-desk-browser-smoke.mjs
node scripts/workbench-appearance-browser-smoke.mjs
node scripts/workbench-image-viewer-browser-smoke.mjs
node scripts/workbench-markdown-browser-smoke.mjs
node scripts/workbench-v10-reading-browser-smoke.mjs
node scripts/workbench-thumbnail-browser-smoke.mjs
node scripts/workbench-composer-browser-smoke.mjs
node scripts/workbench-composer-toolbar-browser-smoke.mjs
node scripts/workbench-model-selection-browser-smoke.mjs
node scripts/workbench-model-integration-browser-smoke.mjs
node scripts/model-settings-browser-smoke.mjs
node scripts/workbench-disclosure-browser-smoke.mjs
node scripts/workbench-inline-detail-browser-smoke.mjs
node scripts/workbench-navigation-browser-smoke.mjs
node scripts/workbench-recovery-browser-smoke.mjs
npm run build
npm run tauri -- build --no-bundle
```

浏览器 smoke 各自启动临时 Vite 与无头 Edge；`smoke:workbench-live` 用开发态明确注入的隔离 HTTP fixture 检查实际页面控制器、可选项目创建、活动中切换、持久草稿、复制、逐附件移除、失败重试、资源、改名、停止和重载；图片 fixture 提供真实 size/hash/MIME 头，检查错误 hash 不创建 URL、重试恢复、切换取消慢流和 URL 撤销，不连接生产模型。共享 reader 的缺头、重定向、实际超声明、流失败和取消由 `artifact-blob.test.mjs` 覆盖；401 刷新必须保留 redirect/signal/maxRedirections，由鉴权 smoke 核对。截图在 `tmp/workbench-smoke/`、`tmp/workbench-live/`，结束关闭自建进程。`AKANE_PLAYWRIGHT_MODULE` 可指定现有 Playwright 模块。

模型页子代理区与主/视觉一样提供读取候选和点击即保存，手输模型名在确认更改后直接保存；不保留「保存主模型」「保存视觉模型」按钮。`inherit` 改选独立子模型时明确切到 `shared_service`，只复用主连接，不复用主模型名。子代理模式、模型和独立连接草稿参与分区保护与全部保存，不因保存其他区而重置。预设卡片的子代理候选按卡片当前连接及所选预设自己的凭据探测，不借活动配置凭据；候选选择先填入卡片。唯一的「保存修改/保存预设」在保存成功后按返回 ID 直接应用，应用失败不重复创建，提示已保存但未确认套用。在途运行仍保留冻结的旧模型。

`settings/pages/ModelPage.test.ts` 与 `PresetEditor.test.ts` 直接执行真实 SFC setup，覆盖分区/连接草稿保留、统一提交、三路候选直存或选入预设、预设保存后直接应用、失败与重复触发、A→B→A 和断连迟到结果。`model-settings-browser-smoke.mjs` 在真实 ModelPage/PresetEditor 模板上检查同一批交互、预设编辑与子代理候选、空列表、重入及浅/深色 900px 布局；使用隔离内存 settings port，不连接生产后端、原生凭据或模型，截图在 `tmp/model-settings-smoke/`，finally 关闭自建 Edge/Vite。实际设置壳仍由 `smoke:settings-shell` 核对。

`workbench:test` 同时覆盖独立领域投影慢响应/切对象、旧修订冲突、回答同 key 重试、重复触发与分支迟到结果。`smoke:workbench-live` 增加真实 Vue 页目标创建/暂停继续/CAS冲突保留编辑、三类问题回答、新分支与原路线保留，并验证后台运行失败后的首个人类追加在增量读取和重开页面时均保留原顺序；仍仅连接隔离 fixture，不代表生产模型已验收。

`run-disclosure.test.ts` 与 `app/projection.test.ts` 核对真实final/终态及展开优先级；`sessions/character-avatar.test.ts` 覆盖manifest默认项精确匹配、缺失/解码失败与换包迟到隔离。`workbench-v10-reading-browser-smoke.mjs` 默认读取版本化只读 `scripts/fixtures/v10-reading/baseline.css`：只摘录V10阅读相关tokens、文字、diff、code、table及段距规则（含thinking-demo.css的#feed字号），不依赖被忽略的本地归档、原型页面/JS/素材，也不从生产CSS生成期望值。`provenance.json` 记录来源文件SHA-256、摘录范围及基线LF归一化hash；变更必须对照原始来源审查。可选设置 `AKANE_V10_REFERENCE_DIR` 为含 `index.html`、`markdown.css`、`thinking-demo.css`、`palettes-v10.css` 的原V10目录进行实物对照。两模式均隔离比较浅/深色computed样式、会话与文档字号、diff计数/双行号/折叠、转义/完整大文本/复制及400px溢出；截图在 `tmp/workbench-v10-reading/`。`workbench-image-viewer-browser-smoke.mjs` 检查图片横向平移、Ctrl+wheel锚点缩放、弹层输入隔离与根页面无溢出；隔离浏览器检查不代替真实触控板/WebView设备验收。

`app/recovery.test.ts` 覆盖 numeric/opaque CAS、显式清空、稳定 key、重复触发、切对象/迟到快照与事件、受理不等于恢复、CAS 冲突复读。`workbench-recovery-browser-smoke.mjs` 在真实 Vue 页验证角色队列精确停止、短重试/等待/手动恢复、继续不重发输入、维护提交门槛、可用输入区、状态清空与重新进入，并核对普通对话没有恢复面板、轨迹诊断随正文滚动；截图在 `tmp/workbench-recovery/`，finally 关闭自建 Edge/Vite，不连接生产后端或个人 Chrome。

`ComposerView.test.ts` 直接运行真实 SFC setup，覆盖按角色/工作会话/身份 key 隔离的提交锁、迟到/重复回调、错误归属和附件按钮状态；`live-state.test.ts` 验证在途附件快照与旧连接回执。`workbench-composer-browser-smoke.mjs` 启动临时 Vite/Edge，在实际 App/Composer/transport 上使用可控延迟 HTTP fixture，检查双会话慢提交、切回禁重发、原 key 失败重试、身份切换、修改文字/附件、附件-only 禁发送与显式停止、重进页面；截图在 `tmp/workbench-composer/`，finally 关闭自建浏览器与服务器。它不连接生产后端或模型。

仓库根的共享基座测试：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_workbench_sessions tests.test_workbench_observations tests.test_workbench_resources tests.test_workbench_shared_agent tests.test_workbench_projects tests.test_workbench_feedback tests.test_desktop_conversation_auth
$env:AKANE_NATIVE_UI_EXE=(Resolve-Path desktop_pet_next/src-tauri/target/release/akane_desktop_pet_next.exe).Path
.\.venv\Scripts\python.exe -m unittest tests.test_workbench_native
```

`test_workbench_shared_agent` 实际运行共享 Agent 循环与 MemCore，模型仅由本地 HTTP MockTransport 提供；`test_workbench_native` 复制本次 EXE 到临时实例，实际检查隐藏桌宠冷启动、启动器重复激活同一窗口、关闭后重开，不触碰现有后端。隔离测试不能替代日后生产长任务、真实模型和 QQ 的使用验收。
