# Skill 开发地图

这里管理带 `SKILL.md` 的操作手册包：发现元信息、按需读取正文/资源、验证与发布。`companion_v01/skills/` 是后端实现，仓库根 `skills/` 是内置手册。脚本由既有执行工具运行；加载手册只提供内容，工具权限、任务循环与实际执行分别由对应服务负责。

## 按问题找入口

| 要改什么 | 实现入口 | 交接与验证 |
|---|---|---|
| 条目、贡献根、结果、执行别名与容量限制 | [contracts.py](contracts.py) | `SkillEntry`、`ContributedSkillRoot`、`SkillSnapshot`、`SkillReadResult`、`SkillPublishResult`；test_skill_runtime |
| UTF-8、frontmatter、description、required_tools | [parsing.py](parsing.py) | `_parse_skill_markdown`；test_skill_runtime、test_skill_discovery_efficiency |
| 包文件、资源路径、符号链接或插件贡献验证 | [packages.py](packages.py) | `_entry_from_dir`、`_safe_relative_file`、`validate_contributed_skill_root`；test_skill_runtime_acceptance、test_plugin_skills |
| 发现、last-good、解析缓存、贡献撤销与版本 | [registry.py](registry.py) | `SkillRegistry.snapshot`；test_skill_discovery_efficiency、test_skill_contribution_diagnostics |
| 模型目录与工具可用性过滤 | [catalog.py](catalog.py) | `prompt_catalog_projection`；[工具披露](../tools/README.md)与[提示](../prompts/README.md)冻结；test_tool_turn_prompt_snapshot |
| 正文/资源读取、错误和执行定位 | [reading.py](reading.py) | `load` → [工具结果格式](../tools/handlers/skills.py)；test_skill_runtime |
| 草稿验证、冲突、原子发布与恢复 | [publishing.py](publishing.py) | `validate_draft`、`publish`；test_skill_runtime_acceptance |
| 内置、管理和执行根配置 | [roots.py](roots.py) | [ServiceFactoryMixin._get_skill_registry](../engine_services/service_factories.py)；test_skill_runtime |

`SkillRegistry` 持有一把 `RLock`、last-good 条目和 Markdown 解析缓存；catalog、reading、publishing 三个 mixin 共享该实例。工厂复用已有 registry，并在构造时绑定根配置与活动 `plugin_skill_roots_provider`。

## 来源与插件隔离

| 来源 | 宿主位置与归属 | 执行定位 |
|---|---|---|
| bundled | `BASE_DIR/skills`，默认 BASE_DIR 为仓库根 | `alias:bundled_skills` + 技能名/相对资源 |
| managed | `DATA_ROOT/skills` | `alias:skills` + 技能名/相对资源 |
| 草稿 | 显式 `EXECUTION_WORKSPACE_ROOT`；留空用 `DATA_ROOT/execution_workspace` | 发布器核验执行工作区内的相对目录 |
| plugin | provider 提供的活动 generation 贡献根 | 当前 generation 的只读挂载别名 + 包内相对资源 |

`ContributedSkillRoot` 携带来源、根和挂载名。[插件登记](../plugins/host/registrar.py)验证包并将 `SkillError` 转为注册失败；[进程 Skill 协议](../plugins/process/skills.py)把验证后的包复制到 generation 私有目录，复核名称与正文哈希，跨进程仅导出名称和不透明挂载名。父进程从自己的工作目录重建路径，再验证范围、包内容、重复项和声明名称集合。generation bindings/snapshot、host snapshots、process 和 runtime 逐层提供当前贡献，激活与同名冲突由[插件模块](../plugins/README.md)负责。

书桌的协作入口复用内置手册 [子代理](../../skills/subagent-delegation/SKILL.md) 与[协作群](../../skills/agent-room/SKILL.md)，可单独或组合选择。和其他手动指定的技能一样，首个模型请求在当前消息之后明确列出本次要使用的技能；依赖工具与选择标记由 `tests.test_workbench_skill_preload` 验证。

物理路径用于宿主扫描；模型读取结果使用执行别名和相对位置。根配置、插件部署/激活与执行挂载分别沿所属服务更新，Skill 内容读取本身不安装插件或运行脚本。

## 发现、回退与版本

`snapshot` 在锁内扫描来源、验证包、复用解析、清理失效条目、合并排序并生成目录版本。合并依次加入 bundled、plugin、managed；managed 遇到 bundled 保留名称时忽略并诊断。

