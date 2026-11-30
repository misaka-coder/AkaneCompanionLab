# 第二轮审查整改决议与验证

日期：2026-11-07。起始基线：`main@83063d31`。用户授权目标模式连续处理第二轮确认的问题；不推送、不重启运行实例。

## 处置原则

先判断代码是否应继续存在，再决定修复方式。无生产用途的历史入口删除；仍需用户能力迁入现有链路，删除旧 URL 与专属适配；独立职责、权限和可靠性边界仍保留。不为旧测试添加业务 fallback。

## 已完成切片

| 审查项 | 处置与用户可见变化 | 本地提交 |
|---|---|---|
| R1 无鉴权全局 reset | 删除 `/reset` 和无人使用的退役 `/admin/memcore/backfill` 空壳；移除仅供 reset 的 Engine/视觉转发方法。没有新增确认框或兼容 URL。Store 层已有测试/维护重置能力不暴露为 HTTP。 | `e1dc1666` |
| R2 旧会话接口漏鉴权 | 删除旧 `/sessions`、`/sessions/ensure`、`/sessions/messages`、`/sessions/rename` 及专属 router；恢复能力迁入鉴权的 `/workbench/bootstrap`，完整角色历史复用 `/workbench/history?view=conversation`。桌宠和控制中心经现有短期会话凭据桥接，Rust 旧管理路径同时删除，不留 alias。保留物理会话绑定和主人私有记忆映射的区别。 | `12a1070a` |
| R3 无令牌本机来源边界 | 无令牌 loopback 请求须满足真实 Tauri/Vite 或本机目标同源；拒绝外站、null、畸形来源。合法管理/会话凭据仍按原验证，不以 CORS 代替授权。无头本机原生请求仍可用，非恶意本地进程隔离。 | `6a7a86ae` |
| R4 并发产物路径碰撞 | 在共享分配层原子预留独占目录；所有生产写入者复用，文件仍可用独占创建或原子替换。不同会话生成同名文件不覆盖，删除/失败不影响另一份。 | `5ae2238f` |
| R5 清理后迟到结果复活 | Store 条件写保证同 ID 的 cleared 状态不可复活，拒写不改变其他焦点；移除缓存失败路径在拒写后伪造 failed 事件。重新导入创建新 ID。 | `83453da2` |
| R6 入队等待取消导致滞留 | 队列持有并保护完整的落库+调度操作，不让 caller 取消跳过 worker 唤醒；沿现有任务集合处理关停，不建立第二套队列。 | `390f9daf` |
| R7 插话 claim 无续租 | 接受插话时转交给精确 turn 的租约持有者；续租/退役/关停都沿该归属，消费前核对精确 claim 并标记 processing。未消费回队，已开始但结果不明保持 unknown，不重播。 | `2f9999d6` |
| R8 归档迟到覆盖选择 | 回执绑定连接和选择代次；可以刷新列表，但不能改变后来选择或关闭后来打开的资源面板，包括 A→B→A。 | `afbbf877` |
| R9 创建重试换幂等键 | 同一表单、同一输入的未决创建意图复用 key；新开表单、修改输入、切换身份或成功后的新意图使用新 key，不按名称永久去重。 | `afbbf877` |
| R10 目标创建 blocker 丢弃 | 新建时不展示/提交领域契约不支持的 blocker；编辑已有目标仍支持。成功确认仅比较实际提交字段，冲突保留草稿。 | `afbbf877` |

十项均已完成处置；本轮没有新建兼容层或保留旧会话 URL。

## 验证记录（按实际批次，不合并冒充全仓统计）

