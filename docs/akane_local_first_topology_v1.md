# Akane 本地优先拓扑契约 V1

## 目标

Akane 默认作为完整的本地应用运行；同一套 Akane Host 也可以部署到远程机器。部署位置可以改变，权威上下文和能力契约不能分裂。

本篇说明当前拓扑与执行位置，不是待施工清单。装配与状态归属见 [Host 地图](../companion_v01/host/README.md)、[Bot 地图](../companion_v01/bots/README.md)；设备协议见[桌面传输与交付](../companion_v01/channels/desktop/docs/transport_and_delivery.md)，MCP 生命周期见 [MCP 地图](../companion_v01/mcp/README.md)。

## 三个角色

- **Akane Host**：负责装配及权威状态的宿主；可承载多个 Bot，各 Bot 持有自己的引擎、配置与独立数据根。人设、会话、MemCore 投影、插件调用、模型请求和权限裁决沿选定 Bot 的真实身份与调用链处理。
- **Client**：桌宠、控制中心或 QQ 等交互入口。负责呈现和输入，不维护第二份正式上下文。
- **Desktop Satellite**：可选的设备能力提供者。只把看屏幕、桌面操作等明确能力交给 Host，不复制人设、MemCore 或会话决策。

## 支持的部署形态

1. **本地默认**：Host 与桌面 Client 在同一台电脑；仍需满足运行依赖、角色资源、provider 配置和实际授权要求。
2. **远程 Host**：Client 连接一台远程 Host；远程地址必须显式配置，不得静默回落到本地 Host。
3. **远程 Host + Satellite**：远程 Host 仍负责所选 Bot 的上下文与决策，本地 Satellite 只提供用户明确启用的设备能力。连接可由 Host 共享，调用与回执仍须绑定 Bot、记忆域、设备代次及真实准入。

本地与远程使用同一套 Host 实现、配置结构和工具协议，不维护“云端专用脑”或“本地专用脑”。

## MCP 执行位置

MCP 的执行位置由真实 transport 派生，不由 UI 猜测：

- `host`：`stdio` MCP 由 Akane Host 启动。Host 在本机时进程在本机；Host 在云端时进程在云端。
- `remote`：`streamable_http` MCP 是独立网络服务，Host 通过受信地址连接。
- `device:<id>`：为未来真实 Satellite MCP 预留；能力尚未接通前不得写入目录或提示词。

控制中心必须展示执行位置。完整命令、认证头、URL 和物理路径不进入公开摘要；受信配置接口仍可管理完成任务所需的真实配置。

## 不变量

- 同一 Bot/profile/session 的正式回合与记忆由宿主侧既有服务负责，Client 或 Satellite 不另建竞争的正式权威；不限制整个产品只能有一个 Bot、用户或短会话。具体共享与隔离按[会话地图](../companion_v01/conversation/README.md)和[记忆地图](../companion_v01/memcore_integration/README.md)执行。
- Satellite 故障只能使对应设备能力不可用，不能创建第二条回复链或第二份记忆。
- MCP、内建工具和插件工具沿既有能力目录、曝光及审批执行链处理；声明可见不等于当前可执行或已经授权。
- 执行位置由真实 transport 派生为能力元数据，不按界面所在电脑改写。配置或契约改变仍可能引发目录重建与请求级曝光变化；不承诺缓存前缀永久不变。
- UI、插件和宿主不得把 `host` 错写成固定的“本机”或“云端”。
- 未实现的远程编辑、设备路由和热重载不得以假按钮或假成功占位。

## 当前支持与验证

Host 已提供 `stdio` 与 `streamable_http` 的连接生命周期、受信管理、发现及关闭入口；保存、初始化、发现、停止与实际调用各按回执判断。删除 Akane 的 MCP 登记不等于卸载外部软件。`device:<id>` 仍是未接通的 MCP 执行位置预留，已有 Satellite 本地工具并不等于设备 MCP 已实现；不得仅添加标签冒充可调用实现。

改动 transport/执行位置时运行 `tests.test_mcp_transport_contract_and_config`；连接替换和失败关闭选 `tests.test_mcp_runtime_transport_boundary`；多 Bot 装配及设备回执选 Host/桌面地图列出的对应测试。静态说明或确定性测试不证明远程 Host、真实设备及客户端已经现场验收。
