# 材料引用、原图与传输

[模块地图](../README.md)说明材料 owner；引用解析供执行暂存、插件、模型输入和渠道交付复用，不扩大原身份权限。[生成登记与交付](generated_and_delivery.md)和[模型上下文](context.md)各自保留状态。

<a id="scope"></a>
## 账户、会话与文件引用

[references/files](../references/files.py)按 profile_user_id/session_id 查询附件或产物，提供真实来源 ID、类型与宿主文件路径。[private_asset_scope](../../conversation/private/scope.py)在服务准入/Store 读取时，只对当前可信共享私聊策略、同一 Store 和匹配的原坐标映射规范账户，使后台任务携带规范身份而不是依赖线程局部状态；客户端交付身份和 URL 鉴权仍归宿主。群记忆镜像只复制对话文本，不授权私人文件。

`resolve_generated_artifact`只接受精确 ID/handle，必须 ready、文件非空且在托管根；一般发送/媒体查询另有 latest、名称与歧义逻辑，不能替代这个严格版本来源契约。发送 latest 比较 ready 附件/产物时间；latest_generated/latest_attachment 明确选侧，类型化 handle 不跨侧猜测。同名歧义与磁盘缺失分别反馈，媒体来源失败保留原失败原因，不能一概改成“文件不存在”。

