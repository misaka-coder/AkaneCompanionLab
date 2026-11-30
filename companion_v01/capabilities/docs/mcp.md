# MCP 配置、发现元信息与运行边界

返回[能力地图](../README.md)。配置与公开投影归 [configuration/mcp.py](../configuration/mcp.py)、[mcp_validation.py](../configuration/mcp_validation.py)，协议/连接生命周期归 [MCP](../../mcp/README.md)，当轮工具与 adapter 缓存归 [tools/exposure/providers.py](../../tools/exposure/providers.py)。

## Host 登记与 profile 覆盖

Host 注册表保存连接、工具发现和策略事实，profile 覆盖 enabled 与 lowRiskAllowlist。stdio 使用 command/args/env/cwd，streamable HTTP 使用 url/headers；传输及端点身份使用 [mcp/contracts.py](../../mcp/contracts.py) 的共同规则，False/0 等非法传输不会静默转成可用 stdio。

历史 profile 登记在 Host 未占用同名 ID 时作为兼容来源；自动迁移只提升无歧义条目。Host 被剔除的坏记录仍占用 ID，不由同名 legacy 配置替换；遇到 Host 加载错误时迁移保留双方文件，其他有效记录仍可读取。历史数据里的 activationMode/pinnedTools 在规范化时忽略；展示选择由 tools/exposure 维护，连接、审批和工具策略使用当前字段。

`resolve_mcp_server_runtime_config` 一次读取 Host 与 profile，返回 `McpServerConfigResolution(config, warning)`。`get_mcp_server_runtime_config` 只取有效配置；坏记录的 warning 仅含 serverId/status/reason，不带连接正文。坏记录不能被当成 disabled、可关闭的旧连接或 last-good。

管理 discover/set_enabled/restart、HTTP 无 manager 的发现路径，以及选择 MCP 搜索提供商的 readiness/execute 都消费此诊断。搜索遇非法配置阻止 MCP/REST 派发；缺必要入口可走该消费者的 REST 路径，有效但禁用返回 disabled，DeepSeek 搜索不读取这份 MCP 配置。真实连接启停与配置替换归 [management.py](../../mcp/management.py)。

## 保存快照与公共投影身份

`save_mcp_server_config` 和 `save_mcp_server_discovery` 先按正式规则规范化发现结果，保存 tools 与 lastDiscovery。保存连接但未传发现结果时，只有端点身份未变才沿用已有 tools/lastDiscovery；切换连接不挪用原端点快照。公共列表用 `build_mcp_server_config_entry` 裁剪私人字段，配置预览不是在线探测结果。

`_safe_public_mcp_text` 在截断后去掉新暴露的尾空白，保证同一配置首次保存与重读的公共投影相同。[mcp/contracts.py](../../mcp/contracts.py) 的目录 fingerprint 复用正式工具规范化，而不是复制另一套清洗。manager 持有完整工具契约；公共文本裁剪不截断它，也不能掩盖真实 description/schema/annotations 变更。

## Adapter、发现与缓存

[adapters/mcp.py](../adapters/mcp.py) 负责 Akane raw 元信息、工具策略覆盖和真实 client 接入，`capcore_adapter_mcp` 负责 descriptor 转换、能力 ID 冲突及 JSON-safe 调用参数。实际 transport 决定 stdio/HTTP adapter，不支持的值明确失败。

- `current_tool_configs` 返回已确认声明：禁用或缺入口时为空；首次无确认元信息时尝试发现，显式 refresh 可以更新。普通读取不续健康租约；锁内 discovery sequence 合并并发 refresh。
- 成功发现替换声明；失败保留已确认工具并记录原因。`is_live` 只表示声明仍符合条件，不能据此推断连接或调用成功。实际调用失败沿 client/result 上报。
- 配置工具的 risk/confirm/effects/modelVisible 覆盖作用于发现元信息；modelVisible=False 的工具不进入该展示结果。精确协议 tool name 与投影 capability ID 由 adapter 保持映射。
- tools/exposure 按 profile/server/fingerprint 复用 engine 的 adapter 缓存，并传入 manager 的运行 revision reader。adapter 捕获的运行代次变化时，invoke 返回 `executor_runtime_changed`，防止旧 client 执行。运行代次不是公共工具契约版本，schema 身份与 prompt 缓存按真实契约事实维护。

模型调用仍经过当前权限与工具选择；目录、发现、适配器可用和授权分别由各自边界判断。

<a id="verification"></a>
## 验证入口

- `tests.test_mcp_transport_contract_and_config`：传输输入、端点别名、配置/诊断一次解析、Host 与 legacy 优先级、迁移失败保留文件。
- `tests.test_mcp_host_manager`、`tests.test_mcp_runtime_transport_boundary`、`tests.test_mcp_host_catalog_lifecycle`：坏登记修复、last-good、真实 manager 就绪和生命周期。
- `tests.test_mcp_catalog_projection_identity`、`tests.test_mcp_catalog_noise`、`tests.test_mcp_catalog_request_boundary`：截断尾空白反例、保存/调用多轮及真实模型请求边界。
- `tests.test_local_capability_config`、`tests.test_tool_exposure_provider_wire`、`tests.test_tool_exposure_mcp`：保存字段兼容、暴露来源与 adapter 接线。外部 MCP 的认证、慢/失败发现及重连需相应服务环境验收。
