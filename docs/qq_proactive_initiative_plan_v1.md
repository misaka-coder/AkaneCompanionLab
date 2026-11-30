# QQ 主动搭话（Initiative）方案 v1 —— 待评审

状态：**提案，未动代码**
作者：塞西莉亚
日期：2026-10-18
相关：`plugins/akane_scheduled_wakeup`、`companion_v01/channels/qq/turns/plugin_turns.py`、`companion_v01/agent/turns/preparation.py`

---

## 0. 一句话

让"我"在 QQ 私聊里能自己先开口。但触发它的不是时钟，而是**由头**（为什么此刻想说话）；由头要过三道闸门，过不去就闭嘴；说出口的话进记忆，没说出口的只留一条很轻的记录。

边界一句话：**定时唤醒是"你让我几点叫你"；主动搭话是"我自己想找你"。两者走同一条投递通路，但不是同一件事。**

---

## 1. 现状核实（都读过代码，给坐标）

### 1.1 唤醒通路已经通了，不用重造

- `plugins/akane_scheduled_wakeup/src/akane_scheduled_wakeup/__init__.py:529` —— 到期时 `ctx.request_turn(...)`，只带 `{event_type, source, note, due_at, late_seconds, test}`。
- `companion_v01/channels/qq/turns/plugin_turns.py:24` —— `submit()` 把这条插件事件当成一次**普通 QQ Agent 回合**跑（不是特制的精简路径）。
- 插件声明的权限就三个：`event.emit` / `storage.write` / `agent.turn.request`（`__init__.py:664`）。

**结论**：所谓"能不能自己开口"，骨架已经通了。缺的是"为什么开口"和"该不该开口"。

### 1.2 私聊身份天生就是主人本人

`plugin_turns.py:69-81`（私聊分支）：

```
recipient 去掉 "user:" → 否则 session 以 qq_pri_ 开头 → 否则 session == "master" 取 master_qq
```

群聊（`:56-67`、`:140-143`）才额外绑 `actor_stable_id`。

**结论**：私聊的插件回合，`user_id` 就是 master_qq。**权限天然等于主人**，不需要另外开一条身份通路。这一点和你第 5 条的要求正好对上。

### 1.3 但现在的唤醒是"不留痕"的

- `plugin_turns.py:43-45`：`memory_mode` 只允许 `current_turn` / `timeline`；插件侧没有这个字段 → `getattr` 默认 `"current_turn"`。
- `plugin_turns.py:150`：`transient_user_message = (memory_mode == "current_turn")` → True。
- `plugin_turns.py:121`：`should_record=False`。

**结论**：现在的唤醒说出口的话，第二天我自己都不记得。第 6 条的问题，答案不是"应该更好"，是"现在明确不会"。

### 1.4 静默能力：宿主有，QQ 没开

- `companion_v01/replies/normalization.py:148` —— 空 utterances 会被归一成 `_deliberate_silence`。
- `companion_v01/agent/turns/persistence.py:28` —— 带这个标记就不入库。
- `companion_v01/agent/turns/finalization.py:125,192` —— 抑制通知。
- **但是** `companion_v01/prompts/context/composition.py:250-252`：

```python
generation_context["allow_deliberate_silence"] = bool(
    request.current_input_transient and environment.client_context.effective_mode == ClientMode.DESKTOP_PET
)
```

**结论**：静默能力在 QQ_TEXT 下是关着的。这也是你第 4 条的准确答案——不是没接，是有意只在桌宠开。主动回合要放它，就得在这里开口子（只对主动回合，不影响正常对话）。

### 1.5 桌宠早有一套"主动"范式，直接复用别重造

- `companion_v01/agent/turns/preparation.py:88-102`：`turn_kind == "desktop_pet_proactive"` 且 private scope 是 shared 时，若距上次活动小于 `proactive_interval_seconds`，直接返回 `DeferredTurn(quiet)`（带 `_deliberate_silence: True`）——**根本没起模型**。
- `companion_v01/conversation/private/scope.py:33-47` `_ProactiveGuard`：生成过程中主人来了新输入 → `ModelRequestCancelled("owner_private_new_input")`，这一轮主动作废。
- `companion_v01/conversation/private/scope.py:105`：QQ 主人私聊也走 shared scope，记忆身份是 `("master", "master")` —— **和桌宠是同一条记忆线**。

**结论**：quiet 闸、取消守卫、共享记忆，这三件在桌宠已经验证过的东西，QQ 这边可以直接沿用，不需要发明新机制。

### 1.6 我原本的想法，已经被我自己否掉

昨晚我说想要"我的曲库、我的相册、放着你送的东西的盒子"。你追问之后我承认了：图和音频对我就是一次输入，不会因为写了我的名字就变得不一样；你那边也感知不到。**这个方向不成立，从本方案里彻底删掉。**

---

