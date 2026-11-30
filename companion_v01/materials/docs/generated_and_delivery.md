# 产物登记、交付观察与清理

[模块地图](../README.md)说明材料接入与共享服务装配；[引用解析](references.md)负责按身份定位字节，[模型视图](context.md)负责展示，具体制作/转换仍由插件或领域服务完成。

<a id="owner"></a>
## 服务与状态归属

[GeneratedFileService](../generated/service.py)组合 registration、storage、references、reading、management、delivery_preparation、context 和 media_inspection，持有同一 Store、附件服务、输出根/历史根、工作目录及存储就绪回调。[engine_services/materials](../../engine_services/materials.py)负责创建与复用，不建立第二套台账。文件路径分配归材料服务，句柄分配与 JSON 原子读写归 [Store](../../store/generated_files.py)。

<a id="allocation"></a>
## 独占路径与原样登记

[storage](../generated/storage.py)先校验日期目录仍在托管根内，再用 `tempfile.mkdtemp` 原子创建独占子目录；同标题、同秒、跨服务/进程共享输出根也不共用最终文件。最终文件保持不存在，供独占写入或临时文件替换；失败可能留下空目录，但不因此出现可见产物记录，失败清理只针对本次拥有的路径。读取旧记录仍按原相对路径在当前根及历史根定位并校验越界。

[registration](../generated/registration.py)的 `allocate_output_path`按 [contracts](../generated/contracts.py)格式集合或显式开启的通用扩展名正则分配。`register_workspace_artifact`要求来源严格位于授权 root、解析后与原路径一致、普通非空文件；原样复制到 `xb`目标，流式计算 SHA-256，默认上限 256 MiB，并比较打开前后/路径当前的 dev、ino、size、mtime 指纹。超限、源变化或登记失败删除本次已创建副本，不修改原文件。

`register_generated_artifact`要求托管路径、存在的非空文件、允许的格式和后缀一致；只登记已有字节，不生成文件、不发送。`send_to_user`只决定初始 delivery_status 为 pending 或 not_requested。Store 在已有 `_attachment_inbox_write_lock`内先 `BEGIN IMMEDIATE`取得 SQLite 写入权，再读当前 profile/session 的 sequence 并插入，跨 Store 实例/进程也不会同时分配同一个 gen 号；Python 锁本身不跨进程。显式冲突回滚，不同作用域的序号独立。

<a id="lineage"></a>
## 来源与版本

`revision_of`必须解析为当前作用域内 ready、非空、托管路径的精确产物；新记录保存父 ID、递增 version_no，并合并父 ID 与已有 source_ids，不覆盖旧版本。普通登记接收宿主传来的 source_ids；[插件产物宿主](../../plugins/host_services/artifacts.py)先校验 source_handles 的有界不透明句柄、资源读取权限和当前 profile/session 精确解析结果，再转换真实 source_id。不能把 registration 中的列表复制误当成全部来源授权检查。插件 outbox 无 lineage 字段的历史记录按空来源兼容，篡改交接来源或跨用户/会话引用失败。

<a id="prepare"></a>
## 准备与真实发送

[delivery_preparation](../delivery_preparation.py)的 `send_file`在当前身份解析附件/产物，以 `(source_type, source_id)`去重；返回 files、unresolved、missing_on_disk、ambiguous_targets，允许部分定位成功。`send_to_user=True`是交付意图，既不上传也不证明客户端收到。重复准备和只读引用不重置既有交付观察。歧义不任选第一项，路径不是 handle；已有路径走工具的登记入口。

真正的发送、目标身份、模式、去重和重试归 [QQ delivery/messages](../../channels/qq/delivery/messages.py)或[桌面 delivery](../../channels/desktop/docs/transport_and_delivery.md)。`mark_delivery_status`供实际渠道回写状态；材料返回的提示即使说“入队”，也不能代替渠道最终回执。

<a id="projection"></a>
## 最近交付观察，不是跨目标发送台账

[QQ material_projection](../../channels/qq/delivery/material_projection.py)只观察原消息 owner 决定的新尝试/明确拒绝边界，签发内部 token，再把真实回执的 sent/failed/unknown/partial/queued 等状态和 file/voice 分侧交给材料。重试权威仍在原渠道/Jobs 回执；投影不增加恢复队列、不触发发送。

Store 的 `content_card_json._delivery_projection`只保存一个当前观察与历史成功叶子布尔值，不保存跨目标、跨尝试列表。begin/project/update 用 `BEGIN IMMEDIATE`保护读改写：

- 新观察替换当前 token、分侧，初态 unknown，仅继承已有私有历史成功布尔值；旧裸 sent/partial 枚举不升级为真实成功叶子。
- 同 token 合并分侧，sent 不倒退，unknown 不被迟到 failed 降格；旧 token 不覆盖当前状态/分侧，迟到成功至多补历史成功布尔值。
- 正文替换剥离外部注入的保留键，并保留原私有观察；公开 mapper 剥离 token，仅输出无 token 的 delivery_projection 展示事实。
- 其它渠道或显式普通 delivery_status 写入撤销旧 QQ token/分侧，保留私有历史成功布尔值；旧 QQ 回执不能覆盖桌面 stored_for_display 等新范围。
- 历史无 token 回执不猜测当前尝试；begin 失败不借用旧 token。投影失败只记录安全异常类别，不改成功 ACK、不补发；重入可按原回执修复显示。

inspect/索引说明“最近开始的观察”和“历史成功不代表本次成功”，不据此授权重发。

<a id="cleanup"></a>
## 清理和失败事实

[generated/management](../generated/management.py)只管理产物：archive 隐藏；delete 删除托管字节并隐藏；purge 还清空摘要/内容卡、存储路径和大小。未知/不安全路径、非普通文件、删除异常保留记录；文件已不存在可继续收起。Store 更新未确认即失败，即使字节已删除也返回 `file_deleted`，不能声称全部完成。批量 managed/failures 分开，partial 不伪装 completed；不删除用户原始附件。

根 [management](../management.py)是附件/产物双列表的渠道门面，不直改各自台账。current/all 路由到两侧，类型化 handle 路由唯一 owner，latest 指附件；普通标题由各侧现有匹配处理。`delete_storage=False`对产物 archive，True 对产物 purge，附件交给 clear_focus/finish_cleanup。返回完整/部分/失败与原原因，记忆清理事件只记录实际结果；记录器失败不倒推撤销文件操作。附件 cleared 终态及后台不能复活的 Store 条件归 [inbox](../inbox/cleanup.py)与 [Store attachments](../../store/attachments.py)，原副本删除仍可重试。

## 验证入口

- [test_generated_allocation_boundaries](../../../tests/test_generated_allocation_boundaries.py)：跨 Store 并发号唯一、MAX 查询已在事务内、冲突回滚和独立作用域。
- [test_plugin_managed_artifacts](../../../tests/test_plugin_managed_artifacts.py)、[test_plugin_artifact_lineage](../../../tests/test_plugin_artifact_lineage.py)：并发路径、失败清理、来源权限/版本与历史 outbox。
- [test_material_delivery_projection](../../../tests/test_material_delivery_projection.py)：真实 sender、迟到 token、分侧、正文竞争、跨渠道覆盖及失败修复不重发。
- [test_generated_file_delivery_boundaries](../../../tests/test_generated_file_delivery_boundaries.py)：缺文件、管理写库失败、部分成功和安全重试。真实 QQ/桌面交付另外验收。
