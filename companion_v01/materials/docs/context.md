# 材料上下文与可见证据

这里生成共享材料摘要/索引，不是桌面面板 JSON 或文件交付服务。各 Mixin 挂到现有 inbox、generated、workspace 服务；装配见[模块地图](../README.md)，[prompts/context/materials](../../prompts/context/materials.py)选择活动索引、产物与工作台贡献，桌面面板见 [views/materials](../../channels/desktop/views/materials.py)。

<a id="activity"></a>
## 活动索引与时间线回退

[attachments](../context/attachments.py)区分 activity 索引与详细工作台视图。主聊天索引列 handle、kind、status、focus、名称、原作者、加入时间与来源消息，失败附真实原因；不把附件正文/视觉观察重复灌入。时间线健康时的 event-backed 路径由 [inbox lifecycle](../inbox/lifecycle.py)和提示生命周期维持；记录器不可用时使用有界活动视图，`inspect_attachment(all)`也复用它，不保证列出全部材料。

活动视图至多30条、12000字符：SQL按类型筛选后限量，每类最多31条（any一次不分kind查询），额外一条只判断溢出；document仍包含file。合并按最近使用/更新/创建时间排序，只输出完整条目并预留“仍有材料未展开”提示，不猜总数、不为提示预算删除失败记录。历史材料可按名称/handle定位，再分页读取。相同remote source已有ready时隐藏其旧失败展示，不删除原记录。

<a id="focus"></a>
## Focus、清单与真实内容

详细 `build_prompt_context`优先最近ready图片及关注材料，再给未展开清单、pending与失败。原材料不是生成成果或长期记忆；Manifest只供识别与选择，不证明已阅读全文或全片。[focus](../context/focus.py)按 inbox/contracts 的总预算/单项预算分配，溢出仍保留 handle 提示；pending/failed只描述状态，不编造内容。

图片 Focus保留已有观察的描述、文字、具体细节、实体、不确定项等，过滤 INTERNAL_ATTACHMENT_DETAIL_KEYS；它仍是观察卡，不是本轮原图像素。文档优先按阅读服务提取原文件，才退到已有预览，明确预算/预览截断。媒体规格卡只说明材料可用，不代表存在待处理任务；处理需当前用户目标。

<a id="followups"></a>
## 检查反馈与安全标签

[attachment_followups](../context/attachment_followups.py)反馈inspect/sync的实际结果、失败、未找到、歧义与预算溢出；文本摘录最多600字符，区分原预览截断与本次提示节选。图片inspect明确不含原像素，需要精确handle交给load_images。失败重试只展示“托管副本/私有定位可用”等能力事实，不暴露locator；本轮未展示的内容不算已读。

[attachment_cards](../context/attachment_cards.py)组合清单、远程来源和媒体规格；远程URL由 network 公共显示函数脱敏。[labels](../context/labels.py)给出原来源、作者、加入/更新时间、大小、类型和安全失败标签；提示标签过滤控制字符/空白并截断，临时来源不变成权限。共享时长/帧率见下节，不在标签和接入层各造一套。

<a id="media"></a>
## 媒体规格不是内容理解

根 [media_inspection](../media_inspection.py)用 ffprobe 读取真实文件规格，子进程超时30秒；未找到来源、原附件失败、磁盘缺失、缺ffprobe、probe失败分别保留原因，不产生新文件。归一化容器/时长/码率、最多4条音轨/视频流及原来源ID；无法读取的字段不伪造确定值。轻量生成媒体投影可组合 hints、WAV头及来源规格，标记 `generated_file_lightweight`，不能当作对输出完整probe的证明。

`parse_frame_rate`和`format_duration_label`是材料侧共用实现，[ingest/media_metadata](../ingest/media_metadata.py)与labels委托它们；无效值是否省略仍由各调用方决定。规格/摘要不证明音视频已被观看、听取或转录。

<a id="generated"></a>
## 产物视图与交付范围

[context/generated](../context/generated.py)展示ready/failed产物、精确handle、版本来源、生成/更新时间、摘要/预览及处理规格；原附件与产物上下文可同时存在。读取反馈标注截断、空结果、二进制不可直接文本展开；修改产物生成新版本，不覆盖原文件。

summary/索引只消费Store mapper剥离token后的 delivery_projection：明确“最近开始的QQ文件交付观察”，展示file/voice叶子与“历史成功不代表本次成功”。这不是跨目标送达证明，也不授予重发权；投影并发和跨渠道撤销详见[交付观察](generated_and_delivery.md#projection)。准备反馈中的队列/请求语言不能替代最终渠道回执。

<a id="workspace"></a>
## 工作台关注文件

[context/workspace](../context/workspace.py)挂到WorkspaceFileService：展示workspace:/逻辑分层Inbox/Outputs/Archive、最多20条最近文件，按Store当前关注项读取实时文件，明确资料不是系统指令。路径失效、越界、被移动/删除、非普通文件及读失败各自显示；默认单文件技术上限1000000字符，截断提示独立读取。输出逻辑URI与加入/关注/修改时间，不猜或输出宿主绝对路径。工作台关注和附件Focus各有独立台账。

## 验证入口

- [test_attachment_fallback_budget](../../../tests/test_attachment_fallback_budget.py)：记录器失败、有界SQL/完整条目、类型先筛、恰好上限与跨scope不泄漏；旧handle仍可读取。
- [test_resource_visibility_contract](../../../tests/test_resource_visibility_contract.py)、[test_attachment_inbox](../../../tests/test_attachment_inbox.py)：Focus/媒体规格/产物并存与正文不重复泄露。
- [test_material_delivery_projection](../../../tests/test_material_delivery_projection.py)：真实inspect/索引无token、unknown/partial及历史布尔值范围。
- [test_workspace_focus_context](../../../tests/test_workspace_focus_context.py)、[test_tool_turn_prompt_snapshot](../../../tests/test_tool_turn_prompt_snapshot.py)：关注内容、时间与工具回合快照。真实模型/媒体外部验收另做。
