# 场景呈现与剧情运行

本专题说明生成、客户端交付及剧情推进之间的状态边界；房间动作、资源与公共 outbox 见[模块地图](../README.md)。

## 生成与交付

[`PresentationService`](../presentation/service.py) 持有生成请求的 `scene_turns`、客户端 `scene_receipts`、取消记录 `scene_cancellations`，以及进程内 active task。`turn` 先取房间快照，用完整 Identity 序列化结果作为 scope；`(scope, request_id)` 唯一，指纹来自 message 与 event_id。同 ID 不同指纹拒绝，已完成请求返回旧 Presentation，生成中/失败状态作为明确错误返回。

如请求引用 action event，必须找到同一 Identity 的 outbox 事实。传给模型的当前输入包含房间、Care、可用资源、已确认动作和最近交付投影；变化状态追加在当前输入，不放入稳定提示前缀。投喂提示复用 [Care 呈现](../../care/presentation.py) 的 `format_care_feed_prompt`。场景状态由 scene 服务持有，渠道能力选择通过 [channels/protocol.py](../../channels/protocol.py)，通用回复状态归 [replies/state.py](../../replies/state.py)。

[`scene_prompt_profile`](../presentation/model_contract.py) 定义 `scene_presentation_v1`：用户正文来自逐句 beats，每段保留表情、动作和推进方式；工具调用走原生工具通道，`memory_metadata`、`state_request` 等扩展字段按需保留。只有具备场景能力时，[`_project_reply_surface`](../../replies/normalization.py) 才调用 `normalize_scene_model_output`，校验 beats 并生成规范 speech/emotion 供共享回复流程使用。缺失或非法 beats 保留为协议失败，不补造成功呈现；QQ/桌宠按自己的协议适配。

生成使用[装配回调](../composition.py)的 public guard 与 coordinator。完成后校验模型状态和 beats，把不可用表情映射到当前服装的可用回退值并记 diagnostics，为各 beat 分配 ID/sequence。Presentation 和 `scene.presentation` 事实写入数据库，状态是 `generated_not_delivered`，随后排出 outbox。失败将该 turn 标为 failed 并传播异常；已确认的房间动作不受回应失败影响。

### 取消与交付回执

- `cancel` 先持久记录完整 Identity/request_id，再取消相应 active task；返回 `stop_requested`。真正的 worker 停止与会话释放遵循 composition 的安全边界等待。
- `receipt` 要求 turn 已完成、scope 一致、beat 存在且 generation 匹配。相同 beat/kind 回执返回 duplicate。
- `display_started` 先于其它交付事件；`audio_completed` 要求已有 `audio_started` 且没有 `audio_interrupted`。已有 `interrupted` 后只允许补入 `audio_interrupted`，保留文本展示和音频播放不同步的事实。
- 回执和 `scene.delivery` outbox 事实在同一事务保存，之后调用 `RoomService.flush_events`。只有 `text_revealed`/`audio_completed` 事实携带对应已交付正文。
- `delivery_projection` 取同 scope 最近两个已完成 turn，逐 beat 区分全文显示、音频完成和中断。原始模型历史保存生成内容；未展示或被中断的后续片段不作为用户已经知道的事实。

验证依据：[test_scene_presentation](../../../tests/test_scene_presentation.py) 的回执顺序、重复和 scope 检查；[test_scene_recovery](../../../tests/test_scene_recovery.py) 的精确取消与未展示投影；[test_harness_prompt](../../../tests/test_harness_prompt.py) 的真实提示装配。

## 剧情加载与运行

[`StoryLoader`](../story/loader.py) 按内置 → 全局用户目录 → 当前角色目录加载，后者同 story_id 覆盖前者；文件按 mtime 缓存。Markdown 经 [`compile_story_markdown`](../story/compiler.py)，JSON/YAML 也通过 StoryPack 与图校验。编译验证入口节点、重复节点及跳转/选项目标；扫描单个坏文件记录错误并继续其它文件，显式导入在验证失败时拒绝保存。

`save_story` 限制扩展名、取文件名 basename，校验角色根和目标路径包含关系；脚本验证通过后临时写入再替换，并更新缓存。封面上传是独立的 Base64 文件分支。内置[黄昏茶会](../story/packs/twilight_tea_party.py) 只声明 [StoryPack/StoryNode](../contracts.py)，由同一个 StoryService 执行。

[`StoryRepository`](../story/repository.py) 与房间共用数据库：

| 状态 | 键与写入者 |
| --- | --- |
| 剧情运行、完成结局 | room_key（profile + pack）与 story_id；`StoryService` 保存 |
| 本轮固定脚本 | run_id；`pin_pack` 使用 INSERT OR IGNORE |
| 节点 Presentation | 完整 Identity scope；`record_turn_presentation` 写共享 scene_turns |
| 节点展示/音频事实 | `PresentationService.receipt`，复用上节校验与 outbox |

`start` 对已有进行中运行返回当前状态，`force_restart` 创建新 run；固定脚本使运行中推进不随目录热更新改变。历史运行缺少 Presentation 时，按当前节点补建并登记共享呈现；推进时若缺少固定脚本，明确返回 `story_restart_required`。`reset` 删除当前运行，结局记录仍保留。

### 推进与并发边界

[`StoryService.step`](../story/service.py) 的进程内活动键为完整 Identity/run_id/expected_node_id，指纹为 choice_id/user_message；活动中的同内容请求等待同一 shield task，不同内容返回 `model_busy`。显式 `cancel` 取消该活动任务并返回 `stop_requested`，模型工作线程仍遵循 composition 的等待约束。

`_step` 先用短只读连接取 run 与固定脚本；当前节点已变化或运行已完成则返回现态。模型生成在数据库事务外进行；写回使用短事务，重新检查 run_id 和 expected_node_id，避免已推进的节点被旧请求覆盖。活动表是进程内协调，写回复查的是节点身份，不应当作跨进程的完整请求去重保证。

- script 直接推进；choice 校验选项，调用 [`evaluate_condition`](../story/conditions.py) 解释库存、金币、装备、结局与本次剧情变量。条件返回结果与原因，不执行任意表达式或模型调用。
- choice 中的购买/投喂复用 CarePort，request_id 由 run、节点、动作与目标组成，重试可复用养成回执。Care 操作与剧情写回分属各自持久化边界，并非一个跨库事务。
- agent 节点生成动态 reply 节点；conversation 保存当前幕的对话轮次，支持 advance_only 与最大轮数限制。提示只提供剧情、玩家发言、历史与本幕目标；建议轮数触发依当前角色/情境收束，不添加固定时间或统一人格。
- 模型不可用、调用失败、停止或空 beats 均作为失败，成功输出保留多 beat/表情。下一节点继承缺省背景/BGM，运行状态与对应 Presentation 在同一写事务保存。
- 到达 ending 节点先记录到达状态；`complete_ending` 单独保存完成结局、completed 状态及 `scene.story_completed` outbox。HTTP 路由再排出事实，节点生成本身不是结局完成或客户端已展示的证明。

验证依据：[test_scene_story](../../../tests/test_scene_story.py) 覆盖模型失败、多 beat、续接、重放、生成期间数据库可用及共享 receipt；[test_scene_story_v2](../../../tests/test_scene_story_v2.py) 覆盖安全条件、选择动作和多轮推进。真实客户端交付、模型取消及音频行为另按[验证入口](../README.md#验证入口)验收。
