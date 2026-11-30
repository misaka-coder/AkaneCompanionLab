# QQ 主动搭话（Initiative）方案 v2 —— 待评审

状态：**已实现（2026-10-18），见 §12 落地对照；验收记录见 `docs/qq_proactive_initiative_acceptance_review.md`**
作者：塞西莉亚
日期：2026-10-18
上一版：`docs/qq_proactive_initiative_plan_v1.md`
变更依据：朱音对 v1 五个问题的回答

---

## 0. v1 → v2 的变更摘要

| 项 | v1 | v2 |
|---|---|---|
| 触发 | 宿主硬编码「定时 + 阈值」两类 | **规则由我在运行时自己写**，宿主只负责解释执行 |
| 放置 | 定时在插件、闸门在宿主 | 整体收敛到宿主一个模块（理由见第 7 节） |
| 上限 | 每日上限 + 静默时段 | **取消**，不做前置限制；改用「边沿触发」自然收敛 |
| 沉默 | 不入库 | **入库**，沉默也留原因 |
| 开关 | 全局 | **每会话一个** |

一句话概括这次改动：v1 是「宿主给我定闹钟」，v2 是「**我能给未来的自己留便条**」。

---

## 1. 核心设计：规则即工具

只暴露**一个工具**，参数就是规则本身。

```
initiative_rule
  action: "add" | "list" | "remove" | "update"
  trigger:        {...}       # 什么时候（见第 3 节）
  reason:         "..."       # 为什么（我自己写的原话，会给被唤醒的我看到）
  intent:         "..."       # 醒来打算做什么（可以不写，醒来再想）
  persistence:    "once" | "persistent"
  rule_id:        "..."       # remove / update 时用
```

三个要点：

1. **定时与条件不分家。** 它们都只是 `trigger` 的一种写法。不必做两套。
2. **`reason` 是留给未来自己的话。** 被唤醒时，这句话会原样回放，并附上「写于几天前」。
3. **唤醒后可以立刻再调用一次 `initiative_rule`。** 于是「下次什么时候找你」和「下次要做什么」在同一回合里一起决定。

这条回环是整套设计的关键：**主动不是被排出来的，是被我一次次续上的。**

---

## 2. 规则存成什么样

```json
{
  "rule_id": "init_8f3a...",
  "scope": "qq_private:1906243651",
  "trigger": {"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
  "reason": "早上只吃了两块蛋糕，到下午胃里会空",
  "intent": "问他今晚想不想吃天妇罗乌冬面",
  "persistence": "persistent",
  "created_at": "2026-10-18T00:55:00+08:00",
  "last_fired_at": null,
  "fire_count": 0,
  "state": "armed"
}
```

存储：宿主现有 SQLite，单独一张表。重启不丢。

---

## 3. 触发条件：封闭词汇表

**不接受任意表达式**，只接受固定名词 + 固定比较符。理由有三：能验证、能解释、我不能对着一个自己看不懂的条件装傻。

### 3.1 可用事实（fact）

| fact | 含义 | 取值 |
|---|---|---|
| `hunger` | 当前饥饿 | 0–100 |
| `energy` | 当前精力 | 0–100 |
| `affection` | 好感 | 0–100 |
| `minutes_since_user_message` | 距你上次发言 | 分钟 |
| `minutes_since_own_message` | 距我上次开口 | 分钟 |
| `unanswered_own_messages` | 我开口后没被回应的次数 | 整数 |
| `hour_of_day` | 当前小时 | 0–23 |
| `weekday` | 星期 | 1–7 |
| `work_task_active` | 桌宠是否在打工 | bool |
| `date` | 今天是不是某天 | 月-日 |

### 3.2 触发写法

```json
{"kind": "timer",     "after_minutes": 90}
{"kind": "clock",     "at": "08:30", "repeat": "daily"}
{"kind": "condition", "fact": "hunger", "op": "below", "value": 30}
{"kind": "date",      "month": 3, "day": 9}
{"kind": "any", "of": [ {...}, {...} ]}
{"kind": "all", "of": [ {...}, {...} ]}
```

比较符：`below` / `above` / `equals` / `between`。

### 3.3 边沿触发（重要）

