# PCUse 开发地图

本目录负责电脑操作的模型动作协议、流程校验、完成事实和模型呈现。[共享桌面执行层](../execution/README.md)负责准备/审批/派发、可信作用域和临时图像处理；[桌面 satellite](../channels/desktop/README.md)负责连接与回执；[原生 computer_use](../../desktop_pet_next/src-tauri/src/computer_use/mod.rs)拥有窗口、观察、输入和流程状态。

## 按问题找入口

| 要改什么 | 先读 | 交接与核对 |
|---|---|---|
| 动作字段、指南或参数诊断 | [contracts.py](contracts.py)、[validation.py](validation.py) | [工具定义](../tools/definitions/desktop.py)消费同一 spec；[参数准备](../tools/execution/preparation.py)保留结构化诊断 |
| 多步流程声明或条件 | [workflow_contract.py](workflow_contract.py) | 原生执行解析真实目标并维护步骤进度 |
| 权限、预检查、具体步骤审批 | [dispatch.py](../execution/desktop/dispatch.py) | 权限 helper、审批 store、broker 与 satellite |
| 作用域、设备代次或窗口/观察失效 | [context.py](../execution/desktop/context.py)、[原生 session.rs](../../desktop_pet_next/src-tauri/src/computer_use/session.rs) | 可信身份由调用方 set/reset，设备端验证绑定与控制租约 |
| 截图丢失、像素进入历史 | [media.py](../execution/desktop/media.py) | 工具后续图像输入与 satellite 结果处理 |
| 输入已发出但状态或反馈失真 | [outcome.py](outcome.py)、[presentation.py](presentation.py) | 保留执行、观察和传输状态各自事实 |
| 程序输出类型或按需操作手册 | [result_contract.py](result_contract.py)、[pc-use](../../skills/pc-use/SKILL.md) | `_satellite_result` 发布原始对象；handler.required_skills 原子加载手册 |

## 调用链与状态归属

工具定义 → 参数准备 → [工具桌面执行](../tools/execution/desktop.py)绑定当前用户/会话与执行凭据 → 共用 dispatch → [broker](../execution/broker/service.py) → [satellite](../channels/desktop/satellite/invocations.py) → 原生 computer_use。作用域和派发控制的 ContextVar 由共享 `execution/desktop/context.py` 持有，个人 Chrome 与 PCUse 共用 dispatch/media；窗口会话和流程检查点留在设备端。

返回时 satellite 使用 media 整理允许的设备字段；工具桌面执行的 `_satellite_result` 调用 `complete_outcome` 合并传输与设备事实，再经 media 分离临时像素与历史正文，通过 presentation 生成模型反馈。dispatch 在流程停于具体审批步骤时也使用 presentation，保留已经完成的步骤和最后观察。

## 动作协议与诊断

- `COMPUTER_USE_TOOL_SPEC` 声明模型输入和动作字段；`argument_error` 依次使用 schema、形状/文本和流程校验，返回首个 `path/reason/expected` 诊断。`normalize_arguments` 仅在校验通过后复制参数，保留调用者引用意图。
- 诊断只输出声明字段名；未知字段使用 `<unknown>`，提交值不进入诊断。`validator_internal_error` 表示校验器异常，应与参数错误区分。
- `type_text` 非空，`set_value` 可用空串清空；两者均为单行，拒绝 CR/LF/Tab/NUL。`read_element` 使用专用字段集合，其余动作按动作表接受 `mode`。
- `run_actions` 为 1..6 个视觉子动作，会话/观察/截图只在外层传递，子动作沿单步规则校验；`run_steps` 为 1..12 步，每步有 `action` 与 `expect`，按动作及条件种类核对字段。流程声明校验与实际控件解析、授权分别在契约层和执行层完成。
- 输入 schema 的说明文本也参与哈希。修改后同步[设备 protocol.rs](../../desktop_pet_next/src-tauri/src/computer_use/protocol.rs)的 `SCHEMA_HASH`，使用 `ComputerUseTests.test_rust_contract_hash_matches_host` 验证两端一致。
- 输出 schema 同样参与哈希；1.5.0/schema 6 补全 windows、固定 context_ref、原始 elements、detail、screenshots 元数据及真实 workflow_state/workflow_kind/steps 等字段，未改变输入动作形状。Python 契约与 Rust 元数据须一起构建加载，旧设备不会被当作新契约执行器。

## 租约与观察绑定

- [设备控制租约](../../desktop_pet_next/src-tauri/src/control_lease.rs)按工具、可信 scope、设备 epoch 维护所有权。`desktop_busy` 表示锁忙；其他会话占用使用 `retry_after_ms` 恢复；同一会话跨 PCUse/个人 Chrome 通过 `handoff` 交接。用户接管、显式停止和工具交接分别保留其原因；停止后输入需本机恢复，观察本身不解除停止或授予输入权限。
- 先枚举真实窗口，再用返回的 `window_id/device_epoch` 选窗。原生 session 核验设备代次、作用域、窗口物理身份及观察/几何/前台条件；设备重连或窗口身份失效时按回执重新建立有效选择与观察。
- [原生 context.rs](../../desktop_pet_next/src-tauri/src/computer_use/context.rs)只为实际返回的观察发布 `context_ref`，固定绑定 scope、设备代次、契约、窗口、会话、观察与截图。新观察生成新引用，旧引用保持其原绑定；缓存淘汰、设备或契约换代后返回失效，纯文本观察不能提供坐标截图证据。
- `context_ref` 与完整的会话/设备/观察/截图字段二选一，其余字段仍按动作要求填写。`click/scroll` 的目标在 `element_id` 与截图坐标间二选一；坐标基于该引用实际附图，裁剪/缩放亦按图内坐标。`read_element` 返回只读详情与完整性，保留原观察绑定。
- 原生 `session.rs` 的视觉观察有效期为60秒；`trusted_auto_allow` 不以整窗或目标区域的像素变化否决输入，但仍核验原引用、窗口身份与几何、前台、实际遮挡、坐标范围、设备代次、停止和接管。其他权限模式保留相应像素复核，模型始终按新现场判断效果，不把放宽像素检查理解为可重放旧动作。
- 可恢复的输入前失败在当前许可、scope/epoch及输入代次仍有效时附新观察和新引用；复用流程已返回的图片，不因观察成功覆盖原 `ok/action_state/reason`，捕获失败另留 `observation_reason`。这条自动恢复现场路径不解除停止或吸收用户接管；普通活动后的显式重新观察恢复仍走独立租约校验。`observe.wait_ms` 为0..15000、默认0，等待按25ms以内间隔检查停止/接管/epoch，指定等待的宿主派发留30秒余量，不给普通输入增加固定等待。

