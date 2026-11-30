# 共享养成开发地图

本目录负责身体、关系、账户、库存和养成动作。QQ 命令/图卡/发送、桌宠 HTTP、模型执行分别由渠道、路由和 Agent 承接。存档事务、历史数据兼容和商品编辑见[持久化与商店](docs/persistence_and_shop.md)。

## 装配与回合

[engine.py](../engine.py) 按实例开关装配一个 [CareModulePort / CareRuntimeStore](runtime.py)，将端口和角色资源交给 [CareFeature](feature.py)。Store 以静态 mixin 组合业务方法，共用实例 `RLock`、路径和已提交状态；Feature 每次接收已验证 scope，不保存跨回合身份。关闭端口时不创建或读取 Store，桌宠另检查角色 `care.enabled`，服务角色跳过聊天养成。

| 交接 | 行为与约束 |
| --- | --- |
| [回合准备](../agent/turns/preparation.py) → `prepare_turn` | 普通角色获取当前桌宠/QQ 快照；工作 Agent 跳过。快照异常/缺失、模块关闭或服务角色时清除不能核实的 `desktop_care/care_state`，保留消息和其他上下文；不补默认余额/身体值，失败诊断仅记异常类型。 |
| [回合终局](../agent/turns/finalization.py) → `settle_turn` | 非工作 Agent、非 speculative voice 参与结算；瞬时失败、刻意静默、受抑制通知及服务角色跳过。使用本轮 source/trace 事件 ID；中途工具汇报不是另一完成回合。 |
| engine 桌宠公开方法 → Feature | [desktop_pet 路由](../routes/desktop_pet.py) 处理请求、来源验证接入、线程执行及 HTTP 错误，engine 通过 `desktop_care_scope` 提供可信范围。组件缺省返回 disabled/not_configured，不另建状态。 |

[turns.py](turns.py) 在一次事务内扣精力、加聊天奖励、更新关系锚点/好感并消费本轮已看到的阶段提醒。QQ 每轮耗精力 1、奖励金币 1；桌宠按角色配置区分普通/主动回合，投喂互动回合精力成本为 0。亲密度增量限制在 -5…5，总值限制在 0…100；模型 `state_request` 是请求，不是已提交结果。成功结算才返回 `care_state`；保存失败返回 `care_state_error=care_settlement_failed`。

## 身份与状态

[context.py](context.py) 只转换来自[私人会话身份服务](../conversation/private/README.md)的可信作用域，不认证主人或采信请求文字中的自称。[state.py](state.py) 定义以下归属；[client_state.py](client_state.py) 将其投影为客户端快照和桌宠临时操作视图，再按相同键提交。

| v3 状态 | 归属 | 内容 |
| --- | --- | --- |
| `bodies` | 角色 → 会话 | 饥饿、精力、衰减进度 |
| `relationships` | 角色 → 会话 → 成员 | 亲密度、互动锚点、待消费阶段提醒 |
| `accounts` | 角色 → 用户 | 金币、兑换额度、赛钱、库存、签到/供奉、桌宠工作/补贴/回执 |
| `economies` | 角色 | 神社总额 |
| `care_events` | 动作事件 ID | 有界去重回执、冷却查询依据 |

同一用户在同角色不同会话的钱包和库存共用，身体/关系按会话分开；群成员账户并非全群共享。通过主人绑定验证后，同角色主人 QQ 私聊和桌宠映射到 `master` 身体/关系会话，使用 `qq:<id>` 账户。群聊、其他私聊、未验证桌宠及不同角色保留独立范围；未绑定桌宠会话键由 profile/session 生成。共享账户直接采用已有 QQ 权威，旧桌宠状态不能覆盖它。

