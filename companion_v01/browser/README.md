# 浏览器开发地图

本模块负责托管浏览器运行器、观察与下载，以及个人 Chrome 的宿主适配。[tools](../tools/README.md) 负责公开 `browser_page` schema、输入准备、审批和结果封装；[execution](../execution/README.md) 负责共用设备派发；[桌面渠道](../channels/desktop/README.md) 负责设备连接。

## 按问题找入口

| 要改什么 | 先读 | 状态与交接 |
|---|---|---|
| 托管动作、批次、frame/scope 或扩展参数 | [contracts.py](contracts.py)、[managed/execution.py](managed/execution.py) | 工具输入与 schema 消费相同规则；动作结果与观察结果分别记录 |
| 主人登录复用、任务隔离、线程、关闭 | [托管会话](docs/managed.md#sessions)、[managed/runner.py](managed/runner.py)、[managed/sessions.py](managed/sessions.py) | manager 选 runner；Playwright owner thread 串行绑定真实请求身份 |
| 页面结构、正文、候选、冻结续读 | [观察与目标](docs/managed.md#observations)、[managed/reading.py](managed/reading.py)、[managed/candidates.py](managed/candidates.py) | runner 持有观察和快照；续读只消费已捕获内容 |
| ref、坐标、焦点、批次目标失效 | [managed/targets.py](managed/targets.py)、[managed/actions.py](managed/actions.py)、[observations.py](observations.py) | 原 DOM/语义、文档及 frame/scope 校验；坐标采用更严格像素证据 |
| 短按、限时按住与中点敲键 | [managed/actions.py](managed/actions.py)、[managed/keyboard.py](managed/keyboard.py) | 仅托管 press；原观察与授权不变，所有按住的键在同一次 owner-thread 调用内释放；实测见 `test_managed_browser_keyboard` |
| 下载未登记、迟到回执归属 | [托管下载](docs/managed.md#downloads)、[downloads.py](downloads.py) | 页面监听捕获父会话；材料登记和渠道发送是不同步骤 |
| 个人 Chrome 连接、标签、观察或未知结果 | [个人浏览器](docs/personal.md)、[personal/backend.py](personal/backend.py)、[personal/contracts.py](personal/contracts.py) | 宿主适配 → 共用派发/broker → satellite → Rust 设备执行器 |
| 程序消费、返回说明与按需操作手册 | [result_contract.py](result_contract.py)、[工具结果层](../tools/handlers/web_browser_runtime/browser_result.py)、[browser-automation](../../skills/browser-automation/SKILL.md) | 原生与编排共用正式输出契约；手册由 handler.required_skills 原子联动 |

## 后端与访问边界

- **托管浏览器**由宿主 Playwright 运行，默认可见窗口；`BROWSER_PAGE_HEADLESS` 只改变启动显示方式。Playwright/浏览器二进制是可选依赖，导入结果类型不启动浏览器。主人共享实例专用持久 context；非主人按用户/会话隔离临时 context。
- **个人 Chrome**使用主人已连接的设备浏览器，由原生执行器持有真实连接、标签与观察。连接操作需要设备端许可，宿主适配本身不启动 Chrome，也不因 headless 设置切换为托管模式。
- 托管 URL 入参在 [browser_inputs.py](../tools/handlers/web_browser_runtime/browser_inputs.py) 校验 HTTP(S)、用户信息、敏感 query 和私网开关；候选 URL 的本机/私网分类委托 [network](../network/README.md)，是否允许由宿主 `allow_private_network_urls` 控制。这个输入/候选校验不等同于浏览器所有子资源或重定向的网络沙箱。
- 个人执行器的 `public_url` 另行检查导航、新建与所选页面，拒绝浏览器内部页及本机/私有地址；托管私网开关不会自动扩展个人后端许可。页面内容与候选本身不授予控制动作权限。

## 程序结果与续读

项目静态预览使用托管 `navigate(project_path="index.html")`；[预览路由](managed/project_preview.py) 仅在该任务页响应随机 HTTP `.invalid` 源，不启动服务器，不改变私网策略。工具层按真实调用者当前登记项目解析入口；子资源重新检查项目及文件，拒绝绝对路径、隐藏文件和非静态类型。同源 iframe、Worker、WASM 可用；非安全上下文不提供 Service Worker 等仅限安全上下文的 API。每文件上限 16 MiB（Playwright 需整份响应到内存）；不运行构建或后端。验证：`tests.test_browser_project_preview`。

初页、冻结续页、capabilities 与个人 Chrome 均发布正式 `CapabilityResult`；编排信封 `.data` 为业务值，而非模型说明文本。托管 `.text` 是本页证据、`.candidates` 是安全公开候选（不含内部 target_binding/source_index）；个人 `.elements` 为设备 AX 行。`complete/continuation` 只描述本份捕获是否读完，不保证页面或 AX 全部捕获。续读保留原 `snapshot_id/observation_id`，不调用 runner.run；个人续读保留原 view/session/epoch。错误仍保留原执行/观察事实，不将 executed/unknown 输入解释为可重放。截图像素与登记句柄独立于业务文字。

`browser_page` 通过 `required_skills` 绑定仓库内置操作手册，加载工具或手册均经既有 planner 完整依赖包；脚本只筛选已保存的真实业务值，分页/条件编排示例放在按需 reference，不引入额外动作 DSL 或授权名单。

## 验证与维护

| 修改范围 | 相关 `tests.` 模块 |
|---|---|
| 持久资料、主人共享、目录占用、重开、迟到事件/Agent 页面归属 | test_managed_browser_profiles（含真实本地站点/Edge；`AKANE_BROWSER_TEST_HEADED=1` 可见窗口） |
| 可见/headless、会话关闭、输入与工具接线 | test_browser_page_paged_snapshots、test_managed_browser_boundaries、test_local_request_pipeline |
| 原文输入、iframe、上传、批次及动态目标 | test_browser_input_fidelity、test_browser_extended_actions、test_web_browser_boundaries、test_managed_browser_targets |
| 观察、坐标、截图及材料下载 | test_browser_page_hybrid_observation、test_browser_resource_loop |
| 个人标签、凭据、审批和共用派发 | test_personal_browser、test_personal_browser_tabs、test_computer_use_transport、test_computer_use_permissions；Rust personal_browser 隔离用例 |
| 整体工具调用 | test_tool_runtime、test_tool_orchestration_boundaries |
| 程序观测/冻结续读、真实 V8 与隔离浏览器、手册完整闭包及脚本 | test_browser_program_results、test_browser_pcuse_skills |

修改职责或协议时同步核对 tools/execution/桌面两侧地图；个人传输 spec/hash 与原生版本同步方式见[个人契约](docs/personal.md#contract)。真实浏览器窗口、登录状态、设备控制和生产模型按所改边界实机验收；隔离 HTTP/模型 smoke 入口为 [smoke_core_backend.py](../../scripts/smoke_core_backend.py)。
