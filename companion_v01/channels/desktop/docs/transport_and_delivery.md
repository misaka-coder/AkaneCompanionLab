# 桌面连接与真实交付

[模块地图](../README.md)说明装配/身份；[execution](../../../execution/docs/broker_and_desktop.md)负责执行选择与幂等，通道传输必须保留前后阶段的实际事实。

## 连接与租约

[DesktopSatelliteService](../satellite/service.py) 组合 [connections](../satellite/connections.py)、[invocations](../satellite/invocations.py)、[frames](../satellite/frames.py)，唯一持有 RLock、执行/UI连接、调用 pending 与展示 pending；[models](../satellite/models.py) 定义记录。WS 由 [routes/satellite](../../../routes/satellite.py) 提供，使用设备 Bearer 或 satellite header 凭据。

注册核对协议版本、宿主 instance、安全 Bot ID，以及 offer 的 spec/schema version/hash。执行连接只登记认可的工具；presentation-only 必须声明 UI 且无执行 offers。执行和 UI 各只接纳一个未过期连接，UI展示优先专用连接，再选声明 desktop_ui 的执行连接。默认注册超时8秒、心跳10秒、lease30秒，outbound 队列64项；心跳只续同 connection/epoch 的有效租约。

[工具 registry](../../../tools/exposure/registry.py) 将配置允许的桌端 schema 与当前可执行选择分开：断连可以保留相同声明及 unavailable 说明，但没有有效 receipt 就不成为 ready 的执行工具。固定四项工具只是早期切片；当前集合来自 canonical specs 与选定模式/偏好，不从旧部署清单推断在线能力。schema、提示或冻结引用均不能绕过实际派发的租约、身份和权限检查。

[BotScopedDesktopSatelliteOfferSource](../satellite/offers.py) 在共享服务上将 instance 扩为 Bot+memory_space 身份，并将 invocation ID 哈希到同一作用域；底层 Host receipt 用于真实传输。共享设备不复制连接；展示回调另核对当前 UI Bot，不能把一 Bot 的正文投到另一 Bot。

## 执行回执

[invocations](../satellite/invocations.py) 的 receipt 校验 instance/tool/offer/lease/到期/spec/schema；refresh 只续同一 live offer 的 expiry，不将冻结调用悄然换绑新设备。PCUse/个人Chrome的 scope/control 通过 [execution ContextVar](../../../execution/desktop/context.py) 传输，而非从模型参数拼可信身份。

派发在入队前及 sender 真正发送前检查撤销、pending仍当前、租约仍有效；队列满/发送前超时/失效返回 `unavailable_before_dispatch`。`send_started` 在 WebSocket 发送开始前置位；一旦可能发出，即使没 ACK，断连或超时也为 `execution_unknown`，不能说“未执行”或盲重发。`accepted/running` 只标记已接收，终态必须取 result。回执核对 invocation、connection、instance、lease、offer、tool；旧连接或迟到到已移除 pending 的结果不覆盖新调用。发送后收到的真实成功保留，即使当时 scope 已撤销，撤销不抹去已发生的副作用。

普通设备 data 做有界字段/文字脱敏；PCUse/个人Chrome经[专用清洗器](../../../execution/desktop/media.py)保留有界 AX/截图/标签回执。截图 base64 是私有传输载荷，成功后由[材料接入](materials_and_petdesk.md#附件与屏幕)消费，不直接写公共反馈。打开网页的成功只证明系统已打开，不证明读取了内容。

进程查询的原生事实归 [processes](../../../../desktop_pet_next/src-tauri/src/native_system/processes.rs)：完整枚举后按进程名不区分大小写筛选、按 PID 排序并分页，不把首屏当全部；终止需同步权限并等待实际退出确认，未确认不宣告成功。后端[设备权限](../../../tools/execution/permissions.py)仍独立核可信请求人、策略和具体审批，在线或拿到 PID 不授予终止权限。验证见 [device repair](../../../../tests/test_desktop_device_repair.py)、[process](../../../../tests/test_execution_satellite_process.py)和[terminate](../../../../tests/test_execution_satellite_terminate.py)。

## 展示交付

[DesktopTurnEventRelay](../delivery/events.py) 给白名单事件附 stream_id、递增 sequence 与会话/profile/角色身份；恢复事件保留 run/epoch/revision 和安全阶段字段，不公开控制 token 或路线引用。进度发送失败抛错，停止继续执行下一步；`final_presentation` 封装 final+stream_end 并关闭本流。scope 撤销后禁止继续正文/效果，控制终态可暂存至作用域退出；终态传输失败保留原模型/工具/取消异常。

[process_background_desktop_turn](../turns.py) 从共享 Agent 流转发进度，最终展示仍使用原演出策略。普通卫星路径的 [deliver_agent_frame](../satellite/frames.py) 绑定 Bot、connection、instance、lease 和 delivery ID，等待1–15秒窗口内对应 ACK；只接受 `queued`。该成功证明客户端收下入队，不证明文字已显示、音频播放或文件已打开。超时/断连/取消保留具体失败，旧 lease ACK 无效。

持久工作台的[发送器](workbench.md#持久交付)写展示事件，不依赖窗口在线。共同完成派发与回执仍归 [Agent completions](../../../agent/completions/dispatch.py) 和 [jobs/completions/delivery](../../../jobs/completions/delivery.py)；内部 Agent 消息的已读/消费另由消息服务记录，不能拿上述展示回执代替。

## 播放器控制

[LocalMusicControlService](../music_control.py) 限 desktop_pet，按 profile/session/character/invocation 身份复用 pending 和最多128条完成缓存。命令有 operation ID/过期时间，经当前 Bot 展示通道送达；客户端先 `claim`，核对未开始、未过期、未撤销，然后回报实际执行结果。重复 claim 或未 claim 的结果拒绝。

展示 queued ACK 后仍等待播放器回执；传输/执行结果超时返回 `execution_unknown`，失败原因不改写为已播放。歌曲/共听/歌词状态归[音乐服务](../../../music/README.md)，系统媒体工具归执行层；本服务只维护该次播放器请求与真实确认。

## 验证

- [completion_satellite_cancellation](../../../../tests/test_completion_satellite_cancellation.py)：入队后撤销阻止发送、发送无ACK仍未知、断连前后区别、撤销后真实结果保留。
- [satellite_receipt_renewal](../../../../tests/test_satellite_receipt_renewal.py)、[execution_satellite_process](../../../../tests/test_execution_satellite_process.py)：同offer续租和执行回执契约。
- [desktop_background_progress](../../../../tests/test_desktop_background_progress.py)、[local_music_control](../../../../tests/test_local_music_control.py)：进度失败、终态、播放claim与实际回执。
