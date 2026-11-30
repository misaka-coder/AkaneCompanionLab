# 配置与模型服务开发地图

本模块负责设置目录、每 Bot 通用覆盖值、不可变运行视图和模型服务配置。环境字段/默认值在 [config.py](../../config.py)，Bot 装配与重载归 [bots](../bots/README.md)，实际模型请求归 [model_runtime](../model_runtime/README.md)。HTTP 请求鉴权由 routes 接入 [host/security](../host/security/README.md)；QQ 配置指令使用渠道的主人权限判断。

## 按问题找入口

| 要改什么 | 入口 | 交接边界 |
| --- | --- | --- |
| 设置分类、编辑权限、生效范围与 current/desired | [catalog.py](catalog.py)、[overrides.py](overrides.py) | [控制中心路由](../routes/control_center.py)；专用页面管理项在目录中只读 |
| 角色与工作会话 MemCore 上下文档位 | [memcore_profiles.py](memcore_profiles.py) | 按 Bot 隔离落盘 `memory_profiles.json`，由[记忆设置路由](../routes/memory_settings.py)读写、重启生效 |
| Bot 隔离、显式覆盖、模型配置优先级 | [runtime.py](runtime.py)、[values.py](values.py) | [Bot 装配](../bots/assembly.py)创建视图，消费者捕获自己的快照 |
| 配置契约、供应商身份和表单解析 | [models/contracts.py](models/contracts.py)、[providers.py](models/providers.py)、[parsing.py](models/parsing.py) | `configured` 表示声明完整性，API 可用性由实际请求验证 |
| 部分编辑、凭据来源、应用与重载 | [models/editing.py](models/editing.py)、[service.py](models/service.py)、[storage.py](models/storage.py) | HTTP 与 QQ 共用 `ModelServiceConfiguration` |
| 具名组合目录、旧预设兼容 | [models/presets.py](models/presets.py) | 保存目录与应用活动配置是不同动作 |
| 字段映射、公开快照与错误脱敏 | [models/mapping.py](models/mapping.py)、[views.py](models/views.py) | 映射配置对象与生成公开视图分别处理；凭据只存在私有配置中 |
| 列表、文字与图片连接测试 | [models/candidates.py](models/candidates.py)、[probes.py](models/probes.py) | 选择目标后经真实客户端请求，候选测试不落盘、不重载 |

<a id="configuration-state"></a>
## 通用设置与 Bot 运行视图

[Bot 工厂的 `_load_runtime_settings`](../bots/assembly.py) 按以下优先级装配：环境/默认值与有效通用保存值 → `BotSettingsView.from_config` → 保存的模型配置 `with_model_service` → 显式 `settings_overrides` → 显式 Bot 的缓存命名空间后缀。隐式单 Bot 使用进程配置；显式 Bot 的 `RuntimeConfigView` 持有本 Bot 覆盖字典及数据根，进程默认值作为只读回退。

- **可编辑边界**：目录敏感项仅返回 `isSet`，不返回值或默认值。通用保存允许非敏感、无专用管理页的 runtime 项，以及 `OWNER_PRIVATE_SESSION_SHARED`、`OWNER_PRIVATE_GROUP_MEMORY_MIRROR` 两个 restart 项；其他项按目录的专用入口或启动配置管理。
- **保存与并发**：`set_override` 先检查可编辑性并转换类型，再持久化；`SettingsOverrideStore.update` 在同一 `RLock` 内完成读改写，临时文件写完后 `os.replace`。runtime 项更新传入 config/view；restart 项只更新 desired，由 `pendingRestart` 表示与 current 的差异，重建后生效。
- **读取与隔离**：加载覆盖值时跳过无效、未知或不可编辑项，坏文件返回空覆盖并经回调报告。`BotSettingsView` 为 frozen/slots；overlay 拒绝未知字段，以 replace 生成新视图。普通思考值规范化遇未知值返回空串，显式 overlay 的非法值报错。
- **消费者生效**：修改保存值或创建新视图不会自动更新已捕获的客户端。专用更新沿真实服务执行，例如 `BotRuntime.set_llm_thinking_mode` 同步 Bot、engine 与 LLM 的视图。目录 current 表示所传配置读者的值，QQ 会话选模及专用模型配置另有自己的状态。
- **模型覆盖差异**：`with_model_service` 保留完整显式 AUX 服务，并将 `timeout_seconds`（默认 300 秒、范围 5–600 秒）同步到 `BotSettingsView.chat_request_timeout`；`mapping.apply_model_service_settings` 则同时映射 TEXT/AUX/CHAT 及 `LLM_CHAT_REQUEST_TIMEOUT` 到传入配置对象，`targets._build_chat_bundle` 消费该值并在客户端层拆分 connect/pool（上限 30 秒）与 read 超时。视觉独立开关优先显式选择，旧配置缺少开关时才按路由完整性推断；运行视图保留 `standalone_vision`，即使连接相同也保留独立模型意图。关闭视觉会清空运行视觉路由。

`QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS` 默认 0，可通用保存并由绑定的 QQ 配置读者实时读取；清理频率、范围与状态归 [QQ 地图](../channels/qq/README.md)。`BACKGROUND_SUBAGENT_WORKERS` 是只读启动项：0 不限制跨会话数量，正数超出排队，负数拒绝；engine 独立绑定 `subagents` lane，同会话仍串行，修改后重建 runner/重启后端。见 [后台调度](../docs/runtime_lifecycle.md#lanes)。

<a id="model-apply"></a>
## 模型配置保存与应用

[模型路由](../routes/model_services.py) 负责鉴权、请求/响应、日志、指标与线程执行边界。`service.prepare` 选择当前配置、指定预设或新建来源，补齐未提交字段后调用 `settings_from_mapping`；`service.apply` 先 `ModelServiceConfigStore.save`，再调用注入的 `BotRuntime.reload_model_services` 和 engine 重载。**保存成功与运行生效分别确认；reload 失败时文件不会自动回滚。**

- 活动配置采用临时文件后替换；非 independent 子代理的持久化独立密钥置空。加载坏文件时 `_load_effective_settings` 回退环境并返回 `invalid_config`，公开 snapshot 保留来源与加载状态。
- 主模型/视觉未提交字段沿选定编辑来源补齐；省略整个子代理节点时保留其配置并按模式更新主服务关系。部分提交子代理节点按 parser 规则解析，不是任意字段递归合并。生图未编辑字段沿当前活动配置补齐。
- 重载仅改模型或思考控制时保留 QQ 会话选模；连接 `(protocol, base_url, api_key)` 改变时清理当前 Bot 的 QQ 选模，回执区分 `unchanged`、`cleared`、`persist_failed`。已运行的子代理继续使用 [Agent 冻结的路由](../agent/subagents/model_route.py)。

<a id="credentials"></a>
## 编辑身份、凭据与公开输出

`providers.normalize_model_connection` 将连接身份统一为 provider/protocol/base_url，身份不包含模型或密钥；仅合并解析支持的等价末尾端点形式，保持 provider、协议和异址隔离。更换 provider 时，部分编辑不会自动沿用原 protocol/baseUrl。

- 留空密钥只可复用**选定编辑来源、本路连接**的凭据：主、视觉和 independent 子代理统一用 `providers.same_credential_endpoint` 比较。非空原始 URL（去首尾空白/尾斜线）完全不变，或沿现有解析规则规范化后地址相同，均可在切协议/服务商标签时保留密钥；这也覆盖环境配置仍含完整 `/v1/messages` 的情形。不按域名笼统借钥，不扩展解析器不支持的路径等价；异址或显式 clear 仍阻止留空回填。`presetSource=new` 从空配置开始，不借当前凭据。`settings_from_mapping` 使用调用方传入的 existing 值，不自行选择预设。
- 目标校验在发送前拒绝 API Key 非 ASCII、内部空白与控制字符，返回固定错误码而非输入正文。预设历史读取以 `validate_api_key_format=False` 仅跳过密钥格式检查，保留必填/协议等检查，让错误条目仍可显示与修复；应用、编辑保存和目标探测重新执行格式校验。
- 公开模型/预设快照仅给 `hasApiKey` 等状态，子代理只有 independent 模式公开自己的密钥配置状态；保存组合时只有显式 `include_secrets=True` 才生成带凭据的私有 payload。
- `views.redact_provider_error` 先转文本/去首尾空白，空文案回退异常类名；密钥格式固定码转换为中文修正提示，再调用 [共享脱敏器](../credential_redaction.py) 同时覆盖已知密钥与通用凭据模式，最后截断至 600 字，保留 `<redacted>` 标记。已知密钥可为单值或集合且无长度下限。QQ 列表失败必须传入实际被测 settings 的密钥，避免无标签的上游回显泄漏。

<a id="presets"></a>
## 具名预设与兼容数据

`ModelServicePresetStore` 按 Bot 保存主模型/视觉/子代理组合及各自凭据，以锁串行增删改，临时文件原子替换。保存/删除目录不应用模型；当前配置另存使用 `presetSource=current`，选择后应用走上面的真实保存链。公开目录先匹配活动项，再按名称排序供控制中心与 QQ 序号选择；同名保持保存顺序，文件也保持保存顺序。

v1 预设标为仅主模型，应用时保留当前视觉/子代理，编辑保存后升级为组合。目录结构损坏返回 `presetsLoadStatus=invalid_config`，诊断不带 JSON 原文。HTTP 目录增删使用管理鉴权；QQ `/预设` 由主人选择同一目录，直接调用 service，影响当前 Bot 的全部渠道，成功后当前 QQ 会话恢复默认模型。组合应用恢复三类模型，生图配置保持当前值。使用说明见 [模型服务预设](../../docs/model_service_presets_v1.md)。

保存覆盖值时，旧文件中的 `VISION_AUTO_GIFT_OBSERVE` 作为不可编辑项被忽略，加载不会自动重写文件；场景/服装观察使用各自当前配置。

<a id="probes"></a>
## 候选探测与请求边界

`prepare_model_probe_settings` 一次解析候选并选择主模型、子代理或视觉目标；独立目标按自身配置校验。主模型及 inherit 子代理可补运行时思考默认值，shared_service 使用子代理自己的参数，独立视觉不借主模型思考控制。运行中子代理的 inherit 包含父会话当轮选模，shared_service 复用主服务但独立选择模型/参数，independent 使用自己的服务；实际冻结由 Agent 完成。

`probe_model_ids`、`test_model_service` 使用真实协议客户端；思考控制复用 [RequestPolicyMixin](../model_runtime/requests/policy.py)，OpenCode Go 请求由共享客户端生成稳定会话头。视觉测试使用本地构造的图片发起真实图片输入请求。路由经 `to_thread` 执行探测并脱敏返回；探测不修改保存配置或当前 Bot，也不等于已应用被测候选。

## 保存位置与其他配置归属

以下保存位置由目标 Bot 的 runtime layout 定位；普通相对路径以 `runtime_layout.data_root` 为基准，显式 `config_dir` 项沿装配传入的配置根，不拼接旧路径。配置文件可能包含凭据，不能进入提交、日志或稳定提示。

| 保存对象 | 保存位置 | 状态归属 |
| --- | --- | --- |
| 通用覆盖值 | `runtime_layout.config_dir / "settings_overrides.json"` | `SettingsOverrideStore`，由 [Bot 装配](../bots/assembly.py)传入 |
| 活动模型配置 | `runtime_layout.config_dir / "model_service.json"`（不固定为 data_root 下的旧相对路径） | `ModelServiceConfigStore`；[Bot 装配](../bots/assembly.py)传入实际路径，运行状态另由 Bot 持有 |
| 具名组合目录 | 活动配置同目录的 `model_service_presets.json` | [service](models/service.py)基于活动 store 的文件名派生 `ModelServicePresetStore`，不另拼旧数据根路径 |
| QQ 会话选模与群记忆偏好 | state/qq_gateway_state.json | [QQ preferences](../channels/qq/preferences.py) |

基础人设 TOML/variant 与角色包声明归 [characters](../characters/README.md)；本模块仅提供 PERSONA_CONFIG_PATH/PERSONA_VARIANT 设置元信息。嵌入提供商构造归 [embeddings](../embeddings/README.md)，索引与摘要接线归 [MemCore](../memcore_integration/README.md)：`MEMCORE_LLM_TIMEOUT_SECONDS` 默认 180 秒、范围 1–600，重启生效并透传独立摘要与聊天前缀 fork。逻辑恢复窗口由 [model_runtime/retry](../model_runtime/docs/recovery_and_cancellation.md#逻辑请求预算) 的策略工厂提供，单次超时与恢复准入分别管理。

能力端点、声音档案、MCP profile、工作流和审批配置归 [capabilities](../capabilities/README.md)；后台观察归 [vision](../vision/README.md)，聊天原图归 Agent/model_runtime；部署鉴权归 host/security，公网 DNS 回退由 [network/urls.py](../network/urls.py) 消费。用户入口与完整配置生效步骤见 [配置生效链路指南](../../docs/configuration_effect_v1.md)。

## 验证与生效

| 修改范围 | 主要检查（`tests.` 模块） |
| --- | --- |
| 目录权限、保存转换、跨 Bot 与运行快照 | test_settings_catalog、test_settings_overrides、test_runtime_settings、test_bot_settings_assembly |
| 部分编辑、独立服务、目标探测与凭据身份 | test_model_service_config、test_model_connection_identity |
| 具名组合、并发/原子保存、旧凭据可编辑及应用校验 | test_model_service_presets；其中 shared_service 贯通 HTTP 保存/重读/应用 → Bot/engine/LLM 重载 → 子代理真实路由解析（仅替换传输构造），同时确认只保存不应用 |
| 重载、QQ 选模与主人预设指令 | test_bot_runtime、test_qq_command_dispatch |
| 密钥脱敏、错误回显与限长 | test_credential_redaction；test_model_service_config 的 loopback 主/视觉/子代理失败；test_qq_command_dispatch 的列表/序号失败 |
| 后台并发、QQ 媒体保留配置 | test_subagent_concurrency、test_qq_media_cache_cleanup |
| 客户端协议与图片探测 | test_llm_client、test_gemini_native_client |

按边界覆盖坏文件、无效值、未提交字段、显式清除、跨 Bot、探测不落盘、重载失败及真实生效回执。总入口 smoke 为 [scripts/smoke_core_backend.py](../../scripts/smoke_core_backend.py)，使用临时数据与 loopback 模型；涉及实际消费者再选子代理/视觉/MemCore 目标与冻结检查。Python 源码切换需后端重启，真实外部模型、QQ/桌宠与用户保存配置需对应实测。变更配置职责、生效链或权限时同步核对消费者地图。
