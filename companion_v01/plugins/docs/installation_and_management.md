# 插件制品安装与实例管理

返回[插件地图](../README.md)。活动 worker 的准入、切换和退役见[代次专题](generations.md)。仓库根 `plugins/` 是插件源码，`akane_plugin/` 是公开 SDK；本模块是宿主实现。修改插件源码不会改变已运行的 worker，须重新 stage/install 并核对运行修订。

<a id="ownership"></a>
## 状态归属与管理入口

[bots/bindings/plugins.py](../../bots/bindings/plugins.py) 为实例装配三个协作对象：

- [PluginSelectionStore](../management/selections.py)：持久选择覆盖与服务 provider 绑定。
- [ManagedPluginArtifactStore](../installation/store.py)：唯一制品目录、catalog 与目录锁；组合 storage/staging/installation/publication，而非四套存储。
- [ExtensionManagementService](../management/service.py)：持有上述对象、原 runtime 与一把操作锁；组合 inventory/operations/lifecycle/installation。管理入口来自 [HTTP](../../routes/plugins.py) 和[工具 handler](../../tools/handlers/extensions.py)，不另建活动版本权威。

[installation/contracts.py](../installation/contracts.py) 定义 stage、generation source、安装错误与限额；[management/contracts.py](../management/contracts.py) 定义实际 runtime 协议、选择规范化、恢复核验和公共失败回执。失败保留 status/reason/schema_errors/diagnostics；不能把异常返回默认成功或只看某个插件名字存在就认为恢复完成。

<a id="artifacts"></a>
## 制品身份、目录和实现修订

[storage.py](../installation/storage.py) 管原子 catalog、stage 定位、wheel 身份和复制校验。stage ID 及 `releases/<plugin_id>/<digest>` 均有格式、目录归属和解析后别名检查；site 不可通过链接指向另一根。安装后的分发身份由共同 [distribution_artifacts](../../distribution_artifacts.py) 审计。

解析 generation source 时，已有托管 catalog 指针是权威：catalog 损坏、当前 release 丢失、entry point 不符均直接失败，不能偷偷回退到进程环境中的旧同名包。没有托管指针才从正式安装的唯一 `akane.plugins.v1` entry point 定位分发。[revision.py](../installation/revision.py) 不导入插件代码地核对实现修订；无法验证时保守保留空修订，不编造版本身份。公开状态给插件 ID、版本、digest、权限与贡献，不披露私有 site/work 路径。

<a id="stage"></a>
## Stage：审阅固定制品，不直接加载源码

[staging.py](../installation/staging.py) 将 wheel 复制到宿主 staging、计算 digest，比较源文件复制前后 size/mtime；随后安装到隔离 site，审计分发与插件 ID，执行准备探测，保存权限和贡献快照。失败清理当前 stage。制品固定后审阅的对象是返回的 stage，而不是以后可能变化的源码目录。

源码入口要求含 `pyproject.toml` 的项目，先构建且只接受一个 wheel，再进入相同 stage 路径；运行时不把源码目录插入 `sys.path`。源码逻辑测试是独立入口，要求 `tests/`，以宿主真实公开 SDK 和当前解释器运行 unittest，保留有限输出/时间预算；测试成功不等于已安装激活。构建/测试子进程清理敏感环境变量，构建临时目录在 finally 清理。

stage/probe/候选 prepare 验证加载与贡献声明，不检查运行健康，也不启动后台服务；但插件注册代码确实会执行。隔离 site、进程和环境清理不是操作系统沙箱，digest 固定内容也不证明第三方 Python 安全。真实运行依赖须看后续 activate 结果。

<a id="probe"></a>
## 依赖供给与准备探测

[dependencies.py](../installation/dependencies.py) 从 wheel 的唯一 METADATA 读取适用 `Requires-Dist`，不导入插件，拒绝 direct URL 依赖并按 marker 过滤；`akane-plugin`、`capcore` 由宿主提供。外部依赖供给沿配置的 wheelhouse/index 与既有预检，不能隐式替换宿主 SDK。

[installation.py](../installation/installation.py) 分开安装插件 payload（`--no-deps`）和外部依赖到同一隔离 target；未配置来源或依赖不满足时返回具体 dependency_error。pip/构建诊断使用有限、去私有路径的结构和诊断 ID，不把原始凭据日志交模型。

`_probe` 使用真实 `PluginGenerationProcess.prepare()`，映射超时/worker 不可用等原因，保留插件自己的具体拒绝和 schema 错误；finally stop 并清理 probe 工作目录。prepare 成功不意味着 activate/后台健康已通过。

<a id="market"></a>
## 静态市场与摘要绑定

[management/market.py](../management/market.py) 消费管理员配置的 HTTPS 索引或本地发布目录。浏览只解析索引，不导入插件、不把索引当系统指令。索引有 schema、条数、大小、插件 ID、权限、相对 wheel 路径与 SHA-256 校验；HTTPS 不接受凭据/query/fragment且拒绝重定向，本地 wheel 必须留在索引父目录。

stage_market 必须带选择时的 plugin_id 与精确 digest；重新取索引发现摘要变化返回 conflict。下载逐块计数并验实际 size/hash，再调用同一 artifact store stage；探测的身份/版本/权限与索引不符会丢弃 stage。下载验证和审批不是代码安全沙箱。

<a id="operations"></a>
## 操作锁与取消收束

[operations.py](../management/operations.py) 的共同锁覆盖市场 stage、wheel/source stage、测试和生命周期变更。排队时取消不会开始动作；已获准的安装/恢复事务在 shield 下结算到终态后才向调用者报告取消，重复取消不释放实际仍工作的锁。

