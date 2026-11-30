# 材料读取、登记与交付适配

本专题说明 tools 怎样接入既有材料与渠道服务。附件、生成物、引用及生命周期由 [materials](../../materials/README.md) 持有，实际发送、去重和送达回执由当前渠道持有；handler 不创建第二份台账。装配入口是 [build_builtin_tool_handlers](../assembly.py)，公开参数以 [definitions](../definitions/) 的 ToolSpec 为准。

<a id="reading"></a>
## 附件、图片和文件读取

[attachments.py](../handlers/attachments.py) 把 inspect、图片加载、section 读取、清焦点、重试和远程获取分别交给附件、图像解析与 ingest 服务。`InspectAttachmentToolHandler` 遇本轮绑定信息或 QQ 群的 latest 时，只查当轮绑定附件；没有符合 kind 的附件就明确失败，不落到共享工作台历史 latest。all 与精确 handle 仍可明确读取历史材料。附件元数据/摘要不是看过图片；`LoadMaterialToolHandler` 才把解析后的像素交给模型。

`ReadAttachmentSectionToolHandler` 的签名 cursor 固定用户/会话、目标、section、kind、偏移和指纹；首屏别名会替换为实际附件身份。优先调用材料服务 `read_section_page`，保留来源不可用与变化错误；兼容注入服务的 read_section 结果也先校验指纹再切页。window_done 与 complete/source_truncated 分开：预览窗口读完不代表原 section 全文读完，须缩小页、行或 sheet 范围。

[generated_media.py](../handlers/generated_media.py) 的 `InspectGeneratedFileToolHandler` 读取已生成物，不发送、修改或删除；续读重新核验同一目标、磁盘存在性和来源指纹，拒绝变化或消失的正文。`InspectMediaInfoToolHandler` 只查真实媒体规格，不产生像素观察、转码或新文件。

[workspace.py](../handlers/workspace.py) 将 list/read 委托原 WorkspaceFileService，读取的是 workspace URI 下材料，不是项目源码服务。正文与目录都保留完整条目/行的分页和可执行 continuation。`RegisterWorkspaceItemsToolHandler` 解析文件集合后，以 URI、size、mtime 指纹绑定续页；逐项调用 ingest 登记，输出每项 registration/attachment 状态、失败与 handle，集合变化拒绝旧页。receipt 页预算与 max_files 的解析截断分别报告，登记不自动交付。

清理也区分对象：`ClearAttachmentFocusToolHandler` 管用户附件焦点，`ManageGeneratedFileToolHandler` 管生成物 archive/delete/purge，具体生命周期沿材料服务；全工作台清理需分别覆盖两者。目标列表共用 [normalize_file_targets](../../materials/references/targets.py)，handler 自身预算不扩大公开 schema。

<a id="registration"></a>
## 本地文件登记与位置固定

[file_registration.py](../handlers/file_registration.py) 共用 `_registration_location`、`admit_file_registration`、`register_file`。位置由 [project_location.py](../handlers/project_location.py) 解析：显式 cwd/绝对路径与 TaskExecutionScope 优先；否则读取当前会话/Agent 项目选择，无选择回 Agent 原始绑定目录或执行根，不用提示中的旧 working_directory 覆盖 select/close。未配置项目服务的旧入口才保留原上下文回退。位置不是权限，仍经原 project_scope、output_directory 和安全目标校验。

带 path 的 send/register 在 managed Job 准入时保存绝对 cwd 与相对 path，避免排队后选择改变登记另一同名文件。准入不登记、不发送；执行时 `register_file` 再核同一目录授权与文件安全，原样复制登记并返回 handle、size 与 SHA-256。句柄调用不改写、不要求项目，不把人类发送塞入登记流程。失败只报稳定原因，不暴露异常正文或宿主路径。

`SendFileToolHandler` 与 `ManageGeneratedFileToolHandler` 共用上述准入；register 只登记。path 不和 target/targets/generated_id/file_id 混用。句柄边界由 `_file_target` 按 target、generated_id、file_id 选首个非 None 值，批量入口优先 targets；保留显式空值和原 latest 回退，不重新解释已知 handle。

