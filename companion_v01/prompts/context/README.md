# prompts/context 模块地图

本目录负责把「稳定输入 + 冻结材料 + 本回合动态上下文」合成一次 generation 的上下文。注入（injection）部分的目标只有一个：**新增一种上下文块，代价是往一张表里追加一项声明，而不是在 composer 里再加一个 `if/append`。**

地图按「要改什么」索引。行号对应写作时的源码状态：`injection.py` 241 行（含 `ALLOWED_PLACEMENTS` 与 import 期校验）、`composition.py` 294 行、`model_runtime/requests/messages.py` 539 行。`injection.py` 正在被并行修改，引用它时以函数名为准，行号只作导航。改完代码请同步受影响的行号与条目。

## 1. 架构总览

```
build_generation_context()            composition.py:72
  ├─ prepare_request_materials()      composition.py:84   （预算压缩后可在同一次任务内刷新）
  ├─ history_turns 构造               composition.py:96-119
  ├─ prompt_builder.build_generation_context(...)   composition.py:133-180
  ├─ memcore_history_start_index      composition.py:193-196
  ├─ post_user_turns                  composition.py:197
  └─ ephemeral_turns                  composition.py:200-214
       └─ collect_injections(InjectionContext(...))  injection.py:221
            └─ 逐项 injection.producer(context) -> dict | None   injection.py:231-240
```

- `InjectionContext`（`injection.py:45-56`）是 producer 唯一可读的东西：`engine`、`request`、`projection`、`exposure`、`allow_tool_call`、`history_turns`、`history_start`、`include_tool_card_handoff`。dataclass 是 `frozen=True`，并且 producer **不得修改请求**（docstring 见 `injection.py:47`）。
- `ContextInjection`（`injection.py:59-73`）是一项声明：`key`、`lifecycle`、`placement`、`producer`、`freeze=False`、`state=""`、`invalidation=""`。
- `Lifecycle` / `Placement` 两个 Literal 在 `injection.py:32-33`；`ALLOWED_PLACEMENTS`（`injection.py:39-42`）把它们绑成一张词表：`persistent → {history, post_user}`、`live_tail → {immediate, tail}`。
- `CONTEXT_INJECTIONS`（`injection.py:142-184`）是唯一的清单；`INJECTIONS_BY_KEY`（`injection.py:186-188`）是按 key 的只读索引。
- `_validate_declarations()`（`injection.py:201-218`）在 **import 期**执行一次：key 重复、未知 lifecycle、placement 不在该 lifecycle 的词表里，直接抛 `ValueError`（`injection.py:218` 调用）。
- `collect_injections`（`injection.py:221-241`）按声明顺序调用 producer，丢弃 `None`；产出块的 `_placement` 与声明不一致时 `logger.warning`，但**保留真实落点**（`injection.py:234-240`）。
- 产出的 dict 会进入 `generation_context["ephemeral_turns"]`（`composition.py:200-214`），最终由 `model_runtime/requests/messages.py` 的 `_build_completion_kwargs`（`messages.py:44`）落位。

**声明不移动消息，但会在 import 期与运行期被校验。** 实际落点由 producer 返回 dict 里的 `_placement` 决定（见第 5 节）；`collect_injections` 只做「记一条 warning」，不改写落点。也就是说：词表冲突会被 import 期挡住，而 lifecycle 与 producer 实际行为相反（例如声明 `live_tail` 却产出 `_placement="post_user"`）**不会**报错——新增项必须两处一致，否则缓存与历史形状会在无声中改变。

## 2. 注入项清单

| key | 内容来源（producer 入口） | lifecycle | placement | freeze | state | 失效/重建条件（`invalidation` 原文） |
|---|---|---|---|---|---|---|
| `workspace_notice` | `prepare_workspace_notice(engine, request, exposure, allow_tool_call=)`，`orchestration.py:11` | live_tail | immediate | 默认 `False` | `""` | 每轮按当前工作台索引重建 |
| `capability_reload_hint` | `prepare_capability_reload_hint(projection, exposure)`，`tool_context.py:480` | live_tail | immediate | 默认 `False` | `""` | 能力集合变化后自行消失 |
| `tool_card_handoff` | `build_tool_card_handoff_turn(surface, ...)`，`injection.py` | persistent | history | `True` | `published_anchor` | 锚点来源被压缩后不再重放 |