同步制品工作在线程中执行，取消要等真实线程结束；若取消时 stage 已生成，执行 discard_stage 并等待清理，清理失败保留原因。不能以等待协程已取消推断 pip/worker 已退出，也不自动重放未知结果的写操作。

<a id="publication"></a>
## 制品发布与 last-good

[publication.py](../installation/publication.py) 在目录锁内重新读取 stage，并要求规范化批准权限与 stage 权限集合精确相等；不相等返回 approval_required，stage 保持可审阅。先读 catalog，再把 stage 移至摘要 release 并原子写 catalog；写失败尝试移回，恢复失败保留 `plugin_publication_restore_failed`，不声称已安装。

目录记录包含 current、last_good、pending_activation。同摘要可复用 release，stage 清理不成功单报 cleanup_pending。`reconcile_runtime` 只消费明确的逐插件结果：active/disabled 可结算 last-good，waiting_dependency 继续 pending，快照缺失某插件不是失败证据，不能因此回滚。可用的 last-good 才能恢复；没有已知良好版本返回不可用。

删除先持久撤回目录指针，再清理本插件拥有的 release；活动/退役 worker 引用的 site 由 runtime 提供保留集合，不能抢删在途调用文件。清理失败或 draining 与逻辑撤回分别呈现。

<a id="install"></a>
## 安装事务：制品、运行态、持久选择

[management/installation.py](../management/installation.py) 的 `install_stage` 负责一次操作内协调三者，调用方不用自行接线：

1. 保存 desired 与 live 快照，发布已经精确批准的 stage。
2. 新插件默认启用，已有插件沿原 enabled 选择；构建完整候选并请求 runtime 发布。
3. 目标 active/waiting_dependency（启用）或 disabled（禁用）才继续保存选择并对账。
4. 未发布、目标激活失败或保存失败时恢复制品指针、原选择及必要的 live runtime；恢复核验失败明确 rollback_failed。

若 runtime 明确 `published=false`，原活动集合仍在，不为恢复盲目重启它；检查其状态确实匹配旧选择。异常端口没有发布证明时不能假定旧集合仍完整。安装遇 busy 也恢复原制品与选择，但 stage 已被发布接口消费，返回 `stage_consumed=true`、`retry_action=stage_again_then_install`；不能用原 stage ID 重试或把 busy 当后台排队成功。

<a id="lifecycle"></a>
## 重启、启停、回滚与卸载

[lifecycle.py](../management/lifecycle.py) 普通 restart/enable 的 busy 结果不保存新选择、不误对账，实际门禁见[代次发布](generations.md#publication)。指定 plugin_id 的 restart 用于目标核验，当前 builder 仍构建完整启用集合，不是单插件增量替换。

显式停用和卸载走撤销路径，取消旧 authority 并收束工作；持久化失败按实际状态恢复并报告 persist_failed/rollback_failed。卸载仅针对托管制品：先撤销运行态，再保存选择，再移除制品指针；默认插件保留禁用覆盖，避免加载 defaults 时复活。最终 runtime 与新选择不符单报 removed_runtime_degraded/reload_required；旧文件被在途 worker 保留时返回真实清理状态，不把逻辑卸载等同全部字节已删除。

<a id="selections"></a>
## 选择覆盖、服务绑定与默认歌词包

[selections.py](../management/selections.py) 在实例归属、schema 与插件 ID 校验后，把持久 overrides 合并到 defaults；普通选择文件损坏返回 defaults 并保留 load_reason，不等于损坏内容已修复。服务 provider 绑定另走严格解析。保存以 RLock、独占临时文件、flush/fsync 和 replace 原子替换；未显式更新服务绑定时保留既有绑定。审阅后修改 provider 绑定要求原文件 SHA-256，替换前再核对，保留其他字段，不隐式激活。

[bots/bindings/plugins.py](../../bots/bindings/plugins.py) 只在正式 `akane-lyrics-syncedlyrics` 分发存在且正确 entry point 可见时补默认 `akane.lyrics.syncedlyrics`；已有实例选择和持久禁用优先。默认包经依赖准备/Windows 启动的离线 wheel 安装，不从源码目录旁路载入。它只提供 `music_lyrics v1.search`，不进模型工具目录；程序消费/退役丢弃沿 host_services，缓存与 LRC 属音乐模块。

<a id="configuration"></a>
## 公开清单与私人连接

[inventory.py](../management/inventory.py) 汇总 runtime、制品、审批和公开贡献状态；连接声明来自真实当前插件，不另造登记。`PluginConnectionSettings` 在 [connections.py](../management/connections.py) 通过既有 [capabilities/configuration/storage.py](../../capabilities/configuration/storage.py) 的同一 profile 文件与写锁操作连接，不新增存储权威。

公开读取去掉声明及既存记录的 private_fields，只给已配置字段名；实际 resolve 返回私有调用快照。保存要求 expected_revision，拒绝 clear_fields 与 values 同字段冲突，按声明 schema/版本校验；禁用草稿可以缺必填项，但不能存 malformed 值。私有字段集合保留历史标记，并核对实际 IPC 大小预算；版本变更/未配置/禁用/冲突分别返回真实状态，不默认成功。

## 验证入口

按修改机制选择 `tests.test_plugin_artifact_boundaries`、`test_plugin_managed_artifacts`、`test_plugin_installation_lifecycle`、`test_extension_management_boundaries`、`test_plugin_busy_switch`、`test_plugin_connections`、`test_bundled_lyrics_installation`。其中 busy stage 消费、失败恢复、活跃文件保留、依赖错误与私有字段回执应分别核验；文档静态核对不能替代实际外部依赖/后台健康验收。