`resolve_input_resource`是只读定位，返回 host-only absolute_path 供 [execution resources](../../execution/docs/resources.md)复制；模型只接收来源标识。解析或 lineage 验证不改 delivery_status。插件另核对传入句柄与解析句柄一致，详见[来源链](generated_and_delivery.md#lineage)。

<a id="targets"></a>
## 列表与种类规范化

[targets](../references/targets.py)只做逗号/中文逗号/顿号分隔、按原顺序去重和数量截断；先与已输出项比较，再把文本截为120字符，最后切片。SendFile/ManageGenerated/ClearAttachmentFocus handler 传 limit=20，产物管理服务传50；别名优先级、目标选择/权限/收件箱其它分隔规则留在调用方。

根 [kinds](../kinds.py)提供唯一材料别名表，但每个入口明确 allowed/fallback；`record→audio`只在存储接入别名表成立。材料工具、文档分段、工作台（含 video）和存储各有词表，未知值不统一硬套成同一类。

<a id="images"></a>
## 图片证据与模型输入

[images](../references/images.py)的 `verified_file_image_media_type`用于已授权、已物化文件的真实图片判定：先嗅探 JPEG/PNG/GIF/WebP 签名，不认识则仍是普通文件；候选图片由 Pillow verify，再重新打开并 load 首帧，限制 40×1024×1024 像素且把解压炸弹警告变成错误。损坏/超限返回 image_content_invalid/image_pixel_limit，不按扩展名或声明 MIME 升级。

[ingest/processing](../ingest/processing.py)只在原 kind=file/document 的物化阶段调用这个完整验证，把 byte-verified kind/MIME 和存储信息一起写回，保留原附件 ID、handle、消息/作者；未经请求的被动图不虚构视觉描述。此完整解码入口与后续原图引用不是同一个检查：`SessionImageMaterialResolver`、`AttachmentImagesMixin`定位已登记图片、限制大小，读取后嗅探签名修正 MIME；它们不重新执行 Pillow verify，未知签名仍可能沿已有声明类型处理，不能文档化成“每次加载都全量解码验证”。

`SessionImageMaterialResolver`支持当前作用域附件及严格 gen 引用，去重 `(source_type, source_id)`；最多5张，未找到/超额/不可读独立列 unresolved，允许 partial。`build_model_image_inputs`把实际读取字节经[体积归一化](#normalize)形成 data_url；safe_dict 不暴露宿主路径。GIF 的模型格式适配/首帧处理归 [model_runtime](../../model_runtime/README.md)。

[attachment_images](../references/attachment_images.py)为当轮精确附件 IDs 构建原图输入，默认等物化8秒、等待上限30秒；file/document pending 且尚无存储路径时先等完成，避免按初始 MIME 误判。已物化图片不必等后台视觉描述完成；计数/字节预算与 skipped 原因分别保留，不能把摘要当像素。

<a id="normalize"></a>
## 体积归一化与失真账本

[image_normalize](../references/image_normalize.py)是两条原图路径共用的唯一体积策略：`optimize_image`返回模型可用字节加 `losses()` 失真账本，`optimize_set`在单轮请求体预算内处理整组，`image_load_notice`把送入张数、图片 ID、每项损失与未送入原因写成一句模型可读提示。调用方只用 `limits_from_config` 取限额，不各自写死阈值。

- 决策顺序：零工作量直通 → EXIF 摆正 → 可选长边上限（默认关闭）→ 一次高质量编码并评估真实收益 → 质量梯度 → 必要时降分辨率（下限 512）→ 明确失败原因。`detail="original"`（load_images 精细通道）只守硬上限、忽略软目标，保留最高保真以便回看小字。
- 默认单图硬上限 8 MiB、软目标 2 MiB、输入 30 MiB、请求体 24 MiB（预留 4 MiB）、像素 40 MP，均由 `VISION_*` 配置键提供。请求体超预算时先按份额收紧最大项、从原字节重算，最后才丢弃并记 `image_total_size_limit`；`total_bytes` 始终是优化后原始字节数，不是 base64 长度。
- 超过上限的 GIF 在这里取首帧转静态图并记 `gif_flattened`；未超限的 GIF 原样透传，动画首帧与“未提供动画过程”的提示仍归 model_runtime。把超限 GIF 直接透传会让下游替换成不可用提示，等于花预算却看不到图。
- 大于 8 MP 的画布不逐档走质量梯度：编码一次后按目标体积估算所需分辨率并一步跳到该尺寸，记录 `resize:` 步骤。分辨率仍是最后让步的项，不会因为“怕大”默认缩到固定长边。
- 签名合法但解码失败时按原字节转发并标记 `decode_verified=False`——Pillow 读不出不等于 provider 读不出，不能因此挡掉可用的图。

<a id="provenance"></a>
## 原图作者和请求者分离

[image_sources](../references/image_sources.py)只保留原 source_sender_id、source_sender_label、source_message_id，长度各120/80/120，过滤控制字符、拒绝 bool/非标量；附件来源从原 detail 与 source_message_id 取值。load_images 请求者或当前 Agent 不覆盖原作者。ResolvedImageMaterial、原生输入、工具轨迹与模型输入共用这份安全元数据。

<a id="transfer"></a>
## 文件流完整性

[ArtifactBroker](../references/transfer.py)由宿主按 instance_id/data_root 创建并复用，验证允许的规范/历史 handle、attachment/generated kind、实例根内真实非空普通文件，以及记录声明大小与 stat 一致。SHA-256 缓存按路径/size/mtime_ns，在实例锁内读写；这是文件完整性检查，不替代账户/会话权限。`ArtifactRecord.transfer_headers`给出 no-store、实例、size、MIME、SHA。

前端 [artifact-blob](../../../desktop_pet_next/src/artifact-blob.js)在发布预览 URL 前核对原实例与实际流字节；控制中心与工作台共用 reader，鉴权、端点/作用域、MIME 及8/24 MiB预算由各调用方保留。工作台还核对传输size/MIME与元数据一致，不扩大SVG/HTML展示。Rust [downloads](../../../desktop_pet_next/src-tauri/src/workspace_files/downloads.rs)独立验收同一协议。HTTP成功不等于内容验收，更不等于文件发送给用户。

## 验证入口

- [test_qq_rich_materials](../../../tests/test_qq_rich_materials.py)：普通文件真实图片提升/原身份不变，伪MIME、损坏图片、像素超限与被动观察。
- [test_image_normalize](../../../tests/test_image_normalize.py)：直通、EXIF、透明通道、收益门槛、预算收紧与丢弃顺序、GIF 首帧、大画布跳档、notice 与实际送入一致。
- [test_qq_vision_followup_notice](../../../tests/test_qq_vision_followup_notice.py)：延迟识图补轮与原图轮携带同一份体积/缺失提示。
- [test_desktop_current_attachments](../../../tests/test_desktop_current_attachments.py)、[test_resource_visibility_contract](../../../tests/test_resource_visibility_contract.py)：精确当轮输入和摘要/原图边界。
- [test_plugin_artifact_lineage](../../../tests/test_plugin_artifact_lineage.py)：跨账户/会话拒绝及资源权限。
- `node --test desktop_pet_next/scripts/artifact-blob.test.mjs`；前端目录 `npm run workbench:test`、`npm run smoke:desktop-conversation-auth`、`npm run smoke:workbench-live`核对流取消、401与真实URL生命周期；真实客户端/上传单独验收。
