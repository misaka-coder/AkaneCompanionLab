# 托管会话、观察与动作事实

返回[浏览器地图](../README.md)。主要实现为 [runner](../managed/runner.py)、[sessions](../managed/sessions.py)、[lifecycle](../managed/lifecycle.py)、[execution](../managed/execution.py)。

<a id="sessions"></a>
## 登录共享与任务页面

工具层 [browser_lifecycle.py](../../tools/handlers/web_browser_runtime/browser_lifecycle.py) 在读、写和续读选择 runner 时用 CapCore 的真实 actor 主人判断：主人进入单一共享持久运行器，其他用户进入按 profile/session 隔离的临时运行器。控制动作仍经过工具审批。

- 实例资料目录为 `config_base_dir/browser_profiles/managed`，跨主人会话和后端重启复用 cookie/localStorage；各 Bot 数据根隔离，系统 Edge/个人 Chrome 的资料不属于此目录。目录存在不等于站点仍登录，session cookie、站点过期与风控由站点决定。
- `launch_persistent_context` 使用指定 channel；目录占用/启动失败返回固定安全码，保留浏览器原生目录锁，不换 channel 或临时目录来冒充成功。正常关闭先 `context.close` 再关闭 browser，使持久数据落盘。
- 持久 runner 不参与临时会话 TTL/容量淘汰；能力探测使用独立临时浏览器。runner 以单线程 executor 串行执行 Playwright，竞争调用者只提交请求，身份绑定和页面切换在 owner thread 内完成。
- 任务页面键为父 `profile_user_id/session_id` 加可信 `agent_id`，主角色使用空 Agent ID。不同任务共享登录 context，各自保留选中页；最多八个 inactive 选中任务页，此容量不计 popup 切换时保留的 source 页。
- 切换任务清空观察/冻结快照并更新 page ID/文档代次，返回旧任务后重新观察。Agent ID 只选页面，下载与权限仍归父会话。
- 页面监听用弱引用集合去重，在建立时捕获下载/对话框归属。非当前页面 dialog 默认 dismiss，不能消耗当前动作的 accept 策略。托管点击发现 popup 后可以切换运行器当前页；这与个人后端只报告 `discovered_tabs` 的行为不同。

验证：`test_managed_browser_profiles` 覆盖共享串行、临时淘汰、启动/占用/重开、cookie、工作 Agent 页面及迟到下载；`test_managed_browser_boundaries` 覆盖生命周期和动作事实。

<a id="observations"></a>
## 冻结观察与目标绑定

[reading](../managed/reading.py) 取得本次 raw AX，[observing](../managed/observing.py) 用同一次捕获构造返回视图和 [targets](../managed/targets.py) 的完整目标签名，随后在 finally 清空临时 raw 串。[ObservationStore](../observations.py) 保存有限 TTL/容量的观察、截图及不透明目标摘要，不保存活 ElementHandle；[BrowserPageResult](../managed/models.py) 分别承载动作和观察状态。快照续读由冻结缓存与 [paged_reading](../../paged_reading.py) 分页，不重放点击、滚动或重新读取网页。

- ref 只解析 AX role 行 annotation，不把名称、text、URL 内的字面 ref 当引用。签名包括目标自身 role/name/state/value、链接和选项，generic 容器背景正文不保证全文冻结。属性摘要包含 href、type、只读/禁用/value、选项和 form action/method/target，密码不取值。
- 每文档随机命名空间加 WeakMap 节点编号区别 DOM 身份；AX 后紧接采集属性摘要，不声称 AX/DOM 是跨接口原子快照。
- 语义输入前复查 TTL、代次、同文档、frame/scope、原 DOM 身份与当前语义/属性；无关计时器或播放器子树变化不等于目标失效。同 URL 重载仍是新文档。
- 校验成功后固定 ElementHandle 执行动作并 finally dispose，执行时不重新用 CSS/nth 绑定另一节点。候选编号来自同一冻结列表；无目标 press 校验跨 frame/shadow 焦点链及原叶子签名，BODY/HTML 只支持未限制 scope 的文档按键。
- 坐标校验保留更严格的全页 revision、文档、TTL、视口几何、密码遮罩与局部像素检查。文字语义可继续使用不等于旧坐标也可用。

验证：`test_managed_browser_targets` 的同次捕获、目标替换、表单状态、伪 ref、frame/shadow/focus 用例；`test_browser_page_hybrid_observation` 的坐标与截图；`test_browser_page_paged_snapshots` 的冻结续读。

<a id="execution"></a>
## 批次、重试与取消

`_perform_action` 在进入实际效果调用前标 `unknown`，正常返回才记 `executed`；动作已完成但观察失败时保留执行事实。自动恢复仅限 execution 中列明的 navigate/read_text/current/snapshot/screenshot/elements/download_status，且必须 `browser_closed` 与 `action_state=not_started` 同时满足，最多重试一次。

`run_actions` 最多六步：预绑定初始观察里的目标节点，每步执行后保存独立回执；失败、dialog、主/frame 文档变化、page ID/代次变化或不完整观察停止余下步骤。后续自动观察不会认领替换节点；后一步未开始不覆盖前一步已执行事实。

runner 批次等待超时会设置 stop_event，后续步骤在边界检查时停止；不能据此证明当前浏览器调用已取消。shutdown 以有界等待把关闭排回 owner thread，即使等待到期也保留排队清理，不在调用线程抢关。未知副作用先读当前状态，不重放已完成或未知动作。

验证：`test_browser_extended_actions`、`test_managed_browser_boundaries`；重试范围和等待期限修改时同时核对工具执行适配。

<a id="downloads"></a>
## 下载状态与交付

[downloads.py](../downloads.py) 清理文件名、跟踪实际保存/取消/失败，并在配置了 Attachment Inbox 时执行登记及 mark_ready。登记失败保留失败，不能以文件已经落盘代替材料 ready。独立 runner 未配置材料服务时可保存到下载目录并标 completed，但没有材料 handle，不表示已经登记或发送。

runner 的 `get_download/latest_download` 按父 profile/session 过滤；动作前后只比较本次会话的下载，迟到事件按监听捕获的原会话入库。浏览器关闭会取消待下载记录；失败/取消原因保留在记录中。工具结果里的材料 handle 供后续发送使用，实际交付归渠道 delivery；临时观察图与显式截图制品由工具层分别处理。

验证：`test_browser_resource_loop`、`test_managed_browser_profiles`，检查保存、材料登记、迟到事件和取消分别报告真实状态。
