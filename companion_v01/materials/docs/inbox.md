# 附件台账、关注与清理终态

返回[材料地图](../README.md)。来源物化/重试见 [ingest](ingest.md)。inbox 管用户输入材料的会话记录，不等于生成物、角色资源、长期记忆或实际文件交付。

<a id="service"></a>
## 状态与共享实例

[AttachmentInboxService](../inbox/service.py) 组合状态、匹配、关注、读取、上下文和原图方法，持有 Store、当前/历史存储根、workspace URI resolver、材料事件 recorder、健康标记及唯一 `_section_cache`。[engine_services/materials](../../engine_services/materials.py) 创建并复用服务；读取/视图 mixin 不另建 Store 或快照缓存。

公共业务入口按 `private_asset_scope` 使用可信私人账户映射；记录、关注和定位均带 profile/session。当前消息明确绑定、历史活跃材料、跨渠道私人共享是不同来源语义；QQ 群的 latest 约束由工具/渠道适配处理，不能用本服务普通 latest 扩大当前回合材料范围。来源作者/消息来自接入元数据，不能从文件名推断作者或授权。

<a id="lifecycle"></a>
## 创建、就绪、事件与等待

[lifecycle](../inbox/lifecycle.py) 的 create_pending 建立 `pending_observation` 后写 reference 事件；mark_ready 委托 Store 同时更新记录与自动关注，使用 90 秒批次和最多 30 项预算。ready 的判断来自处理结果，不是创建/排队回执。

材料 recorder 接收实际返回记录的副本；None 不记录。recorder 异常或非 ok 回执把 timeline 健康标记置为 false，模型活动索引回退为 turn 模式；健康且有 recorder 时用 event_backed 记录，避免每轮重复注入整份索引。文件生命周期仍归材料服务，记忆事件不代替磁盘操作。

`wait_for_attachments_settled` 只在指定 ID 中等待 pending，分别返回 ready/failed/pending/missing；`ok` 表示没有待完成项，不代表全部处理成功。超时保留 pending，不以等待结束制造 ready。

<a id="observation"></a>
## 图片完成不能复活已清理 ID

[image_observations](../inbox/image_observations.py) 由 [VisionObservationRouter](../../engine_services/vision.py) 对 attachment_image 调用，要求 target 的 owner_profile/session/attachment_id 完整。成功合并既有 detail 保留来源/作者，再走 mark_ready；失败经同一 Store 更新并记录返回值。没有 inbox 的回退路径也必须用 Store 的条件写入。

**cleared 是同一附件 ID 的终态，靠 Store 写入时条件保证，不靠回调前先读一次状态。** 普通更新、mark_ready、后台成功/失败和缓存观察都不能改回活跃或重新聚焦。Store 返回 None 后不可用旧 item 伪造新的 ready/failed 事件。终态不等于后台任务已经取消，也不保证解析/下载没有继续消耗资源；它保证台账、关注和证据不被迟到结果恢复。

<a id="selection"></a>
## 精确选择与多目标

[selection](../inbox/selection.py) 区分精确 handle/ID、名称匹配、序号与 latest，使用当前 profile/session 和 kind 过滤；未找到与同名歧义分别返回，不能替用户任意取一项。活跃列表是 ready/pending/failed，不含 cleared；历史匹配按现有 Store 查询继续定位，不因显示预算删记录。

[targets](../inbox/targets.py) 规范化类型、序号/顺序及多目标，按 attachment_id 去重；all/current/latest 有其专用语义。清理返回 unresolved 和 ambiguous_targets，部分命中不意味着所有目标都已处理。

<a id="inspection"></a>
## 检查、关注和展示预算

[inspection](../inbox/inspection.py) 的 sync_workspace 选择并更新既有焦点，受最多 30 目标限制；inspect_attachment 精确查询更新使用时间并给安全来源状态，all 使用活动上下文而非无界 SQL 导出。[contracts](../inbox/contracts.py) 规定活跃状态、默认上下文 24000 字符、单项 12000 字符与类型预算；context/labels 等在自己的视图层裁剪。

材料时间线不可用时，活动索引及 inspect(all) 使用近期最多 30 条/12000 字符回退，数据库先按 kind 有界取；超出只说明仍有未展开内容，不猜总量、不称全列。历史条目仍可凭 handle/名称继续检查/分段读取，不因提示预算丢弃失败记录。

`source_access` 只投影 locator_available、来源类型、过期时间、最近尝试 route/status/reason 等允许字段，不披露私有 locator。其 managed_copy_available 当前来自是否记录 storage_relpath 的提示，不是磁盘存在性证明；实际读取/重试还须安全路径解析。不要把检查卡片当作已查看图片像素或完整文档。

<a id="storage"></a>
## 存储根、历史根与外部 URI

[storage](../inbox/storage.py) 的公开 resolve_storage_path 提供原始字节定位：workspace URI 交现有 resolver，返回存在的普通文件；托管路径在当前根和历史根中 resolve 并以 relative_to 校验，再选择存在文件。路径越界/解析异常/缺失均不可猜测补全；历史根兼容只用于原记录，不产生新权限。

`_section_cache` 归该 inbox 实例；读取快照验证与分页归 reading。清理至少 discard_attachment(profile,session,id)，不能只撤焦点而留下可继续读取的旧快照。外部 workspace 文件即使可读，也不因此成为附件清理可删除的资产。

<a id="cleanup"></a>
## 清理状态与真实删除分开

[cleanup](../inbox/cleanup.py) 先把明确选择项标 cleared，再统一 `finish_cleanup`：按原 owner/ID 失效 section cache，按 delete_storage 决定是否尝试删除，最后记录实际清理事实。默认仅退出工作台并保留字节；`purged_files`、`purge_failures`、`already_absent_files` 必须分别报告。

- `workspace:` 返回 external_source_retained，不删外部源。
- 当前/历史根都需再次验证归属，越界、无可靠位置、非普通文件、unlink 错误分别保留明确失败；不能把 UI 已清理说成磁盘已删除。
- 删除失败仍保持 cleared，事件不宣称 deleted；原已清理行可以再交 finish_cleanup 重试物理删除。重复删除已不存在文件记 already_absent，不伪造新删除。
- [QQ 自动缓存回收](../../channels/qq/inbound/attachment_ingest.py) 的准入/保留期归 QQ，获准项复用 finish_cleanup，因此与手动清理共享文件边界、缓存失效和事件语义。材料服务不替 QQ 扩大自动删除范围。

验证入口：`test_vision_inbox_completion` 用真实后台阻塞/释放验证成功和失败迟到、保留/删除字节均不复活，且其他材料焦点不受影响；`test_attachment_retry_ownership` 验证清理原副本而保留导入源；`test_qq_media_cache_cleanup` 验证越界与删除失败不谎报；另看 `test_attachment_inbox`、`test_attachment_inbox_runtime`、`test_attachment_fallback_budget`。这些是应选的行为回归入口，不代表本次文档整理已运行测试。
