# 角色工坊：创建、编辑与测试角色包

适用范围：`desktop_pet_next` 的独立角色工坊窗口。这里说明创作流程；实现归属、并发边界与验证入口见[桌宠开发地图](../../desktop_pet_next/README.md)。命令行制作和校验见 [Creator Kit](../../desktop_pet_creator_kit/README.md)。

## 从哪里开始

1. 从桌宠快捷菜单或设置中的“角色工坊”入口打开窗口。
2. 在角色列表选择已有包，或使用“新建角色”“导入角色包”。工坊正在编辑的角色与桌宠正在使用的角色分别显示，选择编辑对象本身不会切换桌宠。
3. 在“角色设定”修改身份、人设与示例台词，点击保存，确认显示“已保存到角色包文件”。
4. 在“立绘管理”补齐默认服装、默认表情和需要的图片，再到“显示校准”调整窗口、立绘和气泡位置并保存。
5. 在“测试对话”检查人设表现；确认后使用“应用到桌宠”切换实际角色。

创建、导入、导出、读写角色包和应用角色需要真实 Tauri 原生环境。普通浏览器预览可用于界面检查，不能代替原生落盘或角色激活验收。

## 保存、草稿与试聊

- 普通保存先调用原生 `save_character_pack` 写入 `character.json`。文件保存失败时可以保留本地草稿，界面会分别说明文件保存失败与草稿结果；本地草稿不是已经写入角色包。
- 高级人设还可能来自包内 `persona.md`；当前读取不保证自动排除生成模板，发布和试聊前审核实际内容，参见[角色参考与资料库](../../companion_v01/characters/README.md#context-libraries)。
- 切换编辑对象前会尝试保留未保存草稿；本地草稿保存失败时保留当前编辑内容。文件保存完成期间产生的新编辑仍需再次保存。
- 测试对话和测试页的“应用到桌宠”在有人设待保存时要求文件保存成功，不把 localStorage 回退当成后端已读取新设定。
- 测试请求带选中角色的 `character_pack_id`、独立生成的 `workshop_test_*` session 与 profile，和正式桌宠会话分开。测试页可创建新的隔离测试会话；该操作不是删除已有后端记录。
- 测试页展示角色字段摘要、回复片段、表情和当前视觉信息，而非完整系统提示。试聊仍会请求真实后端；切换对象后的迟到结果不得更新新对象的界面，取消前端请求不代表后端副作用已撤销。
- 测试范围隔离不表示无持久化、无工具副作用或不向模型服务发送内容。`workshop_test` 标记不是后端沙箱保证；真实试聊前仍需核连接、模型与允许的动作。

上述边界由 [persona.js](../../desktop_pet_next/src/workshop/persona.js)、[test-chat.js](../../desktop_pet_next/src/workshop/test-chat.js) 和 [test-transport.js](../../desktop_pet_next/src/workshop/test-transport.js) 承接。

## 图片、校准与包交换

- 默认立绘目录为 `assets/characters/<outfit>/<emotion>.<png|jpg|jpeg|webp>`。列表中的就绪提示帮助定位缺少的名称、结构版本、默认服装/表情或资源；仍需在立绘页检查实际图片。
- 校准按当前角色与服装保存。预览、修改与保存时确认当前编辑对象，保存后再检查桌宠中的实际窗口和气泡效果。
- 导入选择 zip，当前工坊调用原生安装时使用 `overwrite: false`，同 ID 已存在时不覆盖旧包。
- 导出选中的工作区角色，原生端写入桌面导出位置，界面显示结果并尝试打开所在目录。公共包导出跳过 `_local` 私有目录；导出成功与打开目录成功分别报告。
- 普通 `research/`、原图或摘录文件不因名称自动排除导出。私有研究材料放在待分享角色包之外；发布前检查归档内容。未进入提示词不等于未进入导出包。
- 制作目录与运行实例配置的角色根目录可能不同。核对实际角色包后再同步，保留声音、服务与外观等已有配置，参见[角色模块地图](../../companion_v01/characters/README.md#profiles)。

包格式与命令行检查沿 [Creator Kit](../../desktop_pet_creator_kit/README.md) 的现行说明；原生导入/导出定位见[桌宠地图](../../desktop_pet_next/README.md#原生命令与角色文件)。

## 修改工坊时

- 先读[桌宠地图](../../desktop_pet_next/README.md#工作区与角色工坊)定位状态与真实 Tauri/后端交接；视觉规则见[工坊 UI 设计参考](workshop-ui-design.md)。按本次改动选择相应测试、构建与浏览器检查。
- 保存失败、慢请求、重复点击、切换角色、离开再进入页面，以及实际落盘/激活/多角色记忆隔离，需要对应分支验证。隔离 Node 测试或浏览器夹具不等于真实 WebView2、后端、声卡或外部抠图服务验收。

## 设计、研究与历史

- 当前 Markdown 资料库及人设读取见[角色模块地图](../../companion_v01/characters/README.md#context-libraries)；[结构化 lore 与提示提案](../plans/character_lore_prompt_v1.md)保留未确认整体实施的检索、预算和评估设计。
- [灵梦原作资料研究](reimu_source_research_v1.md)：来源获取与证据提取方案，不是未经来源核实的最终人设。
- [V1 产品设计原稿](../archive/character_workshop_v1_20260605/design.md)、[阶段实施记录](../archive/character_workshop_v1_20260605/execution_plan.md)：保留最初设计、递进实施与当时验收限制，供追溯选择阅读。
