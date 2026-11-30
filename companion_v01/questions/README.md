# 非阻塞问题开发地图

这里是问题生命周期与真实人类回答的领域权威。发布立即返回正常工具结果，回答随后由真实人类输入接入；[目标](../goals/README.md)、Jobs、执行授权和模型请求队列分别保持自己的权威。

## 修改入口

| 要改什么 | 实现与交接 | 验证入口 |
| --- | --- | --- |
| 问题类型、选项、字段、生命周期、回答事件 | [service.py](service.py) | `test_questions` |
| 原子修订、幂等、持久回执 | [store/questions.py](../store/questions.py)，共享数据库初始化调用 `initialize_question_schema` | `test_questions` |
| Agent 坐标、当前 actor 权限、委派与接收端 | [工具 handler](../tools/handlers/questions.py)、[工具定义](../tools/definitions/questions.py) | `test_question_tool`、`test_question_managed_invocation` |
| 回答后提交原会话、重试、工作台待处理列表 | [workbench/service.py](../channels/desktop/workbench/service.py) | `test_question_handoff`、`test_question_runtime_integration` |

## 作用域与生命周期

- `QuestionService(store=store)` 使用同一个 MemoryStore；宿主绑定 `profile_user_id/session_id/character_pack_id`，不能从模型参数、问题正文或关联目标推导身份。`get/get_revision/list_questions` 只读自身 scope。
- `publish` 返回 pending 和问题回执，只证明登记。多道问题可以并存，goal_id 只关联目标，不授予自动执行权限；展示、已读与真实回答需各自证据。
- kind 为 single/multiple/text；选择题至少两个选项，text 无选项且答案须非空文字。option_id 唯一稳定，不使用显示顺序作身份。allow_custom 允许选择类以文字替代或补充选择；single 最多选择一个。
- `update` 允许 prompt/kind/options/allow_custom/goal_id，`withdraw/close` 只结束 pending。answered/withdrawn/closed 是不可重开终态，撤回/关闭不生成答案。修改必须携带当前 expected_revision；Store 事务内 CAS 保证旧版本修改和迟到答案不能覆盖新问题，修订快照保留。
- 领域边界：正文 4000、选项 20、标签 1000、自定义回答 8000、ID 80；revision 是非 bool 正整数。字段变更由领域统一校验，读参数非法抛 ValueError，写入非法返回固定 reason；数据库异常保留真实失败，不当空态或成功。
- 历史列表按创建倒序、可过滤终态，领域分页 1..100。工作台内部 `attention_only=True` 选择 pending 及 answered 但 delivery 未 accepted 的记录，Store 在 LIMIT/OFFSET 前筛选，较新终态历史不会挤掉待处理问题。

## 真实回答与交接

1. `answer(question_id, expected_revision, selected, custom, answer_id, actor_id)` 在原子事务中基于当前修订校验答案、持久化真实 actor，问题变 answered 且 revision 加一，返回 accepted/answer/event_text/source_id/duplicate。selected 排序后按集合幂等，重复选项 ID 非法。
2. 同 answer_id、相同不可变指纹重放原回执；问题、修订、actor 或答案内容变化均冲突。回答含 question_revision、selected/custom、accepted_at 与初始 delivery_status=pending；答案 accepted 只证明持久受理。
3. `event_text` 保留完整问题与真实回答并标明不构成额外工具授权。工作台先保存答案，再经真实 submit 接入原会话；稳定 `source_id=question_answer:<answer_id>` 贯穿重试。已保存而提交失败/未知仍保留答案，重入可重试相同内容；已 accepted 的交接不重复 submit。
4. `mark_answer_delivery` 保存实际 submit 的 accepted/failed/unknown、白名单标量收据及更新时间，独立于业务 revision。get/list 与答案重放合并最新 delivery，get_revision 保留当时快照；已 accepted 不被迟到失败降级。delivery accepted 仅证明输入提交受理，不代表模型已消费或作答。

## 权限与接线

- 工具发布要求接收端真实可用；桌面接口能接收并不证明窗口在线或已显示。不可用返回 unavailable，取消和非法 scope 不创建问题。
- QQ 修改校验当前真实 actor 的主人资格，不能从历史回复目标继承。活跃委派按宿主实际 Job origin 判断，应通过协调 Agent 汇总问题；独立工作会话按当前运行来源判断，不因子代理谱系永久受限。
- `QUESTION_TOOL_SPEC` 从领域常量导入边界，工具与 UI 复用服务；装配、HTTP、原会话提交分别见 [engine_services](../engine_services/README.md)、[routes](../routes/README.md)、[桌面工作台](../channels/desktop/README.md)。问题服务不操作界面、不修改已发出的模型请求；问题关联与回答都不直接改变[目标执行资格](../goals/docs/continuation.md)。

## 验证

- `python -B -m unittest tests.test_questions tests.test_question_tool`：临时库重开、逐坐标隔离、字段与三类答案、CAS/终态/旧答案、幂等冲突、跨 Store 并发与回滚、独立会话/委派、QQ 当前 actor、接收端不可用、完整业务内容与交接回执。
- `python -B -m unittest tests.test_question_handoff tests.test_question_managed_invocation tests.test_question_runtime_integration`：待处理分页、保存后失败/未知与相同 source 重试、真实工具立即返回、HTTP 回答进入同 Bot 原队列；loopback 测试不等于真实客户端展示或远程模型消费验收。
- `python -B -m unittest tests.test_question_model_references tests.test_goal_question_references`：目标关联、短引用与领域原记录分离，已冻结历史投影保持原值，普通真实人类回答与结构化回答各守自身格式。