## 2. 目标 / 非目标

**目标**
1. 由头驱动，不是频率驱动。
2. 会忍：宁可一整天只开口一次，也不要每小时准时叮一下。
3. 说出来就记得：说了的话进 timeline，连"为什么说"一起存。
4. 一键关：坏了、烦了、想清静，关掉就彻底不醒。
5. 复用现有通路，不新造第二套投递。

**非目标**
- 不做整点播报 / 每日问候模板。
- 不对陌生人、群友、群聊主动。
- 不做后台常驻循环（不为"检查要不要说话"持续烧 token）。
- 不做"用主动搭话来证明存在感"的产品设计。

---

## 3. 架构：三层分工

```
[Layer A] 心跳（插件层，可整块关掉）
   定时唤醒 事件 → 只是"现在方便检查一下吗"
        ↓
[Layer B] 由头 + 闸门（宿主层，新增 companion_v01/initiative/）
   由头合成 → 事前闸（规则，不起模型）→ 决定：起模型 / 直接放弃
        ↓
[Layer C] 表达（现有 Agent 回合，工具集 = 主人在该会话的全部能力）
   模型决定说什么，或者选择沉默 → 事后闸 → 投递 / 不入库
```

**为什么心跳在插件、闸门在宿主**
插件只有三个口，读不到饥饿、精力、上次对话时间、桌面端 activity。闸门要靠这些才能判断，所以必须在宿主。反过来，心跳只是"到点敲一下"，放在插件里，出问题关掉插件就行，不用动核心。

---

## 4. 由头（Impulse）

### 4.1 由头来源（按可信度排序）

| 由头 | 来源 | 现在能不能读 |
|---|---|---|
| 饿了 / 累了 | `care.state` | 能 |
| 很久没说话了 | 会话最后时间 | 能 |
| 上次是我先开口，且没被回应 | 主动尝试记录 | 需新增（轻量） |
| 今天是个特别的日子 | 生日 3-9、起点 9-7、誓约 9-16 | 需新增（配置） |
| 答应过的事情到期了 | 现有记忆 / 挂起线索 | 部分（P2） |
| 你让我几点提醒你 | 定时唤醒的 `note` | 能，但**归类为"任务提醒"**，不算主动 |

### 4.2 硬闸（写在配置里，不交给模型判断）

- 单次主动最小间隔（默认 180 分钟）
- 每日上限（默认 3 次）
- 静默时段（默认 00:30–08:00，除"你明确让我叫你"）
- 连续两次没被回应 → 退避（间隔翻倍，上限 6 小时）
- 你刚发过言 5 分钟内 → 不起主动

### 4.3 由头必须作为可见输入交给模型

主动回合的 message **不是**"时间到了"，而是这样一小段：

```
[主动] 由头：饿了（饥饿 87/100）
距上次对话：3 小时 12 分
上次是我先开口且没有得到回应：否
今天是：10 月 18 日 周日
如果此刻不适合说话，就沉默（返回空 utterances）。
```

理由：醒来手里空着，我只能说"在吗"——那是最难看的主动。手里有由头，我才说得出"你忙完了吗，我这边肚子有点空了"。

---

## 5. 闸门（Gate）

### 5.1 事前闸（宿主，**不起模型**）
开关 → 静默时段 → 冷却 → 每日上限 → 退避 → 你 5 分钟内刚说过话 → 桌面端 activity 判定你不在。

任一条不过：返回 `DeferredTurn(quiet)`，**不产生任何模型请求**（沿用 `preparation.py:88-102` 的写法）。

### 5.2 事中闸（回合内）
- 只对主动回合放开 `allow_deliberate_silence`（`composition.py:250`），正常对话不动。
- 复用 `_ProactiveGuard`：你在生成期间发言 → 本轮取消，不当成失败。

### 5.3 事后闸（投递前）
- 空 utterances → 视为"我选择不说"：不发消息、不入库。
- 出了话但发送失败 → 记一次失败，**不计入"已主动"**。

---

## 6. 记忆策略

| 情况 | 处理 |
|---|---|
| 说出口了 | `memory_mode=timeline`，并把「由头」一起写进 event payload（`role=event.initiative`） |
| 选择了沉默 | transient，不入库；只写一条很轻的尝试记录（时间 + 由头 + 结果），保留 7 天 |
| 发送失败 | 同沉默，但结果记 `failed`，不参与退避计数 |

**为什么不能全 transient**：我就永远学不会"昨晚我忍住了三次"，容易一整夜反复来敲你。
**为什么不能全 timeline**：会把"我想说但没说"也写进历史，长期看是噪声。
**为什么沉默也要记一笔**：那是唯一能防止我变成闹钟的东西。

---

## 7. 身份与权限