<a id="delivery"></a>
## 文件与表情交付

`SendFileToolHandler.execute` 可先登记显式 path，再调用 generated_file_service.send_file 准备当前作用域的 file refs；仅成功项产生 `file_ready(send_to_user=True)`。工具结果证明交付准备或入队，不证明客户端已收到。后续 transport 的 sent/delivered/failed/unknown 才是交付事实。桌宠 delivery_action 只在 desktop_pet 加入事件，用 handle 和内容路由交接，不带宿主路径；QQ 不使用桌面打开/定位动作。

`SendStickerToolHandler` 从 [StickerAssetService](../../characters/stickers.py) 解析现有静态表情，再发相应交付事件；不把缺失表情伪装成生成图片。跨 Agent 分享资源和交给人类是不同动作，普通文字提到句柄不会自动发送。

<a id="cards"></a>
## 图卡制作与自动入队

[text_cards.py](../handlers/text_cards.py) 的 `RenderCardToolHandler` 验证文字、当前 profile/session 与可选图片句柄，调用 text_cards 的布局/绘制，不让模型反馈承担制作。身份键包含作用域、角色、当轮来源/调用、内容、作者、renderer 指纹及图片来源；锁内复用同一生成物，临时 PNG 保存后 replace，再登记，处理并发登记竞争。取消、缺图、字体/写盘或登记失败不报成功入队。

真实生成物登记后以 `generated_file_ready(send_to_user=True)` 自动加入当前客户端队列，pending 不等于送达；无需再次 send_file。原图像、正文与引用仍归生成物服务。QQ 图卡非 ok（包括 unknown）后的文字回退与通用媒体“明确未执行才允许同动作路径重试”不是同一机制，具体见 [QQ 交付](../../channels/qq/docs/delivery.md)。

<a id="qq"></a>
## QQ 音乐、音频与 OneBot

[music.py](../handlers/music.py) 的 `SendMusicCardToolHandler`、`SendAudioToolHandler` 通过请求作用域 delivery_port 实际发送，返回渠道原回执；未绑定端口或非 QQ 明确不可用。卡片失败仍是卡片失败，不自动换成语音或普通文件。音频可用公开直链或当前作用域材料，文件须确为音频；准备与转码/发送由原服务负责，不把引用任意宿主路径当许可。状态事件与 CapabilityResult 保留真实原因，不能从反馈文字猜成功。

[qq_onebot.py](../handlers/qq_onebot.py) 校验 QQ 模式、JSON 参数大小与模型动作契约，将动作、参数和 message_selector 交渠道端口；目标与真实传输由 [QQ OneBot](../../channels/qq/docs/onebot.md) 核验。失败返回错误 CapabilityResult 和 trace_receipt，不另发进度消息。成功且用户可见的动作才产生 visible receipt；当前会话已发送文字只保留宿主记账，不重复放进模型正文。finish_turn 沿共同 `bind_result_followup`，受理/读取类动作不冒充已向用户交付。

<a id="validation"></a>
## 修改与验证

- 附件来源与分页：`tests.test_desktop_current_attachments`、`tests.test_attachment_section_paging`、`tests.test_attachment_retry_ownership`；改变材料读取需连同 [材料地图](../../materials/README.md) 的来源校验测试核对。
- 登记与交付：`tests.test_workspace_artifact_handoff`、`tests.test_subagent_artifact_delivery` 验真实文件可读、跨作用域拒绝及重试去重；`tests.test_project_default_cwd` 的 path_registration_and_send 用例核 queued 准入零副作用与原位置固定，handle 用例核不改写。
- 图卡：`tests.test_text_cards` 核真实 PNG、完整正文、pending、重复/并发身份、图片作用域、取消/字体/写盘失败及流式/最终去重；制作完成不替代实际 transport 验收。
- QQ：`tests.test_qq_music_share`、`tests.test_tool_result_status_facts` 及 [QQ 地图](../../channels/qq/README.md) 的交付/OneBot 测试。静态文档检查仅验证引用，不代表运行发送或真实设备验收已完成。