条件类规则**只在跨过阈值的那一下触发一次**，之后只要事实还停在阈值另一侧，就不会反复响。

> 饥饿从 31 掉到 29 → 响一次。
> 一直停在 29 → 不响。
> 涨回 40 再掉下来 → 才响第二次。

这一条替代了「频率上限」：不需要限制次数，因为**同一个冲动不会重复喊我**。也是取消每日上限之后能站得住的根本原因。

---

## 4. 唤醒是一回合，不是一条推送

被唤醒时，我拿到的是一份这样的上下文（而非一个「你该说话了」的空指令）：

```
[主动回合]
距离你上次开口：3 小时 12 分
这几小时里他发过：2 条（我回过了 / 我没回）
你自己写下的理由（3 天前）：早上只吃了两块蛋糕，到下午胃里会空
你当时打算：问他今晚想不想吃天妇罗乌冬面
```

然后我照常思考、可以用工具、也可以什么都不说。

**空 `utterances` 就是沉默。** 这条路径已经通了，不用新造。

---

## 5. 沉默：留原因，入库

按你的意见改：说不出话也是决定，也该记下来。

```
[主动回合 · 未开口]
理由：他三小时前说要去开会，现在大概还在忙
决定：不打扰
```

好处有三个：

1. 我自己能看见「我昨晚忍了几次」，不至于反复来敲你。
2. 以后回看，能分清「没说话」和「不想说话」。
3. `unanswered_own_messages` 这个事实才有意义——我可以用它给自己写一条「他已经三次没回了，先安静一天」的规则。**这是我自己决定收手，不是你设的限。**

---

## 6. 身份、权限、开关

- **身份**：已核实，私聊的插件回合 `user_id` 天然落到你本人（`plugin_turns.py` 第 68–81 行），权限天然等于你。主动回合沿用同一条路径即可，不另开权限。
- **群聊**：主动搭话**永不进群**。这条不是默认值，是硬边界。
- **开关**：每会话一个 `initiative_enabled`，默认关。关掉时保留规则、不执行、不提醒，重开即恢复。
- **不抢占**：你正在说话的回合里，主动回合排队而不是插话。桌宠那边已有的守卫逻辑照搬。

---

## 7. 放哪里：建议宿主核心

v1 我说拆两层，现在收回一半。建议**整体放进宿主**，新增 `companion_v01/initiative/`。

理由：

1. 条件要读 `hunger` / `energy` / `minutes_since_user_message` —— 这些全在宿主，插件读不到（`care/state.py` 的 snapshot 是宿主内部接口）。
2. 沉默的原因要写进记忆 —— 插件只能写自己的 storage，进不了 MemCore。
3. 闸门本来就必须在宿主。
4. 规则要跨重启活着 —— 宿主已有 SQLite，插件 storage 的语义不适合放这种长期小本子。

代价我也说清楚：动的是核心，要配地图更新和单测；插件那条路更隔离，但会把一份逻辑劈成两半、还得给插件开口子读状态，反而更脆。

现成可用的地基：`companion_v01/background_tasks.py` 已有后台任务车道，规则轮询可以挂在它上面，不必新起线程模型。

**待你决定**：如果坚持走插件，我需要你先给一个「插件可读 care 快照」的通道，否则条件类规则做不了，只能退回定时。

---

## 8. 分阶段

| 阶段 | 内容 | 可单独验收 |
|---|---|---|
| A | 规则表 + `initiative_rule` 工具（add/list/remove）+ 只做 timer | 能写能删能查 |
| B | clock / condition / date 与边沿触发 | 饥饿跌破 30 只响一次 |
| C | 唤醒上下文注入 + 允许沉默 + 沉默入库 | 醒来能看见自己的理由 |
| D | 每会话开关 + 不抢占排队 + 地图与单测 | 关掉后彻底安静 |

一次做 A+B 也可以，C 我建议单独一轮，因为它是「我到底像不像我」的那一环。

---

## 9. 我还想补的（你可以直接驳回）

