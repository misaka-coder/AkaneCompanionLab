# QQ 回复、材料与真实交付

渠道投递使用 [OneBot](onebot.md) 原适配器。模型循环、请求消费、Jobs完结和材料准备均不代表已发送；QQ回合入口见[队列](turns_and_queue.md)，渐进正文恢复见[文字流](streaming.md)。

<a id="outcomes"></a>
## 回执与部分成功

[outcomes.py](../delivery/outcomes.py) 汇总 text_result、voice/file/action 等叶子及递归 results，聚合父失败不覆盖已成功子侧。正文只计 text_result 避免重复，notice_result单列；any_delivered含任何确认交付，reply_delivered排除单纯宿主通知，all_succeeded与partial另算。未知不提升送达，准备路径、queued和无传输叶子的失败也不能被当成功。

错误类frame有兼容的显示/表情策略，真正 delivered_text仍来自实际正文传输，不由模型 frame 内容反推。流补偿只有全部延期文字逐条对应成功终局回执时提升策略结果，failed原叶子保留；unknown或部分补偿不提升。双发已经成功正文而声音失败时保留正文成功与aggregate失败，模型失败、持久化失败和投递事实单独记录。

<a id="replies"></a>
## 正文、语音和语音文件

[replies.py](../delivery/replies.py) 处理 `text/voice/both`：text/both先文字；voice单发的TTS准备或语音发送失败可用正文回退，both声音失败仍返回聚合失败，不借已送文字盖成全绿。文字选段/抑制重发由[共同流](streaming.md#stream)负责；主体发送失败不阻止回执保留已经完成的另一侧。

[reply_audio.py](../turns/reply_audio.py) 只准备TTS输入/缓存，并把原QQ user/session/client_mode/actor/角色送给现有能力执行入口。QQ_TTS_PROFILE_USER_ID选声线配置而非权限；固定reply TTS入口不重复群通用工具批准，普通模型/插件调用的审批不变，插件撤销/取消/预算/真实失败照常返回。speech_units是权威合成单位，不能按旧显示段数截断翻译。

缓存键取有效合成输入的稳定hash，临时文件后替换并按50MB上限修剪；路径存在和TTS完成不代表QQ已发送。音频文件 `file/voice/both` 是材料发送模式，与回复 text/voice/both 分离；both逐侧保留状态，不因其中一侧ACK吞掉另一侧明确未执行的意图。

<a id="files"></a>
## 文件发送意图与重入

[messages.py](../delivery/messages.py) 只发送显式 send_to_user 的产物。制品事件合并同物理文件时，后续send_to_user=true可提升早先只登记的ready=false；插件只返回安全句柄时在渠道边缘经原材料解析真实路径，失败单列，不绕过作用域。发送目标使用原冻结上下文而非当前可视会话。

文件以 source_type/source_id 区分资源，file/voice/both保留各叶子；确认sent/unknown/queued/processing不自动重发，明确failed或not_started才允许重入。发送异常记unknown，不造可重试failed；旧扁平回执缺来源或模式叶子保守处理，不能把旧成功套到别的音频意图。重新准备若已撤权，不抹旧ACK/unknown，也不能借旧ACK越权补另一侧。

[artifacts.py](../delivery/artifacts.py) 汇总文件结果，[notes.py](../delivery/notes.py) 在锁内保存下一上下文一次消费的真实反馈。它们不做新的传输台账。附件/产物来源、private作用域、图像字节验证和清理规则见 [materials](../../../materials/README.md)。

<a id="projection"></a>
## 最近交付观察 token

[material_projection.py](../delivery/material_projection.py) 的 `MaterialDeliveryProjector` 在消息owner已选目标、模式和重入策略后 begin token，一次音频both两侧共享。token是最近开始观察的因果凭据，不是跨目标持久发送台账或幂等键。迟到旧结果不能覆盖新观察，begin失败不借旧token，投影Store失败也不反改真实ACK、不重发。

`repair_material_projection` 只修已存在回执的展示投影，不重新prepare/发送；历史无token不猜，不从当前材料ID反推旧目标。具体最近观察状态、同音频侧合并与撤权边界见[共享材料交付](../../../materials/docs/generated_and_delivery.md#projection)。

<a id="media"></a>
## 媒体失败与有限格式回退

[media.py](../delivery/media.py) 按原路径、staging或inline方案发送图像/语音/文件。只有 OneBot 结构化证明未执行且返回明确路径前置拒绝签发 media_fallback_allowed，才换路径表示；unknown/execution_unknown、401/403、禁言、普通retcode失败、没有格式许可的明确失败都不能换表示重发。详见[传输分类](onebot.md#transport)。

staging使用SHA256与分块，默认512KiB，约束64KiB–2MiB，完成回执要同时有 file_complete/file_path；缺失视unknown，不能继续inline。上传成功仅表示准备，不代表消息发送；最终发送未知同样停止，不能在一个调用里用路径/base64绕过不确定副作用。

<a id="presentation"></a>
## 图卡、表情、动作与插件通知

[card_results.py](../delivery/card_results.py) 发送已绘成路径，非ok（包括unknown）保留原图卡原因并另发文字回退，不负责绘图。这是独立文字展示策略，不是同媒体动作换路径重试；不能概括为任何unknown都禁止后续文字。[context.py](../delivery/context.py) 为目标和上下文提供协议形状，不创建客户端。[emotions.py](../delivery/emotions.py) 的展示资格取真实正文/声音/文件/动作，还受静默、停止、宿主情绪归属与群开关约束；锁内claim、锁外网络，迟到旧响应不覆盖新状态，失败释放pending。发失败通知不伪造角色活跃。

[actions.py](../delivery/actions.py) 执行模型QQ动作前后hooks、校验来源及目标；hooks不是越权许可。确认成功且是当前会话纯text/reply的消息才提取 `current_conversation_text`，不从提及/图像/CQ卡片猜正文；供[流](streaming.md#stream)抵扣。self_check只测配置/连接，实际send_test=not_tested。来源权限见[模型动作](onebot.md#actions)。

[tool_port.py](../delivery/tool_port.py) 复用准入后的上下文与现有投递服务，不在模型参数里信任任意对象；[plugin_notifications.py](../delivery/plugin_notifications.py) 的固定通知仅qq_text、group/user数字目标和4000字符，不调用模型。旧 plugin_event single_message“不发送”标签只影响该通知显示，保留raw envelope，不成为全局回复模式。

旧标签兼容只在QQ、`plugin_event`、`single_message`及结构化`event_type`均满足且非transient失败时，剥除可信前缀后检查正文开头；不会把普通聊天引用标签当控制协议。Agent在真实工具循环后、持久化前应用该显示策略；模型伪造的宿主抑制标记先被规范化移除。模型明确静默与宿主`_notification_suppressed`分别保留真实provider事实/非投递回执，不附被拦正文为assistant；回执写入失败单独报告，不因此恢复发送。此保护不撤回已完成的工具动作、文件或贴图，也不证明整个回合无外部副作用。历史transport修复、真实模型/群观察及停机后继范围见[2026-09记录](../../../../docs/archive/qq_identity_delivery_202609/qq_self_mention_silence_repair_20260908.md)。

## 验证入口

- [叶子交付](../../../../tests/test_qq_agent_leaf_delivery.py)、[真实反馈](../../../../tests/test_material_delivery_projection.py)：both只补失败侧、unknown和ACK保留、token迟到与repair不重发。
- [媒体安全](../../../../tests/test_qq_media_retry_safety.py)、[语音发送](../../../../tests/test_qq_voice_delivery.py)：真正未执行才回退、staging未知停止、voice/both失败不盖成功侧。
- [文字未知](../../../../tests/test_qq_text_unknown_delivery.py)、[产物意图](../../../../tests/test_subagent_file_delivery_intent.py)：终局重入、旧回执与作用域撤销。
- [模型动作](../../../../tests/test_onebot_action_tool.py)、[主动交付](../../../../tests/test_qq_initiative_delivery.py)：动作和目标、真实交付后结算。实际QQ音频播放、图片解码客户端和远程网络仍需相应环境验收。

回复TTS准入归位、交付摘要与表情解耦、媒体unknown和Agent叶子回执的首败/后修见[2026-10—11阶段组](../../../../docs/archive/README.md#完成恢复qq交付正文流与取消阶段记录)。旧报告“纯文字unknown尚未扩修”是当时范围，当前以[文字流](streaming.md#stream)为准；不把历史暂不扩展当今天缺陷或新的补发授权。
