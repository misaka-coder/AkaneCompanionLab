# 文档入口

按要完成的任务选择入口，再沿模块地图读取相关机制。文档职责、更新与退出条件见[开发文档维护规范](reference/development_documentation.md)。

## 开发与排查

| 要做什么 | 先读 |
| --- | --- |
| 修改代码、选择验证范围 | [协作约定](../AGENTS.md) → [按任务找实现](DEVELOPMENT.md) |
| 定位后端状态、调用与交接 | [后端地图](../companion_v01/README.md) → 对应模块 README → 机制专题 |
| 修改桌宠界面或原生端 | [桌宠地图与验证入口](../desktop_pet_next/README.md) |
| 跨模块或按文件定位 | [PROJECT_MAP.md](PROJECT_MAP.md) |
| 开发插件 | [插件 SDK](../akane_plugin/README.md)；修改宿主时读[宿主地图](../companion_v01/plugins/README.md) |
| 维护文档、处理重复或过时说明 | [开发文档维护规范](reference/development_documentation.md) |

## 使用与操作

| 要做什么 | 入口 |
| --- | --- |
| 了解项目、准备与启动 | [项目 README](../README.md) |
| 区分 Host、Client、Satellite 或使用纯本地隔离测试档 | [本地优先拓扑](akane_local_first_topology_v1.md)；[纯本地测试档](akane_pure_local_test_profile.md) |
| 选择本地命令／文档解释器与缓存位置 | [可选 Windows 绑定](local_runtime_binding_20260907.md)；真实执行环境见[进程与输出](../companion_v01/execution/docs/process_and_output.md#环境与工作目录) |
| 使用命令、读取日志、交互输入与确认取消 | [通用执行指南](akane_general_execution_v1.md)；目录选择见[工作目录契约](current_working_directory_contract_v1.md) |
| 将源码更新加载到运行实例 | [源码到运行实例](source_to_runtime_update_v1.md) |
| 排查云端 QQ 离线后财经推送仍消耗 token | [2026-11-09 事故与修复记录](archive/cloud_finance_offline_guard_20261109.md)；当前机制见 [QQ 插件回合](../companion_v01/channels/qq/docs/turns_and_queue.md#plugin) |
| 核对公开源码候选与冷启动验收范围 | [公开就绪参考](open_source_readiness_v1.md)；[Source Alpha smoke](public_alpha_smoke_test_v1.md)，不等于已通过发布或安装器验收 |
| 使用或开发 QQ 指令 | [QQ 指令说明](qq_commands_v1.md) |
| 创建角色包 | [角色工坊](desktop_pet_character_workshop_v1/README.md) |
| 编写互动剧情 | [剧情 Markdown 指南](story_markdown_guide.md) |
| 整理作品设定、素材映射或查阅早期设计 | [作品资料与设计导航](../documents/00_文档导航.md) |
| 管理本地材料、工作树与提交收口 | [工作区治理](workspace_hygiene.md) |

## 文档放在哪里

Tool / Skill 统一三档曝光、加载依赖与代码编排的阶段设计见[设计草案](plans/tool_skill_unified_exposure_design_v1.md)；其中阶段一已实施，现行行为以工具与 Skill 模块契约为准。Codex、DSH、OpenCode 的固定版本源码对照见 [JS 工具编排调查](plans/js_tool_orchestration_research_20261115.md)，其中 Code Mode 建议尚未实施。具体入口、输入输出契约、权限复用与验收流程见[工具编排器设计草案](plans/tool_orchestration_design_v1.md)，该草案尚未实施；当前输出契约与文本兼容边界见[工具输出契约检查点](plans/tool_output_contract_checkpoint_20261115.md)。

| 位置 | 内容与阅读方式 |
| --- | --- |
| 模块 `README.md`、模块 `docs/` | 现行开发地图和机制说明，随相应实现维护 |
| `reference/` | 跨模块规范与参考；其中的历史快照以各篇适用范围为准 |
| `plans/` | 设计提案、任务执行与验收记录；继续工作前核对决策及目标状态、当前实现和遗留事项 |
| [archive/](archive/README.md) | 有独有决策或验收价值的历史记录，按追溯问题选读 |
| [documents/](../documents/00_文档导航.md) | 作品资料、基础资源参考和注明范围的早期设计；按该目录导航选读 |
| 其他 `docs/` 文件与专题目录 | 按主题选读的指南、设计、研究和历史记录；现行开发从上面的任务入口进入 |

现行开发沿上面的任务入口定位。追溯设计取舍、事故或某次验证时，再定向读取相应记录。移动或合并文档时同步维护入口与引用。

本轮整理的结果与未核范围见[治理收口说明](plans/documentation_governance_remaining_20261108.md)；日常更新沿[维护规范](reference/development_documentation.md)随实现进行。
