# MCP 开发地图

这里负责 Host MCP 的连接生命周期、管理操作、发现/调用适配和诊断。[引擎](../engine.py)装配一个 `McpHostManager` 和复用它的 `McpManagementService`，清理时关闭 manager；池化客户端与底层 SDK 协议由 `capcore_adapter_mcp` 提供。

## 按问题找入口

| 要改什么 | 实现入口 | 验证入口 |
|---|---|---|
| 保存候选、启停、重启、删除与 last-good | [management.py](management.py) | `test_mcp_host_manager`、`test_mcp_runtime_transport_boundary` |
| 连接、并发发现、代次隔离、调用与关闭 | [runtime.py](runtime.py) | `test_mcp_host_manager_startup`、`test_mcp_host_catalog_lifecycle` |
| 传输名、入口、工具记录与配置/目录身份 | [contracts.py](contracts.py) | `test_mcp_transport_contract_and_config`、`test_mcp_catalog_projection_identity` |
| 命令、参数、环境或凭据引用 | [transport/environment.py](transport/environment.py) | `test_mcp_stdio_discoverer` |
| 独立 stdio 发现/调用、分页、容量与进程清理 | [transport/stdio.py](transport/stdio.py) | `test_mcp_stdio_discoverer`、`test_capability_adapter_mcp_stdio` |
| HTTP 适配、跨循环调用与传输分派 | [transport/http.py](transport/http.py)、[dispatch.py](transport/dispatch.py) | `test_mcp_stdio_discoverer`、`test_mcp_runtime_transport_boundary` |
| 失败分类和敏感信息清理 | [diagnostics.py](diagnostics.py) | `test_mcp_host_manager`、`test_native_web_search_tooling` |

Host 登记、profile 覆盖、历史数据兼容、公共投影与 adapter 缓存见[配置侧机制](../capabilities/docs/mcp.md)。模型权限、调用/结果与当轮暴露冻结归[工具层](../tools/README.md)，HTTP 请求与鉴权归[路由](../routes/capabilities_runtime/mcp.py)。安装归属见 [MCP scope](../../docs/mcp_scope_contract_v1.md)，不由请求来自哪个 QQ 会话推断。

## 连接与配置替换

管理入口经 `McpManagementService` 到配置存储和 manager；模型调用经工具层、[MCP adapter](../capabilities/adapters/mcp.py)、`ManagedMcpClient` 到 manager 稳定事件循环及 SDK 池化客户端。

