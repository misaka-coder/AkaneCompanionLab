# 材料台账、句柄并发与交付展示

返回[Store 地图](../README.md)。[attachments.py](../attachments.py) 与 [generated_files.py](../generated_files.py) 保存元数据、状态和句柄；创建/删除字节、内容处理、交付准备由[材料服务](../../materials/README.md)执行，实际发送归渠道。台账 ready 或登记成功不证明文件已发送。

## Attachments

`attachment_inbox_items` 保存公开附件记录；`attachment_inbox_private_sources` 单独存来源定位、有效期与尝试事实。`private_asset_scope` 接受上层可信私人作用域，不在 Store 重做主人/群授权。来源秘密不进入公开状态 DTO，不能用于日志和快照。

`add_attachment_inbox_item` 在实例的 `_attachment_inbox_write_lock` 内分配 kind 前缀句柄；自动句柄遇到确认为句柄唯一冲突的 `IntegrityError` 时递增重试，最多 8 次，耗尽真实失败。显式句柄只尝试一次；其他冲突直接抛出。该路径不是产物的“读 MAX 前 BEGIN IMMEDIATE”机制，也不能把本地锁称为跨进程锁。

`cleared` 是同一个附件 ID 的终态。通用更新和 ready/focus SQL 在写入条件中排除 cleared；迟到观察、失败或元数据更新返回 `None`，不复活旧 ID、不重排其他焦点。重新导入创建新 ID。焦点与文件内容生命周期由材料服务协调，后台完成回调必须继续尊重该终态。

`clear_stale_qq_media_cache` 用 `BEGIN IMMEDIATE` 同事务选出并标记过期、未关注的 QQ 群图片/语音，并移除私有重试来源；按创建/最后实际使用时间计时，刷新元数据或重排焦点不续期。筛选不含处理中材料，私聊/上传/文档不在此清理范围；此方法返回清理台账，不删除文件。初始化还清除已过期私有来源定位，来源过期与公开附件是否保留不是同一状态。

## Generated

`add_generated_file` 复用实例 `_attachment_inbox_write_lock`，并在读取 scope 内最大 sequence_no **之前**执行 `BEGIN IMMEDIATE`。自动分配 `gen_NNN`，显式句柄保留调用者值并解析编号。跨 Store/进程的编号竞争由 SQLite 写事务、唯一约束和 30 秒 busy timeout 处理；显式句柄或 generated_id 冲突仍抛 `IntegrityError` 并回滚，不吞错或改写凭据。

产物保存格式/版本/来源与公开内容卡；`content_card_json` 的 `_delivery_projection` 是私有有界展示观察，不是发送/重试台账：

- begin 在 `BEGIN IMMEDIATE` 中更换 token/channel/delivery_mode，清空当前 leaves，将状态置 unknown；只继承既有私有观察的历史成功布尔值。
- `project_generated_delivery` 在事务内按 token 比较。当前 token 合并分侧结果；已 sent 叶子不倒退，unknown 不被晚到 failed 缩成确定失败。旧 token 可补真实历史成功布尔值，不覆盖当前状态或 leaves。
- 没有观察身份时不猜“最近一次”；裸历史 `delivery_status=sent/partial` 不是成功证据，不自动升级 has_observed_success。
- 普通内容卡更新在事务中保留私有观察；调用者不能通过公开卡注入保留键。无 token 的普通 delivery_status 写入退掉当前 token/leaves，只保留已有历史成功，不凭枚举制造成功历史。
- mapper 从内容卡剥离私有键，展示只返回无 token 的 channel/mode/历史布尔值/leaves。真正重发依据仍由 QQ/Jobs 的发送回执决定。

修改投影应同时核对材料投递准备、inspect/索引展示及渠道真实回执。`reset` 不清产物；隐藏/删除/清空内容卡和删除字节的差异由材料服务负责。

## 验证入口

- `tests.test_generated_allocation_boundaries`：多个 Store 并发分配、MAX 读取时已持有事务、显式句柄/ID 冲突回滚、scope 独立编号。
- `tests.test_material_delivery_projection`：token CAS、迟到成功、同 token 叶子、并发内容更新、防注入、裸旧枚举不当作成功。
- `tests.test_attachment_inbox`、`tests.test_generated_files`：编号、格式、版本和记录往返。
- `tests.test_vision_inbox_completion`：真实后台成功/失败遇到清理（含删除原文件）保持 cleared，其他附件焦点不变。
- `tests.test_qq_media_cache_cleanup`：期限边界、最近使用、关注、私聊/上传/文档保留、重复清理。
- `tests.test_workspace_files`、`tests.test_workspace_focus_context`：文件关注的服务交接。

这里只覆盖 Store 与相应服务的隔离用例；真实文件删除失败、QQ/桌宠交付、进程退出中的写入排空按实际改动另做验收。