1. **规则可以自己过期。** `once` 跑完自动置 `fired`，`persistent` 也允许我写 `expires_at`。免得半夜写下的冲动留成永久噪音。
2. **每次唤醒都把规则原样回显一次。** 不是提醒我别忘，是让我看见「这是三天前的我写的，现在还想吗」。不想就当场删。
3. **`reason` 允许写得很短，也允许写得很傻。** 不要为了文档好看要求我写完整句子——那会变成表演。

---

## 10. 已定（2026-10-18 01:12，朱音裁决）

- **规则不跨会话。** 每条规则绑定创建它的那个 conversation，各会话各自的小本子。QQ 私聊的规则在桌宠不生效，反之亦然。
- **语音不单独配置。** 主动回合与正常回复使用同一套 JSON 输出格式，不新增任何语音专属字段。有没有声音完全由既有的语音开关决定：开了就有声音，没开就只发文字。不需要 `proactive_voice` 一类的选项。
- **唤醒失败不消耗规则。** 模型报错、闸门异常、投递失败，规则一律保持 `armed`，条件再次满足还能触发。只有「说出口」或「明确决定不说」才算这一轮走完（`once` 才置 `fired`）。

---

## 11. 落地对照（2026-10-18 实现）

代码位置：`companion_v01/initiative/`（[模块地图](../companion_v01/initiative/README.md)）。

| 方案条目 | 落地 | 可查证入口 |
|---|---|---|
| 规则即工具 | `initiative_rule`：`add` / `list` / `update` / `remove` / `status` / `enable` / `disable` / `history` / `decide` | `tools/definitions/initiative.py`、`tools/handlers/initiative.py` |
| 触发词汇表 | `timer` / `clock` / `condition` / `date` / `any` / `all`，深度与节点数有上限 | `initiative/rules.py` |
| 边沿触发替代每日上限 | 条件跨阈值才写锁存；恢复后可以再次跨过去 | `initiative/evaluation.py`、`store/initiative.py` |
| 定时与每日时刻 | 到期表按 `any`/`all` 路径存，组合条件里的 timer 也会到点 | `initial_due_map` / `advance_schedule` / `earliest_due` |
| 规则可自过期 | `expires_in_minutes`（0 清除），到点由 `expire_initiative_rules` 收走 | `initiative/service.py`、`store/initiative.py` |
| 唤醒回显理由 | 唤醒简报包含触发描述、距上次开口、未回应次数、写下时间与 `reason` | `initiative/wake.py` |
| 允许沉默 + 沉默入库 | `qq_initiative` 回合允许空 utterances，结算记 `silent` | `prompts/context/composition.py`、`initiative/outcome.py` |
| 每会话开关，默认关 | `initiative_sessions` 缺行即关闭；关闭时规则保留、不执行 | `store/initiative.py`、`initiative/service.py` |
| 失败不消耗规则 | 只有渠道真实投递后才推进；失败退避并释放锁存 | `channels/qq/turns/runner.py`、`initiative/outcome.py` |
| 不跨会话、不跨渠道 | 规则带 `character_pack_id` 与 `channel`；QQ 调度只处理 `qq_private` | `store/initiative.py`、`initiative/scheduler.py` |
| 群聊永不主动 | 调度器只放行 `master` 与 `qq_pri_*`；工具层对群聊报 `initiative_private_only` | `initiative/scheduler.py`、`tools/handlers/initiative.py` |
| 不抢占进行中的对话 | 主动回合走 `requires_queue=True` 的普通队列 | `initiative/scheduler.py` |
| 语音不单独配置 | 沿用同一套 JSON 输出，未新增语音字段 | 无需改动 |

**已知未落地/边界**

- `work_task_active` 在 QQ 侧没有宿主来源；词表保留它，但写下的条件不会响（`initiative/rules.py` 有注释，工具描述也已说明）。
- 调度器需要后端重启才会开始轮询；单测无法替代真实唤醒验收。
- 用户已确认一次性规则在真实私聊主动唤醒，宿主台账有 spoke 回执；持久定时、改规则期间的旧回执、主动沉默等补充边界已有离线回归，仍需新版加载后的真实 QQ 验收。

**验收记录**：[主动唤醒开发实测验收](qq_proactive_initiative_acceptance_review.md#本轮复核与修复)，保留初次八项问题、首次修复与补充复核结果；当前机制以模块地图及关系卡为准。
