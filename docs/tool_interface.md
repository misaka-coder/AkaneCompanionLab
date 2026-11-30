# 工具接口入口

当前工具不由本文复制一份静态目录。工具名称、来源、参数和能力是否可用，以实际已发布选择及执行时准入为准；展示、加载说明或冻结schema不授予调用权限。

## 当前说明归属

- [工具开发地图](../companion_v01/tools/README.md)：按职责找定义、接线和验证入口。
- [契约与协议](../companion_v01/tools/docs/contracts_and_protocol.md)：ToolSpec、内部Typed调用、真实Native载体和配对ID；模型正文中的JSON不成为执行入口。
- [选择、展示与执行绑定](../companion_v01/tools/docs/exposure.md)：resident/on_demand/catalog_only、普通偏好next_rebuild、集合或契约变化next_request、按需路由与当前授权复核。收起不等停用，已知合法ID可经受控调用，但未准入调用仍须拒绝。
- [结果与完成消费](../companion_v01/tools/docs/results_and_completion.md)：工具返回、任务终态、模型消费、文件登记、渠道投递与用户收到分层；取消请求不等已停止，也不撤销已经发生的副作用。
- [模型工具与反馈用法](reference/tool_model_feedback_v1.md)：材料/源码选择、长结果回读、revision和短引用。
- [插件作者入口](plugin_development_workflow_v1.md)：插件能力走公开SDK与实际宿主装配，不按早期宿主handler清单恢复旧实现。

## 工具退役评估

“Shell技术上可以做”不足以退役工具。拟删除时须核对实际调用点与可复现证据，确认无独有用户可感知能力、审批/安全/设备路由边界、句柄生命周期或表现层交付职责；无仍需该入口的宿主调用者，模型仍能取得等价必要信息，且无需维持第二套兼容实现。迁移到Skill或插件并不自动消除这些职责。

这里是评估维度，不是一份永久保留或强制退役名单。具体owner与替代须由当前模块、实际注册和测试裁决；冻结历史不要求退役handler继续存在，也不授权恢复旧入口。

## 历史

[早期接口快照](archive/tool_protocol_presentation/tool_interface.md)保留原265行目录与当时退役判断；mode packs、旧记忆/材料名称、宿主文档媒体职责及早期浏览器动作数量均只供追溯，不是当前公共契约。[2026-10-31轨迹核查](archive/project_tool_usability_202610/tool_trace_usability_review_20261031.md)保留旧失败与当时修正，不能当作全仓、生产模型或交付验收。