说明：目标快照已从 `CONTEXT_INJECTIONS` 的请求期 `post_user` 内存冻结插槽解耦，改为在 `assembly.py` 读取 MemCore 投影前由 `goals.py:publish_goal_snapshot` 经 `prompt-context:goal:<compaction_gen>:<scope_key>:<seq>` 代际持久通道按需追加（正文指纹 + 状态指纹分流，无开放回合锚点时经 `materials.py` 的 `goal_snapshot_ephemeral` 兜底）；过时的 `turn_requirements_replay` 一级压缩用户原话重放已移除。

producer 包装函数在 `injection.py`：

- `_capability_reload_hint` 是直接转发；
- `_workspace_notice` **惰性导入** `orchestration.prepare_workspace_notice`，因为编排层在 import 期会读 composer 模块；
- `_tool_card_handoff` 先看 `include_tool_card_handoff` 与 `projection.projection_authoritative`，再调用 `build_tool_card_handoff_turn`。

各 producer 的空返回条件都是真实边界，不要绕开：

- `prepare_workspace_notice`：`allow_tool_call` 为假、无 `capability_selection`、执行白名单不允许 `capability_exec`、能力目录无该项、`engine.orchestration_workspaces` 类型不符、坐标不可信时全部返回 `None`（`orchestration.py:12-24`、`orchestration.py:37-42`）。
- `prepare_capability_reload_hint`：投影未生效/非权威/有恢复失败、`open_turn_loaded_capabilities` 为空、能力已整体消失时返回 `None`（`tool_context.py:485-499`）。
- `build_tool_card_handoff_turn`：文本为空、锚点为空、`history_message_source_ids`/`active_turn_message_source_ids` 与 `history_turns`/`post_user_turns` 长度不符、锚点找不到、`paired_tool_boundary` 不成立时返回 `None`。

## 3. 生命周期与冻结语义

**persistent**＝「已经完成的某一刻的快照」。内容一旦产出，本回合内不再按实时状态变化；重放的是当初的字节。

**live_tail**＝「描述现在」。每轮重新求值，条件不成立就消失（`workspace_notice`、`capability_reload_hint`）。

**`freeze=True`**＝这项内容进入过模型视野后，工具执行期后续回合必须回放**模型当时看到的那份内容**，之后不改不删。当前实现里冻结由 producer 自己做，落在两个位置：

1. 快照存在 `request.request_projection_state`——同一回合的所有工具续轮**共享同一个 dict 引用**（`companion_v01/agent/docs/tool_loop.md:25`；该字段在 `companion_v01/agent/turns/preparation.py:241-244` 构造）。
2. 回放位置由来源锚点（`source_ids` 组）决定，锚点消失就 `return None`，而不是换一个位置重插（`goals.py:122-125`、`turn_requirements.py:109-111`）。

composer 不参与冻结：`collect_injections` 没有任何冻结逻辑，`freeze` 字段目前只是声明。

## 4. 放置位置的执行端

`messages.py` 消费 `_placement`：

| `_placement` | 落点 | 依据 |
|---|---|---|
| `history` | 追加在历史第 `_after_history_index` 条之后（按 1 起计数的锚） | `messages.py:88`、`messages.py:96-97`；插入在 `messages.py:126-130` |
| `post_user` | 放在 post-user 工具链第 `_post_user_index` 个槽位（0..`len(post_user_turns)`） | `messages.py:89`、`messages.py:105-106`、`messages.py:114-115`；槽位装配 `messages.py:351-365` |
| `immediate` | 当前用户消息之后的第一段尾块 | `messages.py:381-382` |
| `tail` | 全部工具链之后的尾块 | `messages.py:381-382`、`messages.py:438` |

关键细节：

