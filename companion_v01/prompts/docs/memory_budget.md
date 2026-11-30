# 记忆来源、续传与请求预算

[模块地图](../README.md)描述装配；本篇对应 [memory_projection](../context/memory_projection.py)、[tool_catalog](../context/tool_catalog.py)、[budget](../context/budget.py) 与 history renderer。

## 权威来源与续传

- `prepare_projection` 经 MemCore provider surface 核对当前输入、历史与 source 分组。可见输入按 current_source_id 分段；隐藏宿主/恢复轮读取请求状态的真实 current_memcore_turn_id 作为 active_turn_id，owner 来自 [输入入库](../../agent/turns/input_memory.py)，不根据正文或工具 ID 猜回合。
- 工具说明是独立运行期材料：将 `ClientProtocolContext.effective_mode` 交给 surface，过滤其他客户端及旧压缩代际说明；工具回执折卡与说明存活分别处理。能力目录 base 提升为一份上下文，同代 update 保持时间线位置。移动目录时，历史消息、来源组、思考回放和收卡槽位使用同一组保留索引。
- MemCore 权威不可用时返回安全失败；现有迁移窗口由声明 reason 控制。狭窄恢复要求真实 current_source_id 及宿主提供的 post-user 工具消息，仅保留当前刺激/明确工具续传，并携带投影失败诊断，不推测历史。缺少条件时准备停止，快照不能掩盖来源失效。
- `_split_active_projection_turns` 保留独立材料在批次之间的位置。先按 surface 的 turn/source 排除 working.* 折叠来源和其他回合材料，再对本轮幸存消息补请求期证据；被摘要吸收的内容不恢复成原思考、签名或媒体，工具调用与卡片结果照常保留。
- `_overlay_ephemeral_provider_evidence` 按调用 ID、结果 ID 或文本锚点匹配，即使消息数量相同也不按位置推定。媒体以首个原始文本块为持久锚点，后续图片来源说明不改变匹配；未匹配媒体不叠加。匹配后仍由 [provider_continuation](../../../services/provider_continuation.py)校验完整 batch/carry；未折叠却找不到的签名及参数漂移报真实失败，不丢弃或伪造签名。
- 私有媒体、思考和续传只覆盖本次请求匹配消息，不写回权威历史。修改折叠识别同时核对 [tool_history](../../memcore_integration/projection/tool_history.py) 的 reasoning overlay，保持压缩来源边界。

- `composition.build_tool_card_handoff_turn` 用 MemCore 发布的来源组定位一级承接小结。它在当次捕获的持久消息之后作为单独的参考消息出现一次。工具循环继续或回合关闭时，小结与当时的来源边界一起保留。实际发送时的索引和工具配对由 [模型请求层](../../model_runtime/docs/request_contracts.md)核对。

## 请求输入预算

`fit_context_budget` 估计稳定/动态提示、历史、ephemeral、post-user 与 native schema 的完整输入。预算结合 auto_compact 配置及模型窗口减预留输出；它是请求输入上界，不是扣除历史后的工具余额，MemCore 自有软阈值及跨轮整理策略。

实际超限且投影可读时，`_compact_context` 向 [GenerationRequestMixin.maintain_context_budget](../../agent/generation/request.py) 交接整份 input_token_limit、当前 request/projection 和惰性 finalize 回调。请求 owner 负责实际协议捕获、缓存身份、observer、压缩及刷新接纳；prompts 负责布局，不解释这些私有结构。正常预算路径不额外捕获/维护；失败保留证据，捕获取消沿调用传播。

维护后重新同步曝光/目录、准备投影并重建布局；投影或目录失败明确返回。仍超限时仅裁剪本次视图的完整最旧 provider 历史组，避免拆工具交换，当前用户输入单独保存；真实兼容 raw 路径保留当前 source，逐旧记录裁剪。持久原始记录不重写。`prompt_budget` 回报前后估计、额度、维护尝试和实际裁剪层/数量；估计值不等同远端模型计费或必然接收。

## 历史呈现

[history/assistant.py](../history/assistant.py)负责助手输出紧凑显示、utterances 正文省略与原文恢复；[history/dialogue.py](../history/dialogue.py)负责对话单元、当前输入和普通记忆行。renderer 登记及实际数据迁移归 [MemCore renderers](../../memcore_integration/projection/renderers.py)，最终写入归 [writes/turns](../../memcore_integration/writes/turns.py)，不是提示渲染或发送职责。

回读说明支持终局卡片及工具轮内卡片/阶段摘要；按来源按需展开，保留原文是否实际读取的证据边界。历史格式说明和当前输出协议各自组织，不重复当前模板。

当前助手历史格式由 renderer 常量决定（版本19、`text` 过往发言），不能沿用旧版本7/8紧凑JSON作为当前输出契约。完整原始输出仍由真相源保存；普通读取保持既有冻结payload，显式维护迁移另行准入，不因打开历史就重写。前缀或字符数稳定仅是本地结构事实；实际缓存须用供应商返回的用量核对，未报告缓存字段不作零命中，样本估算不等实际费用。

## 验证

- `tests.test_tool_history_isolation`、`tests.test_agent_model_recovery_runtime`：空轮、隐藏恢复、独立材料与来源缺失。
- `tests.test_provider_continuation`、`tests.test_subagent_engine`：同数量位置变化、插话后签名保留、真实调用缺失/参数漂移和媒体锚点。
- `tests.test_request_budget_handoff`、`tests.test_memcore_request_pressure`、`tests.test_engine_visible_context`：实际布局/额度、压缩后 wire、失败/取消及来源保留。`tests.test_agent_session_runtime` 验证真实工作会话按实报用量收卡，后续工具批次保持同一请求前缀。
- `tests.test_assistant_history_projection`、`tests.test_output_protocol_anchoring`：历史兼容、`<line>` 原样保留与同代际协议切换锚定。真实服务、缓存命中和模型效果另行验证。