- **缓存边界**：每次发现仍读取说明字节、核对路径/权限/包文件和容量；只有原始字节相同才复用 Markdown 解析。同大小、同时间戳的正文修改也会被识别。消失来源的 last-good 与解析缓存随本次发现清理。
- **有效来源的坏更新**：以来源和目录名匹配的上一有效条目可回退，并记录 `fallback=last_good`；首次无效的包忽略。活动包读取失败与来源撤销是不同状态。
- **贡献源失败/撤销**：每次 snapshot 只调用一次 provider 并完整消费迭代。调用或惰性迭代失败时整批贡献关闭，只记录固定 `skill_contribution_source_failed`、`source=plugin`、空 name、`fallback=ignored`；异常文本、路径和凭据留在边界外。无 provider 或成功空贡献没有失败诊断。来源失效后 load 和 mount 不再提供旧贡献；`mount_paths` 使用同一失败关闭规则，不生成 snapshot 诊断。
- **同次诊断**：catalog 从同一 snapshot 同时取得条目与诊断，把贡献来源失败与无效包/last-good 分开呈现。诊断是本次局部结果，不另设来源缓存，也不参与目录版本。
- **版本维度**：catalog revision 仅由名称、说明、来源、required_tools 计算；说明 revision 由 `SKILL.md` 原始字节哈希计算，资源读取 revision 由本次资源原始字节哈希计算。正文/资源变化可以保持目录版本不变，generation 切换仍须刷新执行定位。

目录依据当前真实工具集合过滤 `required_tools`，提供 `list_discoverable_skills(available_tool_names=..., exposure_modes=...)`（返回包括 `catalog_only` 在内的全部准入 Skill，统一采用 `skill:<name>` typed ID）及 `prompt_catalog_projection(available_tool_names=..., exposure_modes=...)`（短目录仅展示 `on_demand` 项，`catalog_only` 仅保留状态模式），并按条目/字符预算披露。已知名称仍可显式读取；读取权限与执行权限由各自工具核验。提示冻结与 `resident` 完整闭包投影由 tools/exposure 与 prompts/engine_services 管理。

## 读取与路径安全

`capability_load` 使用精确 `skill:<name>` ID，旧 `load_skill(name)` 正文入口经[工具处理器](../tools/handlers/skills.py)委托同一个[能力包规划器](../tools/exposure/planner.py)。现行显式 `execution_allowlist` 仍以 `load_skill` 表达 Skill 读取上限；仅允许通用 `capability_load` 不增加 Skill 读取权限。未设置该上限时，统一入口不要求旧 `load_skill` handler 存在。主文连同 `required_tools`、工具显式绑定的必需手册递归去重后组成一个完整 `capability_bundle`；任一依赖缺失、不允许读取或整包超预算均整次拒绝，不分批、不截断、不发布部分成员。工具回执只报告加载结果；完整正文通过 `tool_instruction_documents` 交工具批次与 MemCore 独立发布，不能把回执受理当作正文已发布。

`load_skill(name, resource=...)` 仍按需读取包内资源，不自动展开所有 references 或脚本；先经 `_safe_relative_file` 校验，再读取、限制容量并解码 UTF-8。可按主文引用或返回文件列表选择资源，读取范围是包内允许的文件。Registry 的底层 `load` 继续负责一次 snapshot 的文件读取，不独自授予工具权限。

- 包根与 `SKILL.md` 必须满足目录/常规文件规则；包遍历使用 `lstat` 拒绝符号链接，并限制文件数和总字节。相对资源拒绝空路径、绝对/上溯形式，解析后的目标必须留在包根且是文件；资源读取仍检查实际权限和字节限制。
- 解析器核验 frontmatter、名称与目录一致性、非空正文和说明，以及工具名列表；description 做空白/控制字符清理，required_tools 去重。上限统一在 contracts 定义。
- `SkillReadResult` 携带本次内容、revision、来源、资源名、有限文件清单和执行定位；处理器将结果接回模型/记忆链。运行、只读挂载和产物交接见[共享执行地图](../execution/README.md)。
- 模型结果使用精确标签 `execution_cwd` / `execution_path`；前者传给 run_command 的 cwd，后者是本次所读文件相对该 cwd 的路径。加载 SKILL.md 的路径不是脚本路径；读取具体脚本 resource 后使用那次返回的路径运行，不手工拼宿主绝对路径。

## 验证与发布

[manage_skill 处理器](../tools/handlers/skills.py)先执行管理身份/变更准入，再进入 publishing。`validate_draft` 与 `publish` 共用 registry 锁和 packages 校验：草稿必须为执行工作区内的有效相对目录，内置名称保留，已有目标需要显式 replace。