- `history` 与 `post_user` 只对带 `_tool_card_handoff is True` 的块生效——`_tool_card_handoff_turn`（`messages.py:232-244`）只认这一种，且要求 `_after_history_index`/`_post_user_index` 是 `int`（`type(...) is int`，bool 不算）。
- `immediate` 和 `tail` 在同一槽位被**合并成一条**：`_layout_ephemeral_turns_for_payload`（`messages.py:412-439`）先分拣（`_split_ephemeral_turns_for_payload`，`messages.py:367-383`），再用 `_merge_adjacent_ephemeral_messages`（`messages.py:395-410`）拼接，分隔符是 `"\n\n"`。
- `post_user_index` 非法（负数、非 int、超过 post-user 条数）会抛 `ValueError("ephemeral_post_user_index_invalid")`（`messages.py:360-361`）——这是硬失败，不是静默丢弃。
- `post_user_count == 0` 时（`messages.py:426-431`），`index == 0` 的 post_user 块与 immediate/tail 一起进同一条尾块；`0 < index < post_user_count` 的槽位各自独立合并（`messages.py:432-439`）。

## 5. 如何新增一个持久快照

照 `goals.py`/`turn_requirements.py` 的「身份 + 代际 + 来源锚点 + `paired_tool_boundary`」模式。

```python
# companion_v01/prompts/context/<your_module>.py
from dataclasses import dataclass
from typing import Any
from memcore.chat_compaction import paired_tool_boundary

from .memory_projection import MemoryProjectionView

_STATE_KEY = "_my_snapshot"          # 唯一，不与他人共用


@dataclass(frozen=True)
class MySnapshot:
    identity: tuple[str, ...]
    generation: tuple[int, int]
    content: str                     # 冻结的是渲染后的字节，不是可变记录
    after_source_ids: tuple[str, ...] = ()


def prepare_my_snapshot(engine, request, projection: MemoryProjectionView) -> dict[str, Any] | None:
    state = request.request_projection_state
    surface = projection.provider_projection
    if not isinstance(state, dict) or not projection.projection_read_active:
        return None                                    # 空返回是真实边界，不要补默认值
    identity = (request.profile_user_id, request.session_id, request.character_pack_id,
                str(surface.get("current_turn_id") or ""), projection.current_source_id)
    generation = (int(surface.get("compaction_generation") or 0),
                  int(surface.get("projection_generation") or 0))
    previous = state.get(_STATE_KEY)
    same_turn = isinstance(previous, MySnapshot) and previous.identity == identity
    if same_turn and any(current < old for current, old in zip(generation, previous.generation)):
        return None                                    # 旧请求不得覆盖新回合
    groups = [tuple(group) for group in surface.get("active_turn_message_source_ids") or []]
    turns = projection.effective_post_user_turns
    if len(groups) != len(turns):
        return None                                    # 组与消息必须一一对应
    if not same_turn or previous.generation != generation:
        if not paired_tool_boundary(turns):
            return None                                # 未配对的工具批不能落锚
        anchor = next((group for group in reversed(groups)
                       if group and not any(sid.startswith("prompt-context:") for sid in group)), ())
        previous = MySnapshot(identity, generation, _render(engine, request), anchor)
        state[_STATE_KEY] = previous
    if not previous.content:
        return None
    if previous.after_source_ids:
        if previous.after_source_ids not in groups:
            return None                                # 权威变化：不迁移已冻结的快照
        index = max(i for i, group in enumerate(groups) if group == previous.after_source_ids) + 1
    else:
        index = 0
    if not paired_tool_boundary(turns[:index]):
        return None
    return {"role": "user", "content": previous.content,
            "_placement": "post_user", "_post_user_index": index}
```

然后只加两处：上面的 producer 包装放到 `injection.py` 的 producer 区（与 `injection.py:109-139` 同风格），再往 `CONTEXT_INJECTIONS`（`injection.py:142-184`）追加一项：