- 主审 reset/安全第一批：安全 25 项初次有 1 项测试夹具错误：模型配置 Store 的 `path` 被裸 Mock 代替，真实 preset 路径构造失败。改为临时真实 Path，保留原授权拒绝和不得调用存储/模型的断言。此后安全 25、视觉 7、Store 24 共 56 项全部通过。
- 同批其他检查：embedding runtime 19、旧媒体数据保留 3、桌宠会话凭据 6，全部通过。数据保留测试只在临时库执行，不清空生产数据。
- 主审独立复跑六模块：bootstrap 4、steer leases 7、local origin 12、queue shutdown 9、vision completion 5、plugin managed artifacts 19，共 56 项全部通过；后续新增测试另列。
- 材料协作回归：9 模块 130 项通过；补齐最后缓存/二次清理测试后 4 模块 49 项通过。隔离加载旧实现时新测试出现 9 个预期断言失败，证明回归能够捕获原问题。
- 来源边界：12 新测试 + 6 会话凭据 + 3 小屋授权 + 14 卫星本地能力 = 35 项通过。真实 Chrome + 两个临时 loopback 端口：跨源 text/plain/no-cors POST 实际到达后端 403、无 OPTIONS、落盘和运行值未变；同源 POST 200 并实际保存。sandbox-null 浏览器用例超时，不计通过；null 由实际 ASGI 路由验证。
- 前端工作台：108 项测试（原 94+新增 14）、vue-tsc、Vite build 通过。真实 Edge 无头运行新增 session-intents 与原 composer smoke：慢归档切换、资源面板保护、重复 Enter、响应丢失重试、重新开表单、新建/编辑目标字段全部通过。使用真实 App/SFC 和隔离 HTTP fixture，不代表生产后端或 Tauri 原生已部署。
- 生命周期：入队切片 shutdown 9 + inbox 26 = 35 项通过；插话切片新增 8 项测试，覆盖多次真实 heartbeat、拒绝、取消/退役、关停、追加失败/中断、续租失败及真实 HTTP→协调器→队列→MemoryStore 交接。相关 Agent 主线 36、路由 91（迁移删除前载入的测试数）、QQ 插件 9、工作台观察 16、会话 7 等通过。测试以 1 秒租约和受控 DB 时钟加速边界，不等待生产 300 秒，也不调用外部模型。
- 最终主审四模块集成：路由 91、bootstrap 4、steer 8 通过；Bot runtime 27 初次有 1 项既有 fixture 缺少真实 `bind_loop` 接口。补显式 Mock 并断言绑定当前实际 loop 后，27 项复跑全部通过；未改生产 lifecycle 或吞掉错误。保存初次失败日志与复验日志，不把原失败批次改记成功。
- 扩展 `scripts/smoke_core_backend.py` 并通过：启动真实完整应用，验证默认/Bot 前缀下六个旧接口均无注册（实际响应 405），两轮临时 loopback 模型请求写入并延续记忆，新 bootstrap/history 读回四条真实消息和最新回复，本地 pwsh 命令成功；退出后真实关停。不是生产服务或真实远程模型验收。
- 会话迁移：bootstrap/附件/实际多 Bot 装配等最终 25 项通过；真实 host 的 sourceOptions→短期凭据签发→plugin-http IPC 测试 2 项通过；Cargo `backend::tests` 7 项通过。桌宠与控制中心真实浏览器 smoke 通过且 0 页面错误，控制中心验证 token header、慢恢复、历史分页切角色、失败后重新进入。前端 build 通过。

## 保留的验证失败

没有扩大为与本次无关的 UI 文案/源码断言整理。以下四项在 `83063d31` 源码只读映射下逐项复跑也失败（未 checkout、未改工作区），保留用例和输出：

- `test_desktop_pet_frontend_contract` 中 `control_center_selects_one_bound_bot`（期待 data source 内仍存在旧动作字面量）、`system_media_read_only`、`tts_prefetch`、`panel_buttons` 四类源码断言。
- `control-center-v2-smoke.mjs` 的既有模型文案断言期望“把她连接到真正的模型”，不属于本轮会话迁移的功能断言；实际迁移数据源/IPC及控制中心浏览器验收通过。
- 来源边界 sandbox-null 浏览器场景超时；该来源仅报 ASGI 实路由已验证，不报浏览器通过。

这不是全仓全绿结论；以上检查之外的生产 QQ、真实桌面安装/外部模型和全仓测试不在本轮验收范围内。

## 范围和保留边界

- 不修改、删除原有 `artifacts/` 和 `docs/our_story_from_beginning_to_now.md` 未跟踪材料。
- 没有真实模型付费调用、QQ 外发、生产用户记录重置或生产重启；本次代码完成不等于运行实例已加载。
- 生成物失败/删除后可能留下空的独占目录，本片不引入全局扫描清理。材料公开清理选择器原先只选 active 的限制不扩展。
- 各类 accepted、committed、consumed、delivered 事实继续分开；权限、精确 claim、取消和幂等边界不会交给模型自行记忆。
