# 养成持久化与商店

状态归属和真实渠道交接见[模块地图](../README.md)。运行资产保存在 `care_runtime.json`，商品定义保存在角色包 `character.json`，二者使用各自锁与提交边界。

## 运行状态事务

[CareRuntimeStore](../runtime.py) 的实例 `RLock` 保护业务计算；[persistence.py](../persistence.py) 从已提交 `_state_json` 解码独立树供一次操作修改。`_save` 序列化、写唯一临时文件并替换正式存档，成功后才发布 `_state/_state_json`，finally 清理临时文件。保存失败不会把未提交余额、库存或回执发布为内存权威；损坏 JSON/非字典存档显式失败，不重置账户。

- [完成回合](../turns.py)以 `turn:角色:会话:事件` 去重，事件 ID 为空时没有跨重放幂等保证；重复事件返回当前快照。QQ 或 shared_body 分支应用身体经过时间更新，快照在保存成功后返回。
- [库存](../inventory.py)购买/发放/消费在同锁内检查事件回执、变更资产并保存，重复事件返回历史事件；失败后同 ID 可以重试。回执仅在有界 `care_events` 内保留，不是永久账本。
- [桌宠动作](../desktop_actions.py)以 request ID 保存成功回执，指纹含会话、动作、物品和数量；同 ID 同指纹返回已存结果，异指纹返回 `request_id_conflict`。账户最多保留 200 条桌宠回执；失败动作不登记成功回执，但其快照刷新/时间变化仍可能保存。
- [供奉](../rewards.py)将物品消耗、身体/关系效果与当日奖励写入同一状态事务；[互动](../interactions.py)以事件/作用域核对冷却并保存结果。业务成功与 QQ/桌宠消息交付是不同回执。

## 历史状态兼容

首次读到 v1/v2 时，[migrations.py](../migrations.py) 将旧角色身体/用户关系冻结为 `legacy_v2`，只按迁移时已知会话及成员种入身体/关系；无法恢复过去独立身体时以冻结值为起点，随后各会话独立演进。金币/库存拆到角色用户账户，不复制成每会话资产。未知 schema 显式拒绝。

加载器先保存精确原始 `.pre-v3.bak`，已有备份不覆盖，再迁移和保存。`restore_relationship_anchors` 修复早期 v3 缺失锚点时要求来源可证的原迁移基线及相同 `legacy_v2`，保留迁移后的资产/状态，不根据今天的会话推测旧成员。核验入口是隔离副本上的 [check_owner_private_migration.py](../../../scripts/check_owner_private_migration.py)。

旧 v1/v2 加载迁移与早期 v3 的显式锚点修复不是同一步：加载既有 v3 不会自动重构缺失历史。修复只合并基线与当前都存在的关系，累计旧／新互动、取最早认识／投喂和最大签到峰值，以修复版本防重复累加；养成快照不以 `first_seen_ms` 重算记忆时间线的相识日期。

[client_state.py](../client_state.py) 首次桌宠初始化接受规范化旧客户端状态，建立 authority version 后不重复导入。未绑定桌宠可一次认领保留的旧角色桌宠快照；主人共享绑定直接采用 QQ 账户/现有身体关系，不导入旧本地余额。显式启动基线重置只重设时间衰减基线，不重建资产。

## 商品与场景

[shop_settings.py](../shop_settings.py) 为 [HTTP care/shop](../../routes/desktop_pet.py)、[character_shop 工具](../../tools/handlers/character_shop.py)及[场景 CarePort](../../scene/adapters/care.py)提供同一个角色包商品写入边界，授权仍归各入口。角色资源定位后验证 pack ID、`character.json` 非符号链接/未越界、文件大小及结构，错误仅公开 `SHOP_ERROR_REASONS` 中的原因。

读取返回原文件字节 SHA-256 revision；编辑/创建/下架核对 revision，模块进程锁覆盖读改写。`_write` 在同目录唯一临时文件写入并 fsync，再比对当前原文，冲突返回 `shop_revision_conflict`，成功 `os.replace` 并清理临时文件。它能拒绝已经观测到的外部修改，但不是跨进程原子 CAS，也不是与运行库存联动的跨文件事务。

| 入口 | 保持的语义 |
| --- | --- |
| 编辑器 update/create | 名称/描述 40/120 字符，三基础效果严格校验；更新合并特殊效果键，保留不归编辑器管理的元数据。上架模式必须含 desktop_pet，可附 QQ。 |
| 带 operation_id 创建 | 派生稳定 custom ID；已存在时返回 already_created，即使重放 revision 已旧也不重复创建。无 operation_id 使用随机 ID。 |
| 下架 | 删除货架定义；桌宠后续规范化/投喂按当前货架接受物品。运行账户库存是独立存档，QQ 可使用库存保存的元数据，不应把删货架描述为全渠道清空资产。 |
| 场景 upsert | 同锁内按 ID/名称匹配，不要求调用方预读 revision；场景契约保留 60/200 字符名称/描述和部分 effects，保留原 QQ 上架、图片及额外键，并兼容 `shopItems/usableIn`。 |

[场景路由](../../routes/scene.py)明确处理授权、冲突和安全错误；[场景地图](../../scene/README.md#商品写入)说明调用侧验证。商品定义写成功不等于后续主会话事件记录、卡片确认或发送成功，工具侧分别报告，不能以通知失败抹掉已经提交的商品。

## 商品图片

[artwork.py](../artwork.py)在角色包 assets 边界读取 PNG/JPEG/WebP，失败使用类型默认图；URL 使用公开资源前缀。上传只接受本地 data URL：上限 4 MiB、单帧且不超过 1600 万像素，经 EXIF 转正、RGBA 和最长 768 像素缩放后生成 PNG，以内容哈希名写入 `assets/shop`，校验符号链接/越界并临时文件原子替换。

图片先写入，之后商品元数据仍可能发生 revision 冲突；两者不是同一原子事务。移除/更换商品图不会删除旧库存引用的资源。图片选择/资源写入归 Care，图卡签名/贴图归 [rendering/card_artwork.py](../../rendering/card_artwork.py)，发送归渠道。

## 验证入口

| 边界 | 测试 |
| --- | --- |
| 购买/投喂重放、失败重试、真实 QQ 结果 | [test_care_inventory_transactions](../../../tests/test_care_inventory_transactions.py) |
| 会话/成员/账户分离、并发最后一件物品、损坏/迁移/锚点 | [test_care_conversation_ownership](../../../tests/test_care_conversation_ownership.py)、[test_care_owner_binding](../../../tests/test_care_owner_binding.py) |
| 商品 CRUD、revision、场景与编辑器交错、外部修改/替换失败清理 | [test_care_shop_settings](../../../tests/test_care_shop_settings.py)、[test_scene_shop_write](../../../tests/test_scene_shop_write.py) |
| 图像格式、预算、路径、跨渠道库存图 | [test_shop_artwork](../../../tests/test_shop_artwork.py) |
| 商品工具授权、幂等、提交后事件/确认失败 | [test_service_character_shop](../../../tests/test_service_character_shop.py) |