```python
ContextInjection(
    key="my_snapshot", lifecycle="persistent", placement="post_user",
    producer=_my_snapshot, freeze=True, state="frozen_at_boundary",
    invalidation="权威来源变化后不再迁移已冻结的快照",
),
```

要点：

- 这一对 `(lifecycle, placement)` 必须落在 `ALLOWED_PLACEMENTS` 里（`injection.py:39-42`），否则 import 就抛 `ValueError`；而且 producer 的实际 `_placement` 要与声明的 `placement` 一致，否则每回合刷一条 warning。
- 锚点必须是**持久的来源组**，不能用 `prompt-context:` 前缀的目录块（`turn_requirements.py:95-102` 的注释解释了原因：目录块刷新会整块消失）。
- `max(i for ...)` 取的是**最后一次**出现的位置，因为卡片与摘要可能引用同一批来源（`turn_requirements.py:112-114`）。
- 冻结内容是渲染后的字符串/copy，不是数据库记录对象（`goals.py:54-56`）。
- 读失败要区分「失败」与「没有」：`goals.py:57-60` 用显式失败文案，不假定无目标。

## 6. 如何新增一个临时提示词（live_tail）

```python
def _my_hint(context: InjectionContext) -> dict[str, Any] | None:
    text = _render_live(context.exposure)       # 每轮真实求值
    if not text:
        return None
    return {"role": "user", "content": text}    # 不带 _placement → immediate 槽位
```

```python
ContextInjection(
    key="my_hint", lifecycle="live_tail", placement="immediate",
    producer=_my_hint, invalidation="每轮按当前状态重建",
),
```

- 想放到工具链之后而不是当前消息之后，返回 `{"role": "user", "content": text, "_placement": "tail"}`（`messages.py:381`）。
- 合并的前置条件在**归一化之后**：`_split/_positioned_ephemeral_turns_for_payload` 都会先经 `_normalize_post_user_turn_for_payload`（`messages.py:454-485`），把 `_placement` 等内部键剥掉。真正的合并条件是 `_is_mergeable_plain_text_user_ephemeral`（`messages.py:386-393`）：恰好 `{"role": "user", "content": str}` 且内容非空。`assistant`/`tool` 块、列表内容（图像块）都不会合并，会各自占一条消息。
- 想在 `post_user` 槽位插临时提示，索引超过 post-user 条数会直接抛 `ephemeral_post_user_index_invalid`（`messages.py:360-361`），不要靠猜测索引。

## 7. 如何新增一个可冻结的动态上下文

`freeze=True` 的语义是「模型看过就回放原字节」，实现位置在 producer 自己（第 3 节）。做法：

1. 声明 `lifecycle="persistent"`、`placement` 取 `post_user`（没有历史锚点时）或 `history`（锚定到历史位置时），`freeze=True`，并给出 `state` 名（例如 `frozen_at_boundary`）。`live_tail` 不能配 `freeze=True` 的落点：词表只允许它走 `immediate`/`tail`，而 `_validate_declarations()`（`injection.py:201-218`）会在 import 期直接拒绝 `live_tail` + `post_user`/`history` 的组合。
2. producer 里用唯一的 `_STATE_KEY` 在 `request.request_projection_state` 存一个 frozen dataclass，字段至少是 `identity`、`generation`、`content`，需要锚定时再加 `after_source_ids`。
3. 身份里放进 `current_turn_id` 与 `current_source_id`，代际用 `(compaction_generation, projection_generation)`；代际回退时返回 `None`（`goals.py:90-92`）。
4. 一旦写过快照，后续回合只重算位置、不重算内容；位置按锚点定位，锚点消失就返回 `None`（`goals.py:120-129`）。
5. 不需要冻结的实时块就声明 `lifecycle="live_tail"`、`freeze=False`，不要为了「看起来稳」而冻结实时值——冻结的实时值会在条件恢复后仍然陈旧。

参考实现：`tests/test_context_injection_extension.py` 的 `_freezable_producer` 演示了「首见即冻结、同回合工具续轮回放原字节、代际前进或换回合才重读」的最小闭环，且不往正式环境注册任何示例项。

