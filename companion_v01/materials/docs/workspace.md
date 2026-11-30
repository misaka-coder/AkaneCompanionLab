# 工作区路径、目录与关注

[模块地图](../README.md)说明材料服务创建与来源；[读取专题](reading.md)说明内容分页。这里的工作区是材料存储与 workspace: URI 边界，不是[开发项目](../../project_workspaces/README.md)选择、Shell cwd 或源码读写服务。

## 服务与状态

[WorkspaceFileService](../workspace/service.py)在 `MaterialServiceFactoryMixin._get_workspace_file_service` 中创建/复用，组合 paths、traversal、listing/listing_paging、targets、reading、focus 和 context 方法，持有现有 Store、已解析 root_dir、max_read_bytes 与唯一 `_read_cache`。启动和懒创建复用同一[宿主接线](../../engine_services/materials.py)，不另建数据库或后台池。

配置根优先，空配置由 `default_workspace_root` 选择存在的 Desktop，否则 home 下的 Akane Workspace；初始化 `ensure_layout` 保留 [contracts](../workspace/contracts.py) 的层目录。文件字节和目录归工作区，关注/状态按 profile_user_id/session_id/URI 存于 Store；已登记附件和生成物仍有各自独立台账。快照缓存和文档解析过程不拥有材料生命周期。

## 路径授权与目标解析

[paths](../workspace/paths.py)集中 `resolve_uri/to_uri/ensure_layout`：

- 接受 workspace: 或根内相对路径，统一分隔符；拒绝直接绝对路径、UNC 与 `..` 穿越。解析后必须 relative_to 已配置根，符号链接逃出根同样拒绝。输出模型可用 URI，不用用户提供的宿主路径做授权凭据。
- 初始化拒绝已有非目录根/层或已改变成链接的位置；`to_uri` 每次重新 resolve 并检查根内性，不能因为之前列过就绕过本次检查。
- [targets](../workspace/targets.py)的 `resolve_file_targets` 只定位现有文件，不读取正文；按 URI 去重保留请求顺序。目录递归深度为64，非递归为1，max_files 规范化到1–5000（默认500），返回 resolved_files、逐目标结果和 truncated；缺失/拒绝/不支持不补成成功。
- [contracts](../workspace/contracts.py)的 WorkspaceResolvedFile 保存已解析 path/URI；WorkspacePathError、WorkspaceReaderUnavailable、WorkspaceReadLimitExceeded 分别表达路径、parser及读取预算失败。`resolve_file_uri` 仅给当前仍存在的文件。

注册材料由既有 ingest/reference 链承接这些授权目标；路径能列出或读取不代表已经登记 handle、复制、发送、交付或获得其他账户访问权。

## 目录遍历与分页

[traversal](../workspace/traversal.py)在根内遍历：子项 resolve 后先校验，目录符号链接不递归，最终按深度与 URI 排序。`capability_inventory` 是实时有界存在性探测，默认最多扫描1024文件（上限10000）或三类皆已找到即停；has_document/media/image 和 truncated 不是全树文件计数或完整性保证。此轻量探测使用 scandir 元数据，每个父目录重新 resolve 校验根内性，普通子文件不逐个重复 realpath；符号链接跳过，Windows reparse/junction 仍逐项 resolve 校验边界。无跨请求存在性缓存，不把探测结果当作后续读取授权。

[listing](../workspace/listing.py)形成目录项、状态和最近文件索引；[listing_paging](../workspace/listing_paging.py)按完整条目分页：

- 游标绑定 `list_material_directory` 的 owner/session，保存 paths、depth、max_entries、下一条索引；depth 0–8、max_entries 1–50000。续页重走当前文件系统，不是冻结目录快照，也没有内容页的字节指纹保证。
- 每条展示行完整交付，单条超过页预算也不会截半。首屏包括逐目标失败；后续页在本次重列结果上继续索引，目录变化可影响边界，不能保证跨页冻结无重无漏。
- `complete` 表示当前有界列表分页走完；`truncated` 独立保留原目录扫描/条数限制。complete 与 total_entries 不能解释为全树已完整枚举；需要按当前参数/目录实际重查。
- 文件正文使用[reading.md 的工作区快照](reading.md#工作区来源快照)而非目录页协议。读取页可完整行分页、跨文件顺序和 stale_cursor/source_missing；目录条目游标不能替代内容游标。

## 关注与上下文

[focus](../workspace/focus.py)仅处理 add/set/remove 并将规范化 URI 写入 Store；[context/workspace](../context/workspace.py)按当前 scope 投影工作区位置、关注文件和时间，不由关注状态授予额外路径权限。

`set` 明确空目标或已存在空目录可清空关注；全部目标解析失败时保留原状态，不以失败替换清空。`remove` 对已删除文件/目录还可从已有状态匹配同 URI/子前缀，移除残留关注。操作返回 affected、逐目标结果和最终 focused；这不是删除原文件、清理附件或归档生成物。

## 验证入口

- [test_workspace_files](../../../tests/test_workspace_files.py)：URI、层目录、越界路径、列表/注册/读取入口。
- [test_workspace_paged_reading](../../../tests/test_workspace_paged_reading.py)：目录完整条目页、跨会话游标拒绝、与正文分页不同的结果语义。
- [test_workspace_focus_context](../../../tests/test_workspace_focus_context.py)：关注替换失败保留、清空与删除后移除、模型视图范围。
- [test_workspace_read_snapshots](../../../tests/test_workspace_read_snapshots.py)：身份/预算隔离与来源变化；设备文件系统权限、外部调用与真实渠道交付需按对应 owner 验收。