manage_skill 仅有 validate/publish，没有 delete 动作。删除 managed Skill 需先 load_skill 核验来源与 execution_cwd，再通过已有文件操作删除 alias:skills 下对应的精确目录并复核；bundled 不可删除，不能根据同名条目猜测来源或扩大删除范围。

发布依次校验草稿、复制至 staging、再次校验副本、写入 `.akane-skill.json` 标记，将已有目标移至 backup，再用 `os.replace` 替换目标。最终替换失败会尝试恢复 backup；失败返回真实原因，临时副本按分支清理。磁盘发布后调用 snapshot 确认条目并返回 `catalog_revision`；`skill_reload_failed` 发生在磁盘替换之后，需要检查已发布内容，不能据此判断磁盘未变更。

手册变更在下一次发现时生效；Python 实现更新需后端重启，插件技能沿插件部署与激活链生效。

## 内置手册与消费方

- QQ 手册按实际入口声明工具：`qq-onebot-actions`/`custom-music-card` 依赖 `onebot_action`，`music-card-share` 搜索依赖 `run_command`，发送由对应工具授权；子代理可经 `agent_message` 转交主角色动作。目录组合回归见 [test_qq_music_share.py](../../tests/test_qq_music_share.py)。
- [browser-automation](../../skills/browser-automation/SKILL.md) 与 [pc-use](../../skills/pc-use/SKILL.md) 分别由 browser_page/computer_use 的 `required_skills` 绑定；各 Skill 反向声明对应 `required_tools`，planner 去重为完整原子包，缺依赖/超预算不发布局部正文。主文含直接操作与程序结果边界，按需 references 提供有界编排模板，scripts 仅本地筛选保存的真实 JSON，不直连浏览器/设备或扩大权限。闭包、资源读取和脚本实际运行见 [test_browser_pcuse_skills](../../tests/test_browser_pcuse_skills.py)。
- [coding-project](../../skills/coding-project/SKILL.md)覆盖项目目录、源码工具、Shell 失败传递、相关验证和临时预览回收；[test_coding_project_skill.py](../../tests/test_coding_project_skill.py)验证筛选、正文加载、热更新与运行闭环。执行暂存/产物、任务引用和调度遵循执行工具契约。
- [bilibili-leisure](../../skills/bilibili-leisure/SKILL.md)按实时账号与内容能力披露；绑定/额度见[插件地图](../../plugins/akane_bilibili/README.md)，扫码恢复见[接入步骤](../../skills/bilibili-leisure/references/setup.md)。角色活动复用 initiative_rule，以 target 区分聊天、闲逛和通知；开关缺省关闭，日常提醒在原角色会话执行，工作 Agent 的主动笔记归实际调用者。调度与经历归属见[活动地图](../activities/README.md)。

## 验证入口

- [test_skill_runtime.py](../../tests/test_skill_runtime.py)：默认/显式根、排序与工具过滤、保留名称、热更新、资源读取、管理准入与处理器结果。
- [test_skill_discovery_efficiency.py](../../tests/test_skill_discovery_efficiency.py)：同大小同时间戳更新、原子读取 revision、缓存后的包容量/权限/符号链接复核、generation 定位刷新。
- [test_skill_contribution_diagnostics.py](../../tests/test_skill_contribution_diagnostics.py)：单次 provider、正常空贡献、调用/迭代失败、脱敏、撤销/恢复与有效包回退；受控 PermissionError 覆盖逻辑分支，真实 ACL 部署另验。
- [test_skill_runtime_acceptance.py](../../tests/test_skill_runtime_acceptance.py)：坏 YAML、冲突、替换失败恢复、包/资源上限、草稿越界、目录截断、脚本真实成功/失败及读取结果结算。
- [test_plugin_skills.py](../../tests/test_plugin_skills.py)、[test_plugin_generation.py](../../tests/test_plugin_generation.py)：插件贡献、隔离代次和挂载；[test_tool_turn_prompt_snapshot.py](../../tests/test_tool_turn_prompt_snapshot.py)：目录冻结；[test_skill_exposure_preferences.py](../../tests/test_skill_exposure_preferences.py)：Skill 三档曝光偏好、共享 CAS revision、分组 reset 隔离与 `resident` 完整闭包/fail-closed 投影。

符号链接测试需平台支持，跳过应单独记录。[后端 smoke](../../scripts/smoke_core_backend.py)使用临时数据与 loopback 模型验证装配/聊天/本地执行；真实安装技能、外部服务与 QQ/桌宠验收按实际参与范围报告。设计与部署背景见 [Skill 设计记录](../../docs/akane_skills_hot_reload_v1.md)。