## 8. 如何新增一个带会话级锁定状态的条件提醒

回合对象每轮重建，`ToolRoundState` 也是每轮新建，任何「已经提醒过」的状态都必须放到跨回合的内存态里。统一入口是 `companion_v01/agent/session_ledger.py`：

- `SessionLedger(owner, attribute="_session_ledgers", max_sessions=256)`（`session_ledger.py:31`）把每会话的 dict 挂在 `owner` 上；
- `scoped(identity)`（`session_ledger.py:36-50`）按 `(profile_user_id, session_id, character_pack_id)` 取该会话的 dict（key 构造见 `session_ledger.py:15-20`）；
- `namespace(identity, name)`（`session_ledger.py:52-57`）取其中一个功能自己的子 dict，功能之间共享存储但**不共享键空间**。

范本 `_rhythm_latches`（`evaluator.py:463-471`）：

```python
def _rhythm_latches(engine: Any, turn: Any) -> dict[str, str]:
    return SessionLedger(engine).namespace(getattr(turn, "identity", None), "execution_rhythm")
```

加载/回写闭环在 `apply_execution_rhythm`（`evaluator.py:474-566`）：

1. 读：`latches = _rhythm_latches(engine, turn)`（`evaluator.py:491`）；
2. 载：把跨回合的锁写进本轮 `state.execution_rhythm_state["rules"]`，并带上当初锁住它的代际 `gen_token`（`evaluator.py:493-496`）；
3. 算：`evaluate_rules(...)` 用本轮上下文决定是否解锁，解锁条件写在 `_rule_condition_met`（`evaluator.py:318-326`，滞回 + 代际前进）；
4. 写：本轮决定回写到 ledger——仍锁着就写回 `last_gen_token`，已解锁就 `pop`（`evaluator.py:499-505`）。

自己的提醒照这个形状写：只把「锁 + 锁住它的代际」跨回合保存，计数、轮次、本轮消息都留在 round-scoped state 里。注意两个真实约束：

- 满 `max_sessions` 时按 **LRU 逐出最久未使用的一个会话**（`e85d72c3` 起；此前是 `ledgers.clear()` 整体清空，那会把所有会话的锁一起抹掉）。逐出对你而言仍是静默的：容量到顶后，一个仍在锁定状态的会话可能被挤掉，下一轮就会重新提醒一次。因此不要把"必须只提醒一次"的语义唯一地押在这里。
- `scoped` 在 `setattr` 失败时返回一个**临时空 dict**（`session_ledger.py`），写进去的内容不会保留；并发逐出时，已取出的 dict 也可能变成孤儿。凡是要跨回合生效的锁，都要接受「最坏情况下一轮不锁」而不是崩回合。
- 映射的 `Lock` 只保护查找与插入，返回的会话 dict 之后的读写无锁；同一会话的并发 `setdefault` 在 CPython 下收敛到同一 dict，但不是跨实现的保证。

## 9. 注入位置与缓存稳定性

三条硬约束，违反其中一条就会让前缀缓存每轮全废：

1. **同槽位必须合并成一条尾块。** Responses 那条路线只容忍尾部一个 item 变化；`immediate` 与 `tail` 各自被合并成一条（`messages.py:432-439`），所以两个 live_tail 项同轮变化仍只产生一个变动 item（`tests/test_live_tail_merge.py:128-154` 就在断言这一点：两轮之间只有一个消息不同，且是最后一条）。反过来，如果某项返回了 assistant/tool 块或多了一条消息，变动 item 数就会随项数增长。
2. **持久快照写后不得回填。** 锚点不在本轮来源组里就返回 `None`（`goals.py:122-125`、`turn_requirements.py:109-111`）；不要为了让快照「还在」而在别的位置重插，那会把同一段文本变成历史里的一处插入。
3. **历史插入会整体平移后续索引。** `_tool_card_handoff` 的 `history` 落点插在历史中间（`messages.py:126-130`），之后 `history_message_indexes` 与 `persistent_message_indexes` 都要按插入位置修正：`index + int(index >= handoff_position)`（`messages.py:140-147`）。新增任何「插入历史」的注入项时，必须确认这两个 tuple 仍然指向真实消息，否则持久化/观察会引用错行。

