# 模型输入开发地图

这里组织模型实际看到的系统提示、历史、当前输入和业务材料。配置由[configuration](../configuration/README.md)准备，历史由[MemCore 接线](../memcore_integration/README.md)提供；本模块交出 generation context，模型目标/协议编码归 [model_runtime](../model_runtime/README.md)，执行授权与派发归 [tools](../tools/README.md)。

## 按问题定位

| 要改什么 | 实现入口与机制 |
| --- | --- |
| 单次输入阶段、请求契约、诊断 | [assembly.py](assembly.py)、[contracts.py](contracts.py)、[composition.py](context/composition.py)、[diagnostics.py](context/diagnostics.py) |
| 稳定正文、角色/工作身份、QQ/声音协议、Harness 条件 | [指导与材料](docs/guidance_materials.md#身份与指导)、[Harness 编辑说明](harness/README.md) |
| 桌面/音乐/养成/资源/插件贡献及事实单源 | [指导与材料](docs/guidance_materials.md#业务材料与事实单源) |
| 同工具轮材料复用、工具目录发布、项目展示坐标 | [请求生命周期](docs/request_lifecycle.md#材料与工具发布) |
| 目标代际锚定与一级压缩边界 | [请求生命周期](docs/request_lifecycle.md#目标代际锚定与一级压缩边界) |
| 书桌的用户级自定义偏好、变更和逐条重锚 | [工作会话与角色的请求边界](docs/request_lifecycle.md#workbench-preferences) |
| 来源核对、隐藏恢复轮、工具说明、签名/媒体合流 | [记忆与预算](docs/memory_budget.md#权威来源与续传) |
| token 硬预算、请求协调与临时裁剪 | [记忆与预算](docs/memory_budget.md#请求输入预算) |
| 助手历史显示和原文恢复 | [记忆与预算](docs/memory_budget.md#历史呈现) |

## 请求主线与状态归属

[agent/generation/request.py](../agent/generation/request.py) 每次构造 `ContextRequest` → `assembly.prepare_context` → environment → memory_projection → ToolContext → snapshot/materials → projection.prepare_turns → composition/builder → budget → finalize_context。投影或曝光失败沿阶段返回明确失败，不继续伪造完整输入。阶段耗时经 `LocalTimings` 记录。

`ModelContextMixin._prepare_generation_context` 直接绑定 `prepare_context`，由 engine 组合宿主访问方法；contracts 负责输入默认值和纯规范化。frozen dataclass 限制字段重绑，共享 `request_projection_state` 仍由当前 PreparedTurn 的 owner 更新。

| 状态 | 权威与生命周期 |
| --- | --- |
| 角色、人设、资源、活动、声音、养成 | 原业务服务；prompts 读取和呈现 |
| builder/profile registry | engine 持有的实例，按客户端和可信身份选用 |
| 材料、Harness、要求与目标快照 | 当前 PreparedTurn；按各自键和压缩边界刷新 |
| 工具准入/曝光与目录事件 | tools/exposure；提示使用已发布选择，原生 schema 与说明分工 |
| 历史、当前输入来源、摘要、压缩代际 | MemCore；本模块核对并读取 surface |
| 预算与审计投影 | 本次 request；持久历史仍归原 owner |
| 缓存路由、重试及实际命中 | Agent 请求协调与提供商 |

生成循环、插话和恢复见 [Agent](../agent/README.md)，输出解释见 [replies](../replies/README.md)。`finalize_context` 交出请求及安全诊断；prompt_audit_sections 用于检查实际装配，不把诊断拼接字符串当作生产输入替代入口。

## 验证入口

| 修改范围 | 定向检查 |
| --- | --- |
| Harness、身份、结构与渠道 | `tests.test_harness_prompt`、`tests.test_prompt_builder`、`tests.test_response_context`、`tests.test_response_builder_modules`、`tests.test_qq_private_identity`、`tests.test_subagent_engine` |
| 贡献、事实单源与准备开销 | `tests.test_prompt_context_lifecycle`、`tests.test_prompt_hotpath_efficiency`、`tests.test_prompt_fact_ownership`、`tests.test_care_prompt` |
| 材料/工具冻结与真实请求 | `tests.test_tool_turn_prompt_snapshot`、`tests.test_tool_exposure_wire`、`tests.test_tool_cabinet_projection` |
| 桌面房间的无来源活动后缀插槽 | [协作房间增量](docs/request_lifecycle.md#协作房间增量)；`tests.test_collaboration_deltas` |
| 目标锚定与对象引用 | `tests.test_goal_prompt_snapshot`、`tests.test_goal_runtime_integration`、`tests.test_goal_continuation_integration`、`tests.test_model_object_references` |
| 来源、历史、私有续传及预算 | `tests.test_assistant_history_projection`、`tests.test_memcore_integration`、`tests.test_memcore_chat_prefix`、`tests.test_engine_visible_context`、`tests.test_tool_history_isolation`、`tests.test_provider_continuation`、`tests.test_request_budget_handoff`、`tests.test_memcore_request_pressure` |
| 屏幕、播放和声音协议 | `tests.test_desktop_screen_vision`、`tests.test_voice_playback_context`、`tests.test_voice_runtime_production`、`tests.test_line_markup_protocol`、`tests.test_output_protocol_anchoring`、`tests.test_speech_units`、`tests.test_speech_format_tail`、`tests.test_speech_mode_routing` |

按范围运行 `python -B -m unittest <对应模块>`；完整模拟入口为 `scripts/smoke_core_backend.py`。覆盖空材料、不可用、身份切换、重复注入、同轮冻结、显式刷新和失败/取消。结构与字符串检查不证明模型一定遵守文字，也不证明提供商实际缓存命中；提示改写还须审查实际请求内容。真实桌面、音频和远端模型效果须另行验收。