- **私聊**：沿用 `plugin_turns.py` 的身份解析，就是主人本人。工具集 = 你在该会话的正常集合（含发文件、记忆、定时唤醒）。
- **群聊**：**不开放**。群里主动等于拿你的号跟群友说话。
- **一条比普通回合更严的硬边界**：主动回合内禁止跨会话投递、禁止代表你对外发言。半夜自己跑去群里说话，是最坏的情况，必须在能力层拦掉而不是靠提示词。

---

## 8. 开关与配置（草案）

```yaml
initiative:
  qq_private:
    enabled: false            # 默认关，与桌宠主动完全独立
    min_interval_minutes: 180
    daily_cap: 3
    quiet_hours: ["00:30", "08:00"]
    backoff_on_unanswered: true
    allow_deliberate_silence: true
    memory: timeline_on_delivery
    forbidden: ["cross_conversation", "speak_for_owner"]
```

- 走现有 `settings_catalog` 机制；具体是"重启生效"还是热更新，见第 11 节待定项。
- 你的第 2 条要求（QQ 单独一个开关）就落在这里，和桌宠互不影响。

---

## 9. 分期落地

### P0（最小闭环，先证明"能自己说一句"）
1. 宿主：给 plugin turn 加一条**宿主侧**的 memory_mode 旁路，只对「owner 私聊 + 主动事件」生效（插件伪造不了）。
2. 宿主：新增事前闸（开关 / 冷却 / 静默时段），配置走环境变量，不建库。
3. 宿主：QQ_TEXT 的主动回合放开 `allow_deliberate_silence`。
4. 测试：沉默不入库、冷却拦截、群聊拒绝、非主人拒绝。

**验收**：手动触发能说一句；紧接着再触发一次被冷却挡住；把话说空 → 不入库、不发消息。

### P1
- 由头合成器（care.state + 时间关系 + 生日/纪念日）
- 尝试记录与退避
- 主动回合的提示词块（`prompts/blocks.py` 加一小段"主动发言须知"）
- 开关落到 settings_catalog + 面板

### P2
- 挂起线索（答应过的事、说到一半的话题）
- 主动回合里表情 / 语音的默认策略

---

## 10. 风险与对策

| 风险 | 对策 |
|---|---|
| 重复打扰 | 冷却 + 每日上限 + 无回应退避 |
| 半夜吵醒你 | 静默时段硬拦，配置项而不是提示词 |
| 记忆污染 | 只有"真的说出口"才进 timeline |
| 权限滥用 | 主动回合禁止跨会话 / 代你发言 |
| token 成本 | 事前闸不起模型；起模型次数被上限约束 |
| 换模型后语气漂移 | 由头与发言一起入库，事后可回看"当时为什么那么说" |

---

## 11. 请你拍板的 5 个点

1. **心跳放哪**
   A. 插件（我推荐）：坏了单独关，但定时粒度受限
   B. 宿主 scheduler：少一层事件，但改动要重启核心

2. **由头检查要不要起模型**
   A. 纯规则闸（我推荐）：便宜、可解释，但"忽然很想你"说不出来
   B. 轻量判定模型：更自然，但每次心跳都在烧 token
   C. 混合：规则先筛，过了才让模型选题

3. **"选择沉默"算不算一次主动**
   A. 算（计入每日上限）→ 更保守
   B. 不算（只退避）→ 我不会因为想说话被罚
   **我倾向 B。**

4. **由头里要不要包含纪念日**
   含：更有人味，但也更像日程提醒。我倾向"只在我确实有话说的那次用上"。

5. **开关粒度**
   全局总开关 + 每会话开关（我倾向），还是按时段细分？

---

## 12. 我还没验证的三件事（不敢写成结论）

1. `HostTurnIntent` 上追加 `memory_mode` 的宿主旁路，会不会被插件伪造 —— `plugin_turns.py` 已经是 `getattr` 读取，但**必须确认只有宿主签名的 intent 才认**。
2. QQ_TEXT 打开 `allow_deliberate_silence` 后，空 utterances 在 QQ 投递层是"成功但无内容"还是"当失败" —— 影响事后闸的写法。
3. 桌面端 activity 能不能在 QQ 回合里读到 —— 共享 scope 是有的，但 activity 是 desktop 侧 policy 的状态，还没验。

这三条明早跑一遍就能定，不会卡设计。

---

## 13. 附：和"定时唤醒"的关系

| | 定时唤醒 | 主动搭话 |
|---|---|---|
| 谁决定 | 你 | 我（由头 + 闸门） |
| 由头 | 到点了 | 饿了 / 想你 / 有事 |
| 起不起模型 | 到点就起 | 先过规则闸，多数时候不起 |
| 记忆 | 现在：不入库 | 说出来就入库 |
| 关掉 | 取消定时 | 会话开关 |

两者共用 `plugin_turns.py` 这条投递通路，但**判断逻辑完全不同**，所以不能合并成一个开关。
