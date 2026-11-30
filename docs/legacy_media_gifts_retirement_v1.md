# 旧媒体赠礼与收藏功能退役

## 目标与范围

移除早期的图片/音乐赠礼、待处理礼物、收藏容器和赠礼资源投影。它们已没有当前桌宠入口，模型控制工具也已退出；继续保留接口、兼容包装和每轮读取会干扰定位与维护。

这里的赠礼不包括养成商店物品、表情包、普通聊天图片/文件、生成文件或插件产物。上述主线分别由 care、sticker_assets、materials、plugins 管理，沿用原调用链。

## 已核对的数据流

```text
旧 HTTP gifts/artifacts 接口 → engine_services/gifts → gift_engine
  → gift_system / artifact_system → store/assets → user_media_assets
  → user_assets 原始文件

旧赠礼运行投影 → 资源清单 / 提示装配 / 场景与服装观察
旧礼物焦点 → 生成结束调度 → vision gift 观察 → 回写礼物元数据
```

引擎实际使用 GiftSystemService；GiftAssetLibrary 只剩测试消费者。当前附件与开发产物使用不同的服务和表，不能因为同样叫 asset/artifact 而一起删除。

本地默认数据只读核对：7 条媒体礼物、7 份文件，记录最后更新于 2026 年 4 月；当前状态 JSON 和角色包 JSON 未引用这些资源。各会话最后一次演出选择中有一份 4 月 19 日的历史记录引用旧资源，它不属于当前桌宠状态。没有发现需要自动迁入当前角色包的资源，因此不改写角色包、不复制全部旧收藏；历史原文件与数据库记录保留。

## 执行切片

1. 保存代码基线，运行赠礼、store、视觉、资源、HTTP 与 Bot 接线的定向检查。
2. 删除旧赠礼/收藏服务、包装、宿主方法和 HTTP 路由；删除旧静态资源挂载和 Bot 专用参数。旧 URL 不再注册，不增加兼容处理器；请求按现有路由规则返回 404，或因既有 OPTIONS 通配路由返回 405。
3. 删除礼物观察、焦点调度、配置和能力快照残留；提示、资源与视觉直接使用当前资源清单，不保留永远为空的赠礼投影接口。
4. 移除仅供旧赠礼使用的 store API、序列化与启动归一化。新库不再创建旧表/焦点列；既有库不执行 DROP、迁移或 UPDATE 旧媒体记录，reset 也不删除退役媒体表。
5. 删除只验证退役功能的测试；保留并更新混合测试中仍有效的断言。补充旧库与原文件保留、普通附件观察、资源默认值和路由退役的行为验证。
6. 更新当前开发地图，旧设计文档注明退役；验证后提交。此次不推送、不重启，不调用生产模型或发送 QQ 消息。

## 验证重点

- 旧表和焦点列存在/不存在时，store 均可打开，聊天与会话读写正常；启动不规范化或删除旧记录。
- 原始文件保持；退役代码和 URL 不再进入 Bot 装配、提示、视觉或静态挂载。
- 当前角色包和静态资源的清单、场景、服装、表情、BGM 默认值与提示保持；普通附件观察仍回写 ready/failed。
- 模型/视觉配置的加载、覆盖、保存与当前配置目录保持一致；旧礼物开关退出当前配置表面。
- QQ/桌宠、养成商店、表情包、普通附件、生成文件和插件产物按实际涉及范围复验。
- Python 编译、正确性诊断、`git diff --check` 与隔离后端 smoke；不运行无关全量测试。

## 执行记录

- 开始时工作区干净，代码基线 `15655ca1`。仅只读检查本地旧数据，未实例化生产 MemoryStore 或修改原文件。
- 执行单提交 `83bf58d9`。改前 201 项赠礼、store、视觉、HTTP、Bot 与配置相关测试全部通过；测试使用仓库 `.venv`、空环境文件、临时数据根与已有离线 wheel 供应，不连接生产模型。
- 删除 16 份旧生产源码和 3 份专属测试：gift_system、artifact_system、gift_engine、gift_assets、engine_services/gifts、routes/gifts、store/assets。删除服务构造、Bot 静态挂载/参数、礼物焦点/观察/配置和能力快照字段；没有新增兼容处理器或空投影服务。
- 当前资源清单、提示材料和回复规范化直接消费角色包/静态资源。普通附件仍经 materials 完成观察；场景和服装观察保持原缓存、重试及提示版本，不再查询礼物焦点。
- 旧媒体表、旧焦点字段在既有库中保持原处，新库不再创建它们。移除旧资产 CRUD、序列化、容器统计和启动归一化；reset 不再操作旧媒体表或原始文件。离线实例复制脚本仍保存历史 user_assets，这是数据保留，不是重新接入运行链。
- 新增回归覆盖新库缺少旧表、旧表/状态/JSON/BLOB/原文件经重新打开与真实引擎 reset 后保留、会话仍可更新、旧设置被忽略且原文件不改写。更新默认/多 Bot 路由退役检查与普通附件观察成功/失败检查。
- 最终核心 205 项、跨模块消费 389 项全部通过。涵盖 store、视觉、HTTP、Bot、配置、资源、工具轮提示冻结、MemCore、回复声音恢复、普通附件/生成文件/表情包与养成商品/QQ 图卡；不把改前或重复复验累计为新增通过数。
- 扩展输出/工具检查 144 项中 137 项通过、7 项失败。已从未修改的 `15655ca1` 导出源码并核实导入根，逐项复现相同 7 个失败：
  - `FinalRecoveryTests.test_all_providers_unreachable_emits_structured_service_failure`、`test_malformed_final_with_33_tools_recovers_same_turn`：既有恢复次数/结果预期不符。
  - `EngineExtensionTests.test_capability_registry_expands_media_document_and_generated_tools`、`test_capability_registry_keeps_light_hints_and_hides_inactive_tools`、`test_desktop_tool_prompt_uses_desktop_layers_without_qq_or_web_tools`、`test_desktop_workspace_materials_expand_matching_tools_without_upload`、`test_normalize_tool_call_dispatches_to_registered_handler`：既有调用 ID、参数结构或提示文案预期不符。
  - 本轮只移除这些混合测试中的退役导入/空投影 fixture，保留业务断言；未将既有问题混入赠礼清理。
- 真实隔离后端 smoke 通过：健康、HTTP 两轮聊天、记忆连续性、本地 PowerShell 和正常关闭。预先创建的旧文件保持，默认/带 Bot 前缀的赠礼、收藏及 user-assets 地址均不可用；未加载 torch/Chroma，模型仅连接 loopback。
- 46 份本轮现存 Python 源编译和 Ruff 未定义名称检查通过；扫描 1,547 份 Python 源，无退役模块绝对导入，全文搜索也无生产赠礼调用残留。12 份当前开发地图共 461 个本地链接有效，`git diff --check` 通过（仅原 CRLF 文件的换行规范化提示）。
- 同步 host、bots、care、characters、configuration、materials、prompts、replies、vision 及总开发地图；旧赠礼设计注明退役，移出当前 backlog。没有前端源码变化，无需桌宠 build；真实 QQ、原生桌宠与外部模型效果未实机验收。
- 本轮未推送、重启、删除本地素材或改写生产数据库/角色包。审计源码和基线复现结果在仓库外 `F:/Temp/gift-retirement-audit`，测试日志在 `F:/Temp/characters-organization-audit/gift-retirement-*.log`。
