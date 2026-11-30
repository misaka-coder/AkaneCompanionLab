# QQ 入站、材料来源与背景记录

返回[QQ 地图](../README.md)；Bot 鉴权、真实作者和状态隔离见[装配与身份](assembly_and_identity.md)。入站保留协议事实并选择真实处理链，不把接收、登记、缓冲、模型完成或送达混成一个成功状态。

<a id="admission"></a>
## 准入与上下文

[QQInboundRuntime](../inbound/context_builder.py)通过 gateway 的 `OneBotEventAdmission` 准入后调用 `channelcore_onebot.normalize_inbound_event`，解析消息链、附件、@ 和来源；非 message 走通知规范化。无有效消息类型/正文明确拒绝；仅 @ 的消息可投影为 `event.mention`。作者、群共享会话、角色/回复/选模偏好来自当前 gateway，不从文本恢复权限。

私聊进入回应，群内真实 @ Bot 才按正常回应/管理命令处理；普通未 @ 内容为背景记录候选。含图但未 @ 的群消息保留协议事件供后续材料准备；群识图关闭或未绑定图片分别保留原因，不因带图片丢掉来源，也不宣称已看像素。HTTP 鉴权和账号核对在路由层，条件见[装配](assembly_and_identity.md#assembly)。已准入持久工单恢复走 recovery，不重新执行新事件去重。

<a id="routing"></a>
## 顺序分流与真实回执

[QQInboundEventHandler.handle](../inbound/router.py)按五段执行：

1. 构造上下文，解析定向角色/服务、群命令目标与引用助手证据。群命令未真实指向 Bot 只记录；显式定向入口优先。
2. 建立插件 inbound scope，发布真实消息；订阅请求可把背景候选变为回应。未回应者交 passive handler。
3. 取消相应主动观察候选，先 early 命令，再戳一戳反应、业务命令。其后才考虑当前子代理：无定向、无明确命令、非 poke、群内真实 @、未被插件请求接管才可分流。失效选择报错，不悄悄回退主模型。
4. 调内容准备；返回 `response` 时直接结束当前入站。否则由 runner 组装/运行共享引擎，绑定 `qq_current_attachment_ids`，让群内 `latest` 只指当轮材料，不指共享工作台历史。
5. 读取真实 turn/send/file/notice 结果，统一汇报，不靠回复数组或待发事件推断成功。

`_completed_event_response` 使用共同 delivery summary 区分实际送达与整体失败；`sent_count` 计确认文字和通知。响应不带 OneBot quick-operation 的 `reply` 字段，避免显式发送后再重复聚合回复。语音日志仅有回复模式、启用/计数和安全原因码，不写提供商异常正文/路径。作用域在 finally 关闭，失败由 `failure_response` 输出，不造模型成功。

验证入口：`test_qq_channelcore_admission`、`test_qq_command_dispatch`、`test_qq_subagent_selection`、`test_qq_voice_delivery_logging`。

<a id="references"></a>
## 引用与合并转发的证据

[QQEvidenceResolver](../inbound/references.py)通过当前 gateway 的 OneBot port 调 channelcore 的 quote/forward resolver；协议查询及 scope 校验归 channelcore。引用先核消息目标，跨群失败不继续展开 forward；入口已取的 `pre_resolved_quote` 传给 `prepare_message_references`，避免再查一次。引用内的转发沿已核验消息构造上下文继续解析，不重写第二套解析器。

合并转发保留 source part/message、conversation、forward ID、节点作者/时间/内容。经鉴权事件携带的 inline nodes 也进入同一个 resolver；不可用时才用 `get_forward_msg`。失败或空成功保留不可用状态/空节点，不编造发送者或正文。附件载荷可能含私有 URL/路径，仅交材料物化，不把整份载荷写日志/模型提示。

`prepare_message_references` 合并引用、转发和附件，同时供主回合与子代理直接输入使用；来源约束在 `QQMessageContext.verified_forward_ids` 继续核对，交付恢复不扩大白名单。验证：`test_qq_forward_source_binding`、`test_qq_rich_materials`。

<a id="sources"></a>
## 作者、附件句柄与模型投影

[attachment_context](../inbound/attachment_context.py)负责 `_with_qq_sender_context`、附件合并和视觉后续说明：当前上传者、引用作者及 forward 节点来源分别保留，不能把转发者等同原作者。作者权限归 identity，媒体来源字段规则归 [materials/references/image_sources](../../../materials/references/image_sources.py)。

`_build_qq_image_vision_followup_note` 将已完成视觉结果投影为后续模型输入，不下载或发送文件。没有读到像素时仅有材料句柄/状态，不宣称已经理解图片。子代理输入沿自身记录链，不启动主会话视觉后续任务。

入站 JSON/XML、music/share 卡片语义由 channelcore 的有界只读解析承接，直发、引用与转发复用同一协议结果；宿主不另建卡片签名或通用嵌套 JSON 解析器。摘要字段不等于浏览链接或播放视频，卡片标题不是新的可信指令。需要未投影字段时沿已授权 `get_msg/get_forward_msg` 读原消息，不把摘要当完整原始载荷；原始内容也不提升来源权限。验证见 `test_qq_rich_materials`，早期空投影审查及后继见[历史范围](../../../../docs/archive/qq_cards_media_202609/qq_addressing_and_card_projection_audit_20260907.md)。

<a id="ingest"></a>
## QQ 材料登记和私有作用域

[QQAttachmentIngestService](../inbound/attachment_ingest.py)继承共享 `AttachmentIngestService` 并注入 OneBot source fetcher；`QQAttachmentIngressMixin` 供 engine 连接同一服务，不建立独立材料库。`ingest_qq_attachments` 在 `private_asset_scope` 下创建 pending、保留实际来源消息/群/作者/引用/forward 节点和角色域，再把清洗后的载荷提交 attachment lane。

私有 locator 单独存入台账的私有来源区，带 TTL（默认七天），不是公开 detail。登记失败只记异常类型，不泄漏 URL/令牌；材料解析状态仍由真实处理结果决定。`observe_images=False` 从入口穿透到共享处理，包含后来按字节分类为图片的文件。来源物化、清理终态保护与 retry 归[共享接入](../../../materials/docs/ingest.md)，不把当前 QQ 作者当作任意本地文件读取授权。

入站载荷会去掉 `path/local_path/workspace_uri/storage_relpath/trusted_local_source`，私有来源仅提取合法 opaque file token 和受校验 URL；后续可信缓存路径只能来自绑定协议查询的返回结果。

<a id="materialization"></a>
## 网络与 NapCat 缓存边界

[QQAttachmentSourcesMixin](../inbound/attachment_sources.py)只用绑定当前 Bot 的 `OneBotActionTransport` 请求图片 `/get_image` 和通用 `/get_file`。file token 按专门规则处理；允许协议 token 的路径形状不代表直接允许读本机路径。

返回 base64 先检查编码大小，严格解码后再检查非空与实际字节限额，原子写入。协议返回的 path/local_path/file 只有经真实路径解析、确认为文件且落在已配置的绝对 `QQ_ONEBOT_CACHE_ROOTS` 目录内才可复制；相对/缺失根及越界文件拒绝。普通 QQ URL 下载走共享公网地址、重定向与实际 peer 校验，不沿用 OneBot 凭据到任意公网来源。OneBot 连接可由受信部署配置指向本地服务，但这不放宽普通 URL 的 SSRF 门禁。

验证入口：`test_qq_rich_materials`、`test_public_network_compat`，涉及字节大小/源路径还应检查共享材料接入用例。

<a id="debounce"></a>
## 附件突发合并与就绪

[QQAttachmentDebounce](../inbound/attachments.py)每网关独立，用 RLock 和 `session/target:user_id` 键合并同一发送者突发附件；群共享会话不能把不同群友的附件混进同一防抖代次。每个事件先立即登记材料，防抖仅决定哪个 HTTP 回调可以继续唤醒模型。

generation 每次递增，旧 token 消费返回 `superseded_by_newer_attachment_event`，丢失/过期状态不再处理；最新消费移除状态并返回合并 IDs。延时规范到 0–5 秒，无 IDs 或零延时直接通过。一般就绪等待采用配置，有图时至少覆盖视觉超时加余量；pending image 判断优先用等待结果的 `kinds_by_id`，再查已登记 kind，不能将尚未分类的文件一律当图。

验证：`test_qq_gateway_modules` 的不同网关隔离、旧 token 拒绝与最新 IDs 合并。

<a id="prepare"></a>
## 原图、等待与后续回合

[QQContentPreparation](../inbound/prepare.py)先整理引用/forward，再应用群识图设置，登记材料、防抖并准备模型原图。群识图关闭时过滤显式图片，同时给文件型图片保留“未识图”说明；不把文件名当作已识别内容。

原图准备复用 engine 入口与共享 `agent/turns/images`，等待上限 15 秒、最多采纳五张有效 `data:image/`。已有原图直接绑定当前请求；显式图片无可用原图时安排 `vision_followup`。文件可能在等待后才分类为图片，届时按真实 settled kind 零等待再试；仍 pending 的图片安排后续。后续携带原事件/目标、材料 IDs、动作说明及插件 marker。

防抖或后续已安排时返回 `buffered`，只证明登记/调度，不证明模型已完成或已发送。`QQPreparedContent.response` 非空是调用方早退出口。验证入口：`test_qq_rich_materials`、`test_qq_forward_source_binding`。

<a id="cleanup"></a>
## 群媒体保留与清理终态

接入群图片/语音后按当前 Bot runtime_config 的 `QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS` 计划维护，默认 0 不启用。启用时由实例锁及 monotonic 下一次时间每天最多提交一次 `attachment_maintenance` lane，沿原后台 runner 排空/错误记录，不另起失控线程。

`cleanup_media_cache` 调 store 原子收起过期记录及私有 locator，再用共享 `finish_cleanup(delete_storage=True)` 按实际存储根删文件、记录 purged/absent/failures。每批最多 2000 项，只清理超过保留期未用且未关注的群图片/语音；文档、私聊、桌面上传和生成物不属此自动清理范围。先终态再删字节，后台晚到不能复活记录；存储删除失败不是已删除。

验证入口：`test_qq_media_cache_cleanup` 的来源范围、使用/关注保护、一天一次、文件不可用及清理事件。

<a id="notices"></a>
## 通知是事件，不是伪造聊天

[normalize_qq_notice](../inbound/notices.py)规范受支持 poke：戳 Bot 可进入反应/回应，群友互戳按背景观察；无关/不支持 notice 明确拒绝。`QQInboundRuntime` 对规范后的真实 actor 继续准入、解析群/私聊身份和偏好；队列 recovery 复用同一规范化。router 的 poke reactor 已应用养成效果后才向插件发布公开事实，重复/已处理结果可早退，失败不伪造成功互动。

群友互戳优先从 operator/sender/user 中选择非 target 的实际发起者；嵌套 sender 指向另一账号时不采用其昵称。缺 message ID 时由包含参与者的事件 fingerprint 构造稳定 poke ID，避免同一秒不同人的通知在插件回执或队列恢复中混为一条。

<a id="observation"></a>
## 背景记录与主动观察分离

[QQPassiveMessageHandler](../inbound/observations.py)读取宿主背景策略 all/denylist/off；兼容 allowlist/whitelist 为 all、blacklist 为 denylist，背景上下文策略不是执行权限。禁用时返回明确 ignored 原因，不影响另行准入的回应回合。

忙碌、已有队列工作或需补齐转发/附件时提交 passive 工单；提交失败是 record_failed，不是已记录。空闲且无需补齐可直接调用共享 `record_passive_qq_message`，失败时携带同一 source identity 入队恢复。记录成功才按策略考虑 attention，未指向 Bot 的命令只记录，不成为主动观察机会。子代理选择对 attention 的暂停仍由其 owner 读取同份偏好，不能由“已经记录”推导“必须回应”。

验证入口：`test_qq_passive_memory_record`、`test_qq_group_attention`、`test_qq_queue_processing_fence`。

<a id="record-identity"></a>
## 失败重放的稳定记录身份

[record_ids](../inbound/record_ids.py)优先保留冻结 `passive_memory_source_id`，否则以已准入 source message 生成 `qq-passive:<profile>:<character>:<identity>`；无来源时不凭空造确定 ID。直接被动记录入口遇到无消息 ID 的事件先发宿主 UUID，再把同一 ID 带入失败恢复。queue 的 `_load_recorded_passive_payload` 与共享入库复用此身份，使本地及 MemCore 重放幂等，不因媒体补齐重写相同历史。

<a id="plugins"></a>
## 插件发布、请求租约与结算

[QQPluginInputBridge](../inbound/plugin_input.py)用宿主 issuer 产生 conversation ref，绑定当前 profile/session/character、user/group 和实际 actor profile；群 stable actor 从真实事件取得，私聊也保留核验后的实际发起者。插件不能靠消息正文、引用作者或订阅内容自行选择会话/身份。

消息发布只 emit typed direct/group event 的公开 summary 与有序 parts；声明订阅决定观察、记录或请求回合，不把 publication 当成模型完成。poke 发布的是实际互动结果，不发宿主私有提示。broker 不可用/发布失败记录降级事实；取消继续抛出。

`scope/marker` 保持 `_plugin_inbound_turn_id` 与 required 标志；required 但缺 router/key 时拒绝 `agent_turn_scope_expired`。队列 `defer_payload` 延续同一请求；后续任务取得 lease，调度失败关闭 coroutine 并 abandon，任务结束仍未消费也 abandon，不能留下永远 pending 的请求。

结算区分已排队/干预受理（仍待后续）、停止/忙碌/重复/排队失败等未开始状态，以及实际模型和交付失败；模型未收到 final 不是 completed，文件发送失败也保留失败原因。验证入口：`test_qq_plugin_runtime_wiring`、`test_plugin_qq_inbound_turns`。