另外：不要每轮用新的 identity 或新代际逼快照重建——那和「不冻结」等价，并且每轮都会改尾部内容（`turn_requirements.py:66-73`、`goals.py:89-92` 的注释说明了这两种错误模式）。

## 10. 最小实现示例与验证

最小可照抄的声明（live_tail，进尾块，可合并）：

```python
def _session_label_hint(context: InjectionContext) -> dict[str, Any] | None:
    label = str(getattr(context.exposure, "working_directory_prefix", "") or "").strip()
    if not label:
        return None
    return {"role": "user", "content": f"【当前工作目录】{label}"}


ContextInjection(
    key="session_label_hint", lifecycle="live_tail", placement="immediate",
    producer=_session_label_hint, invalidation="每轮按当前执行坐标重建",
),
```

验证入口：

```bash
python scripts/run_tests.py tests.test_context_injection_extension
python scripts/run_tests.py tests.test_live_tail_merge
python scripts/run_tests.py tests.test_goal_prompt_snapshot tests.test_context_lifecycle_chain
python scripts/run_tests.py tests.test_execution_rhythm_latch_lifecycle
python scripts/run_tests.py tests.test_memcore_chat_prefix
```

`tests/test_context_injection_extension.py` 覆盖四个扩展场景（持久快照 / 临时尾块 / 可冻结上下文 / 会话级锁）与「扩展成本」断言；`tests/test_live_tail_merge.py` 钉住尾块合并与「只差一个变动项」；`test_goal_prompt_snapshot` 钉住 `prompt-context:goal` 代际通道的分流、跨代际重锚与一级压缩零重塞；`test_execution_rhythm_latch_lifecycle` 钉住 `SessionLedger` 的跨回合闭环。

需要真实桌面、真实模型或真实工具时，本地只能验证消息布局与状态机，不能验证 provider 侧的缓存命中——这类结论要明确标注为未在本地确认。

## 11. 已知的声明与实现差异

写新注入项前请先读这几条，它们都是当前源码的真实状态：

1. `ContextInjection` 的五个字段里，**只有 `lifecycle` 与 `placement` 参与运行时约束**（`bb806a0b` 起）：`_validate_declarations()` 在导入期检查"lifecycle 允许哪些 placement"（`ALLOWED_PLACEMENTS`，`injection.py`），`collect_injections` 再把 producer 返回的 `_placement` 与声明比对，不一致以 `context injection <key> declared placement X but produced Y` 记录告警。`freeze`、`state`、`invalidation` 仍是纯声明：它们指向的机制各自实现在 producer 模块内，注册表不代为执行。
2. 冻结没有统一机制。「`freeze=True` 就由 composer 冻结」并不成立；冻结逻辑分别写在 `goals.py:89-124` 和 `turn_requirements.py:70-116`，两处各有一份 `_STATE_KEY` 与被冻结的 dataclass。
3. 合并门槛不在 producer 的键集合上。「必须恰好 `{role, content}`」是 `_merge_adjacent_ephemeral_messages` 的直接调用约束（`messages.py:386-410`，`tests/test_live_tail_merge.py:81-109` 就测这个函数本身）；经过 `_layout_ephemeral_turns_for_payload` 的真实路径会先归一化，producer 带的 `_placement` 等内部键在合并前已被剥掉（`messages.py:454-485`）。真正的不合并条件是角色不是 `user`、内容不是非空字符串，或携带 provider continuation 字段。
4. `placement="post_user"` 的声明项在 `post_user_count == 0` 时会落到当前消息之后的同一条尾块里（`messages.py:426-431`），而不是「没有 post-user 就不注入」。
5. `workspace_notice` 与 `capability_reload_hint` 共用同一个 `immediate` 槽位（`messages.py:432`），所以这两个 key 在缓存意义上是一体的：任一出现/消失都改变同一条尾块的内容。
