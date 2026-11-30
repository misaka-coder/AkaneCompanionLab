# 场景服务开发地图

场景服务管理房间快照、动作、资源目录、逐句呈现和剧情推进。养成数据归 Care，模型执行归 Agent/coordinator；场景持有自己的房间、请求、交付与剧情状态。

## 按问题定位

| 要改什么 | 入口与状态归属 | 主要交接 |
| --- | --- | --- |
| Bot 装配、会话准入与取消 | [composition.py](composition.py)：`compose_room` | [bots/http.py](../bots/http.py) → scene → 引擎与 coordinator |
| 请求和返回契约 | [contracts.py](contracts.py)：`Identity`、`RoomState`、`Presentation`、`StoryRunState` | HTTP 与场景客户端共享版本化类型 |
| 房间动作、重复请求与恢复 | [actions/service.py](actions/service.py)、[actions/journal.py](actions/journal.py)、[repositories/room.py](repositories/room.py) | Care 权威回执、房间事务与 outbox |
| 资源目录、导入与换装 | [resources/catalog.py](resources/catalog.py)、[importer.py](resources/importer.py)、[wardrobe.py](resources/wardrobe.py) | 角色资源服务、共享 assets 与发布目录 |
| 商品编辑与养成动作 | [adapters/care.py](adapters/care.py)：`CarePort` | [Care 商品写入](../care/shop_settings.py)与养成 runtime |
| 生成、取消、逐句播放与回执 | [呈现机制](docs/presentation_and_story.md#生成与交付) | 场景 beats → 客户端 → receipt → 时间线 |
| 剧情编译、分支、模型节点与续接 | [剧情机制](docs/presentation_and_story.md#剧情加载与运行) | 脚本、房间/Care 事实、固定运行脚本与 Presentation |
| HTTP 鉴权与错误状态 | [routes/scene.py](../routes/scene.py)：`build_scene_router` | 管理授权先于私有读取和写入；静态资源走受限文件解析 |

## 装配与作用域

`compose_room` 是接收整个 Bot runtime 的装配点：创建房间 repository、CarePort、资源 catalog、StoryLoader，再装配 RoomService、StoryService 与 PresentationService；同一 `generate` 回调供普通场景回合和剧情模型节点使用。

- `Identity` 包含 `profile_user_id`、`session_id`、`character_pack_id`。[`room_key`](repositories/room.py) 只取 profile 与角色包，因此房间装备、动作幂等、剧情运行和结局跨该角色的会话共享。
- 呈现、回执和取消按完整 Identity 隔离；场景传入引擎的 `user_id` 是 session，`real_user_id` 是 profile。HTTP 请求携带的 Identity 是业务选择，不替代路由授权。
- 房间、动作、剧情、呈现和 outbox 共用 `users_data_dir/scene/rooms.sqlite3`；房间与剧情写事务使用 `BEGIN IMMEDIATE`，异常回滚，连接在退出时关闭。运行中的异步任务另由各 service 的进程内 `active` 表持有。
- 角色资源根来自实例角色资源服务/`characters_dir`，全局剧情目录是 `users_data_dir/stories`。实际共享 assets 根由 composition 传给 catalog，修改根路径时核对真实装配值。
- `generate` 先取得 public guard，再持有 coordinator 会话控制，在线程中调用 `engine.process_turn`。取消请求停止 token 后等待实际 worker 到安全边界，才释放会话与准入；HTTP 等待取消不代表工作线程已停止。

## 动作恢复与事实发送

[`ActionJournal.execute`](actions/journal.py) 先恢复当前 room scope 的意图，再检查 `(scope, request_id)`：指纹由 kind、target、count 组成；同 ID 不同内容返回 `request_id_conflict`，相同内容返回旧结果。新请求的 `expected_revision` 必须匹配房间 revision，否则返回 `revision_conflict`。

意图先单独提交，再由 `recover` 调用 [`RoomService._apply`](actions/service.py)。购买、投喂、领零花钱交给 CarePort，以同一个 request_id 调用养成权威；进程在 Care 保存后崩溃时，恢复复用养成回执，避免二次扣费。成功动作增加房间 revision；动作结果、事实 outbox 和意图删除在房间事务中保存。快照读取也会恢复意图。

`_apply` 对换装、背景、音乐、位置、触碰校验当前 catalog/允许值，换装需要发布的内置资源先发布到角色包。模型回应和实际动作分开：回应失败不撤销已成功购买，也不重放动作。

`RoomService.flush_events` 每批取最多 50 条未交付事实，在读取事务外调用 `engine.record_plugin_timeline_event`，使用稳定 `source_id=scene:<event_id>`。仅返回成功才标记 delivered；异常或失败保留待重试。动作、资源、呈现、交付与剧情完成复用此 outbox，由既有时间线入口处理重复 source_id。

## 商品写入

`CarePort.add_shop_item` 转交 [`upsert_scene_shop_item`](../care/shop_settings.py)，共享锁覆盖读取、ID/名称 upsert、原文检查与唯一临时文件替换。保留生成 ID、scene 字段长度及部分 effects 的历史输入兼容，并保留未请求修改的 QQ 上架、图片和其它元数据。

原文变化返回 `shop_revision_conflict`，路由映射 HTTP 409；失败原样进入错误分支，只有成功才读快照。该锁协调当前进程接入的写入，原子替换并非跨进程事务；金币与库存继续由 Care runtime 保存。

## 资源目录与发布

[`ResourceCatalog.build`](resources/catalog.py) 合并角色 manifest、共享场景/BGM，并从目录内容生成 revision；内置备用服装仅归 `akane_v1`。[`file`](resources/catalog.py) 先解析并验证根内路径，再检查允许的目录/扩展名；`characters/` 资源按配置的角色根解析，路径穿越或缺失返回 `resource_unavailable`。

[`ResourceImporter.publish`](resources/importer.py) 复用角色服务的包 ID 与路径包含校验：

- 图片经 Base64、大小、格式、尺寸与 Pillow 校验；服装需要实际透明度。图片和元数据在角色包内独立暂存目录准备，以目录替换发布到包 assets。
- 音频经大小与文件头识别后，发布到共享 `assets_root/bgm/custom`，附名称元数据；其暂存位于角色包内。音频与元数据是分别移动，和数据库写入不构成一个事务。
- 内容/名称/类型摘要生成稳定资源 ID，相同资源可重复导入。发布后写 `scene.resource_added`，标记 `equipped=False` 并刷新快照；导入本身不更改房间选用状态。
- [`publish_bundled_outfit`](resources/wardrobe.py) 在选用指定内置服装时复制资源、写元数据并发布到角色包，复用 catalog 的根和包含边界。

## 验证入口

| 修改范围 | 相关测试与重点 |
| --- | --- |
| 房间动作、幂等、恢复与资源 | [test_scene_room](../../tests/test_scene_room.py)、[test_scene_recovery](../../tests/test_scene_recovery.py)：重复购买、版本冲突、崩溃后不二次扣费、路径边界、导入不自动装备 |
| 商品与并发编辑 | [test_scene_shop_write](../../tests/test_scene_shop_write.py)、[test_care_shop_settings](../../tests/test_care_shop_settings.py)：ID/名称兼容、QQ/图片保留、并发成功不丢失、冲突与拒绝零覆盖 |
| 场景提示、生成、取消与回执 | [test_scene_presentation](../../tests/test_scene_presentation.py)、[test_scene_recovery](../../tests/test_scene_recovery.py)、[test_harness_prompt](../../tests/test_harness_prompt.py)：逐 beat 表情、规范正文、交付顺序、过期/跨 scope 回执、失败保留动作 |
| 剧情与模型节点 | [test_scene_story](../../tests/test_scene_story.py)、[test_scene_story_v2](../../tests/test_scene_story_v2.py)：条件、分支、模型失败、并发生成期间数据库可用、历史续接、收束提示及共享回执 |
| 路由身份与装配 | [test_scene_route_auth](../../tests/test_scene_route_auth.py)、[test_backend_route_modules](../../tests/test_backend_route_modules.py)、[test_bot_runtime](../../tests/test_bot_runtime.py) |

真实场景 UI、设备音频与生产模型需实机验收；重点检查慢生成、重复触发、取消、缺资源、重新进入与客户端中断。状态或跨模块契约变化时同步本地图、[机制专题](docs/presentation_and_story.md)及对应消费者说明。