- 管理服务按 Host/server 串行化 configure/discover/remove 和调用目录持久化；profile/server 锁用于 profile 启停与重启。运行线程、客户端、状态和 revision 归 manager 的锁与事件循环。
- `configure` 先规范化候选；启用候选真实初始化和发现成功后才保存。候选失败返回诊断及 `lastGoodPreserved`，有效旧登记保留；禁用候选可直接保存。保存失败时清理已发现的候选连接；保存成功后清除当前 profile 覆盖，连接指纹变化时关闭旧连接。坏登记不是 last-good 或可关闭的旧连接，配置诊断消费见[配置侧](../capabilities/docs/mcp.md#host-登记与-profile-覆盖)。
- 启用保存 profile 策略；禁用同时请求停止连接。重启先 stop 再 discover；remove 移除 Akane 登记并请求停止对应连接，外部安装包与源码由安装管理者维护。各操作按返回的保存、停止和发现回执判断结果。
- `McpHostManager` 延迟启动唯一 worker，stdio/HTTP 池均驻留该循环。`ManagedMcpClient` 捕获配置、工具声明和运行 revision，自己的 `aclose` 不拥有共享 manager 的关闭权。
- `stop_server` 先递增 profile/server epoch，再关闭对应 SDK 连接；旧 client 和旧发现结果由 revision 守卫隔离。`close(timeout)` 阻止新提交，在同一剩余时限内关闭两类传输、停止 loop 并等待 worker，返回清理结果供引擎退出流程记录；同时注册进程退出清理。

## 发现与目录身份

`_discover` 按 profile/server/连接指纹/revision 合并在途任务，`asyncio.shield` 使单个等待者取消不取消其他等待者共享的发现。发现完成和状态写回都核对 revision；失败记录原因并保留已有确认声明，慢旧请求不能恢复新代次的目录或健康状态。

四种事实分别持有：配置存储保存登记与工具快照，manager 保存确认目录，工具层持有 adapter 缓存及当轮模型暴露。确认声明、运行状态和授权不是同一结论。

- `_config_fingerprint` 识别传输和实际连接参数；`_catalog_fingerprint` 包含工具 name、description、input/output schema 与 annotations。指纹用于身份比较，不用于回显私有连接。
- `confirmed_tools` 核对连接及当前配置工具目录；`_remember_tools` 在 revision 匹配时记录完整确认声明，以及捕获/确认目录各自的正式持久投影身份。`_catalog_config_fingerprints` 复用配置规范化函数，公共投影清洗与完整契约的区别见[保存快照与公共投影身份](../capabilities/docs/mcp.md#保存快照与公共投影身份)。
- 调用后 `catalog_sink` 回到管理服务，在 Host/server 锁内重读当前配置，核对 enabled、连接、revision 和目录身份后保存；保留原 risk/confirm/effects/modelVisible/promptExposed 策略。其他 profile 更新的无关目录不会被捕获旧配置覆盖。sink 失败记为 `catalogReason=mcp_catalog_persist_failed`，工具执行结果仍按真实调用返回。

## 调用与未派发重验

`ManagedMcpClient.list_tools` 返回捕获声明前核对 revision；调用也把捕获 revision 和对应工具声明交给 manager。代次不符在派发前返回 `executor_runtime_changed`。

`_call_tool` 只有收到 SDK 的 `McpToolContractError`、明确保证尚未发送 `tools/call` 时，才读取传输确认的新声明重验一次：工具仍存在、没有新增 destructive/openWorld 风险要求、参数满足新 schema，才再次提交。新增风险交回宿主重新准入，连续声明变化明确失败。网络结果未知或已经派发的调用不在此重验路径内，不能自动重放；只读提示不代替宿主授权。

## 传输与凭据

[共同契约](contracts.py)规范化 `stdio` / `streamable_http` 及 HTTP 别名；空值按数据约定使用 stdio，显式未知值（含 False/0）由边界拒绝并保持零派发。入口判断只回答 command/url 是否填写，支持性判断与 adapter/执行位置映射分别执行。[providers](../tools/exposure/providers.py)先筛选支持且有必要入口的登记，合法 adapter 构造失败继续上报。

独立发现/浏览器消费者走 [dispatch](transport/dispatch.py)：stdio 每次创建进程；HTTP 发现用 SDK client，调用通过稳定循环 worker 复用池，`aclose` 在该循环关闭客户端。它们与 Host manager 各自持有自己的连接生命周期。

- stdio 使用逐行 JSON-RPC，initialize → initialized → tools/list 或 tools/call；响应按 ID 配对，分页、消息数、超时和单消息容量均有界，长 UTF-8 内容在容量内完整读取。stdout 留给协议，stderr 只做有界诊断。进程启动后用 finally 清理：关闭 stdin、终止、排空并必要时 kill；Windows 清理包含 `taskkill /T` 子树。
- executable 经 PATH 解析后按参数数组启动；Windows `.cmd/.bat` 直接交给子进程接口，保留带空格参数的引用语义。
- 环境解析先用 Host 环境和候选 dotenv 补齐引用，再合并展开后的服务器 env，随后展开 args。dotenv 依次检查服务器 cwd 与 Host cwd、路径去重、限大小且只读所需键；HTTP headers 使用同样的占位符规则。未解析引用报 `mcp_credential_missing` 并仅保留引用名称，凭据值、请求头和安装参数不进入稳定模型目录。

## 失败诊断

`McpStdioDiscoveryError` 与 SDK 异常沿管理、adapter 和搜索消费链保留失败分类。`mcp_failure_reason` 提取稳定 reason；`build_mcp_failure_diagnostic` 从异常链生成 stage/category/recommendedAction 与有界 detail，识别命令、认证、协议、超时及传输失败。detail 清理凭据样式且不返回完整 traceback；[adapter 反馈](../tools/handlers/adapters.py)使用相同诊断入口。

## 验证入口

- `tests.test_mcp_host_manager`、`tests.test_mcp_runtime_transport_boundary`：候选先发现后保存、last-good、坏登记修复、启停/删除和零派发传输校验。
- `tests.test_mcp_host_manager_startup`、`tests.test_mcp_host_catalog_lifecycle`：并发唯一 worker、合并发现、等待者取消、慢旧请求和共享目录隔离。
- `tests.test_mcp_catalog_projection_identity`、`tests.test_mcp_catalog_noise`、`tests.test_mcp_catalog_request_boundary`：正式投影身份、调用后保存、长说明/截断尾空白及真实模型请求边界。
- `tests.test_mcp_stdio_discoverer`、`tests.test_capability_adapter_mcp_stdio`、`tests.test_capability_adapter_mcp_orchestration`：凭据引用、带空格命令、分页/大响应、失败及调用契约；消费接线再选 `test_tool_exposure_mcp`、`test_tool_exposure_provider_wire` 和搜索回归。

[后端 smoke](../../scripts/smoke_core_backend.py)使用临时数据和 loopback 模型。真实外部服务认证、慢/失败发现、重连及生产进程退出需对应环境验收；源码更新需后端重启生效，提交不会切换生产进程。