[config.py](config.py) 规范化角色配置、旧客户端状态与工作任务；[catalog.py](catalog.py) 提供默认阈值、商品/节日及数量上限，角色声明读取见[声明解析边界](../characters/README.md#pack-declarations)。状态更新采用经过时间而非后台计时任务：QQ/共享身体使用饥饿衰减与精力恢复（不足一分钟跳过、最多计 48 小时、保留小数），独立桌宠按角色配置累计饥饿小数。阶段变化记录 `pending_tier_event`，卡片读快照不消费；完成回合只消费与已看到内容相符的提醒。

## 动作与实际回执

| 改动目标 | 实现及交接 |
| --- | --- |
| QQ 购买、发放、投喂 | [inventory.py](inventory.py)：买入扣兑换额度并增加库存，不应用身体效果；消费库存才更新当前会话身体/关系。支持存入库存的效果与元数据快照，直接投喂才设置首次投喂锚点。 |
| 桌宠购买、投喂、工作、补贴 | [desktop_actions.py](desktop_actions.py)：购买扣金币；投喂读取当前货架与库存；工作开始持久化到期时间/奖励，结算需已到期；补贴检查余额和冷却。 |
| 金币、赛钱、捐献、即时购买 | [economy.py](economy.py)：账户与角色经济计算，赛钱同时维护额度及回执。 |
| 签到、供奉、戳一戳、抽签 | [rewards.py](rewards.py)、[interactions.py](interactions.py)：每日/连续奖励、供奉库存效果与奖励提交、互动冷却和事件去重；QQ 负责事件准入及文本。 |

[QQ care](../channels/qq/commands/care.py) 按季节/节日筛选商品；[commerce](../channels/qq/commands/commerce.py) 准备角色、会话、操作人、物品与事件 ID，调用同一运行实例后组织结果、互动请求和图卡。重复购买/投喂返回 duplicate，不描述第二次扣款或消耗。[presentation.py](presentation.py) 的 `format_care_feed_prompt` 只把已经执行的效果、当前状态和事实整理为聊天/记忆正文，由 QQ 与[场景动作](../scene/actions/service.py)共用。绘图与真实发送仍归[QQ 渠道](../channels/qq/README.md)，Store 成功不代表客户端已收到。

[场景 CarePort](../scene/adapters/care.py) 同样使用宿主端口与角色配置，但当前 snapshot/action 直接采用 profile 默认养成会话，未传入 engine 桌宠入口的主人 scope。场景共享商品写入，不因此拥有相同身份映射；具体契约见[商品与场景](docs/persistence_and_shop.md#商品与场景)。

## 提示与快照

[prompt.py](prompt.py) 声明 `state_request/care_runtime` 块及 ID，[PromptBlockRegistry](../prompts/blocks.py) 登记，[profiles](../prompts/profiles.py) 在关闭养成时按 ID 省略；通用模式和工作 Agent 自由文字保持原文。[materials](../prompts/context/materials.py) 仅在没有显式模式且采用历史 persona 自由文本、同时关闭养成时调用兼容筛选；这种历史文本缺乏结构化边界，匹配不能保证任意自定义文字无损。

[回复规范化](../replies/normalization.py) 调用 `normalize_state_request` 规范 affinity/空值，不执行结算。[snapshot_context.py](snapshot_context.py) 从已有快照生成档位、时间阶段与互动锚点说明，[desktop 提示](../prompts/context/desktop.py)负责装配；认识日期/天数归[记忆 metadata](../memcore_integration/writes/metadata.py)，不由养成 `first_seen_ms` 重算。快照 `source/authority=care_runtime` 是协议值；亲密度影响角色表达，不改变身份和权限。

## 验证入口

| 范围 | 测试 |
| --- | --- |
| 组件开关、失败清理、scope 与终局顺序 | [test_care_feature](../../tests/test_care_feature.py)、[test_turn_mainline_contract](../../tests/test_turn_mainline_contract.py)、[test_agent_session_runtime](../../tests/test_agent_session_runtime.py) |
| 状态、时间、动作与关系档位 | [test_care_runtime](../../tests/test_care_runtime.py)、[test_care_conversation_ownership](../../tests/test_care_conversation_ownership.py)、[test_care_owner_binding](../../tests/test_care_owner_binding.py) |
| 事务、商品和图片 | [专题验证](docs/persistence_and_shop.md#验证入口) |
| 声明提示、快照事实、非养成字段 | [test_care_prompt](../../tests/test_care_prompt.py)、[test_prompt_fact_ownership](../../tests/test_prompt_fact_ownership.py)、[test_prompt_builder](../../tests/test_prompt_builder.py)、[test_final_response_contract](../../tests/test_final_response_contract.py) |
| QQ 命令、卡片与渠道货架 | [test_qq_commands](../../tests/test_qq_commands.py)、[test_qq_care_cards](../../tests/test_qq_care_cards.py)、[test_qq_commerce_cards](../../tests/test_qq_commerce_cards.py)、[test_character_pack_qq_mode](../../tests/test_character_pack_qq_mode.py) |
| HTTP 与真实本地入口 | [test_backend_route_modules](../../tests/test_backend_route_modules.py)、[test_multi_bot_desktop_routes](../../tests/test_multi_bot_desktop_routes.py)、[test_backend_hotpath_worksets](../../tests/test_backend_hotpath_worksets.py)、[smoke_core_backend](../../scripts/smoke_core_backend.py) |

按改动选择 `python -m unittest tests.<模块名>`，覆盖关闭、保存失败重试、重复动作、切换会话/角色、主人共享及非主人隔离。源码更新的运行生效方式见[运行更新指南](../../docs/source_to_runtime_update_v1.md)；真实 QQ/桌面/声音/模型交付需对应环境验收。