## 授权与结果边界

- 宿主每次调用（含 resume）从实际授权主体解析 `trusted_auto_allow/ask_each_time/disabled`，以可信传输元数据传递。模型参数、窗口文字、观察引用与 schema 校验都不是授权来源。
- effectful 派发先 prepare，再核验设备给出的具体 `authorization.binding/required` 和权限策略，必要时匹配当前会话、设备与预览指纹的审批。prepare 后策略变化阻断执行；未来步骤到达真实状态后再审批，获批后用 `resume_steps` 处理剩余步骤，保留完成进度。
- `complete_outcome` 同时保留 `execution_status`、`action_state` 和 `observation_state`。传输声称 succeeded 而缺少完整设备事实时转为 `execution_unknown`；明确派发前拒绝/prepare 阶段可判输入未开始，其他缺失事实按实际动作保留未知。
- `action_state=executed` 只证明输入发出，截图失败不抹去此事实。未知副作用先按 `operation_id/device_epoch` 查询 status 或重新观察，不能重放不确定输入；设备换代后旧操作状态可能不可查。视觉流程 completed 表示动作完成，`verified_steps` 表示 expect 通过，最终任务结论仍需实际结果证据。
- presentation 的 `model_result` 深拷贝并排序字段，`feedback` 生成提示及紧凑 JSON，设备/审批使用原始证据。元素仅合并相邻且列集合相同的行，列式结果更短时才采用，保留树顺序与缺失/null/false 的区别。QQ 的 `message_target` 仅说明收件人，`send_attempted` 仅说明发送尝试，送达需核对同会话新增内容与草稿状态。
- 编排 `.data.elements` 保持原始对象数组，不反解析 columns-v1；像素仍通过临时图像输入交模型，结构化元数据不能代替看图。list_windows 的 offset 每页重新枚举真实现场，按 window_id 去重仍不能宣称冻结/穷尽。完整工作流迁移到绑定的 pc-use Skill；contracts.GUIDE 保留旧导出兼容，不再重复注入工具加载正文。references 与纯本地筛选脚本仍按需读，脚本不直接操作设备。

## 修改与验证

| 修改范围 | 验证入口 |
|---|---|
| 动作/schema/哈希/诊断 | [test_computer_use](../../tests/test_computer_use.py)、[test_computer_use_contract_diagnostics](../../tests/test_computer_use_contract_diagnostics.py) |
| 观察引用与无损呈现 | [test_computer_use_refinement](../../tests/test_computer_use_refinement.py)、[test_computer_use_projection](../../tests/test_computer_use_projection.py)；原生 context.rs 的 scope/代次/固定观察绑定测试 |
| 权限、作用域、凭据与传输 | [test_computer_use_permissions](../../tests/test_computer_use_permissions.py)、[test_computer_use_transport](../../tests/test_computer_use_transport.py)、[test_personal_browser](../../tests/test_personal_browser.py) |
| 完成事实与未知副作用 | [test_computer_use_outcome](../../tests/test_computer_use_outcome.py)：未知输入、预检失败、观察失败保留执行事实、成功回执缺字段 |
| 流程、批次中断与恢复 | [test_computer_use_workflow](../../tests/test_computer_use_workflow.py)、[test_computer_use_visual_batches](../../tests/test_computer_use_visual_batches.py) |
| 设备租约、接管与交接 | 原生 control_lease.rs/session.rs 单元测试；[live_visual.rs](../../desktop_pet_next/src-tauri/src/computer_use/live_visual.rs)实机流程 |
| 工具/satellite 接线与取消 | [test_tool_runtime](../../tests/test_tool_runtime.py)、[test_tool_orchestration_boundaries](../../tests/test_tool_orchestration_boundaries.py)、[test_desktop_satellite_local_capabilities](../../tests/test_desktop_satellite_local_capabilities.py)、[test_completion_satellite_cancellation](../../tests/test_completion_satellite_cancellation.py) |
| 程序原值、字段说明、手册闭包与本地脚本 | [test_computer_use_program_results](../../tests/test_computer_use_program_results.py)、[test_browser_pcuse_skills](../../tests/test_browser_pcuse_skills.py) |

按改动选择检查；原生捕获、AX、输入、真实个人 Chrome、屏幕设备及 QQ 交付需对应环境验收。静态契约和隔离接线测试不能替代真实桌面效果确认。

初版设计、阶段验收及动态页面修正见[浏览器与PCUse历史组](../../docs/archive/README.md#浏览器混合观察与pcuse阶段演进2026-0910)；旧强制审批、像素规则和恢复限制不覆盖本地图与当前实现，旧真实发送也不等于服务端送达或当前模型端到端验收。
