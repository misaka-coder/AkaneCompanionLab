# 个人 Chrome 会话、标签与未知效果

返回[浏览器地图](../README.md)。宿主入口为 [personal/backend.py](../personal/backend.py)，连接、标签、观察和原操作台账由 [Rust personal_browser](../../../desktop_pet_next/src-tauri/src/personal_browser/mod.rs) 持有。

<a id="dispatch"></a>
## 可信派发与设备控制

`PersonalBrowserBackend.execute` 先规范化参数并核对真实主人身份，再读取设备 receipt；无可用 receipt 返回离线。它按父 profile/session 临时设置 `dispatch_scope`，经过 [共用派发](../../execution/desktop/dispatch.py) 和 broker/satellite 到设备，finally 恢复 scope。效果动作有 prepare/execute 与输入租约，两阶段并非执行两次。

连接后沿用 `browser_session_id/device_epoch`，设备 scope、epoch、互斥及明确停止共同限制控制。个人浏览器不以全局鼠标键盘活动安静期作为准入条件；PCUse 的活动代次中断由其设备实现处理。两种控制器切换须 handoff 并重新观察。

设备控制中心可经本地控制桥检查/断开连接；检查只暴露连接状态、安全错误码和标签数，不向模型泄露页面证据或代替动作授权。Chrome 许可等待超过初始十秒时继续同一连接器/请求；停用、断开或 epoch 变化使旧代检查失效。停止期间可只读观察，新的效果动作须本地恢复。运行中的效果遇到 stop/disconnect/代次变化仍保留 `executed` 或 `unknown`，不能改写成可重试的未执行。

<a id="contract"></a>
## 动作契约与标签归属

[personal/contracts.py](../personal/contracts.py) 定义私有 `browser_page_personal` transport，公开模型入口是 `browser_page`。当前 spec `1.3.0`/schema `3`；动作、schema、版本和 hash 与 [公开定义](../../tools/definitions/browser.py) 及 Rust `valid`/`SCHEMA_HASH` 同步，设备 offer 必须匹配。

- connect 之后操作带会话/epoch。select_tab/close_tab 需要 tab_id；scroll/click/fill/press 需要 observation_id；navigate 和 new_tab 不需要另一页面的观察。输入文本仅单行，参数不能跨后端混用。
- `new_tab(url, request_key)` 一次创建并导航，稳定 key 在原生台账分阶段去重；`status(request_key)` 只读原创建回执。超时未知沿原 key 查状态，不换 key 重建。key 仅 new_tab/status 接受，模型传入字段本身不授予归属。
- 仅会话确认创建的任务标签可关闭。点击后的 `discovered_tabs` 只表示新发现，不证明创建来源、不自动认领或选中。disconnect 留下 Chrome 和标签；已确认新建但随后观察失败仍保留 tab_id/执行事实。
- 新建、关闭和导航均走效果动作授权；设备还验证所选页面及 URL 的公开性，浏览器内部页面和私有地址不在当前后端范围。

<a id="observations"></a>
## 冻结阅读与截图

默认 text：snapshot 返回 AX 结构，elements 列语义控件，read_text 返回带 ref/状态的 AX 文字，结构与文字不重复展开。设备 [observation.rs](../../../desktop_pet_next/src-tauri/src/personal_browser/observation.rs) 从一次冻结捕获生成各视图；续读沿缓存行，不重新遍历页面。

宿主 `_result` 保留 view/complete/next_cursor，用原 action、会话和 epoch 生成完整 continuation，同时写入正文与 ToolFollowupEnvelope；动作后分页不重放动作。cursor 仅 snapshot/elements/read_text 接受；普通新观察会替换旧捕获。

screenshot/visual 独立采已选页面像素并核对前后 URL，不以前置 AX 成功为条件；结果 `input_ready=false`，不能冒充新的元素 ref。hybrid 保留 AX 与可选截图，图像失败报 partial，主请求截图失败则失败。设备截图经 [execution 媒体适配](../../execution/desktop/media.py) 作为临时模型图像，授权字段从模型结果剔除。语义动作复查同文档、已展示稳定 UID 和目标语义，而非要求整棵树无变化。

<a id="unknown-effects"></a>
## 超时与恢复事实

原生总预算二十四秒，普通 RPC/主截图最多八秒，可选 hybrid 截图最多四秒；共用 dispatch 每阶段三十秒。超时保留连接和未决 RPC，下一只读请求排空；未知效果不自动重发。迟到完成以有界 `connection_recovery` 单独反馈，它不是新读取的结果，也不把原未知回执直接改为成功。

Rust 操作台账按 scope/epoch/调用身份保留已执行和未知事实；停止、断连或会话代次变化后的迟到回执不可恢复控制权。观察失败和动作失败分别报告，恢复从状态/观察开始。

## 验证入口

- `test_personal_browser`：主人检查先于设备读取、参数隔离、scope 复原、完整 continuation、临时图片及已执行但观察失败。
- `test_personal_browser_tabs`：双阶段派发、稳定 key、任务归属及 Rust hash；`test_computer_use_permissions`、`test_computer_use_transport`：共用作用域和授权。
- Rust `personal_browser` 的 session/tabs/mcp 隔离测试：停止期间只读、创建超时同 key 不重建、未决 RPC 排空、主截图与可选截图差异。真实 Chrome、连接 UI 与许可验收入口见[桌宠地图](../../../desktop_pet_next/README.md)。
