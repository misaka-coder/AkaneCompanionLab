# B 站账号、阅读与互动插件

当前源码版本 0.4.0，提供 36 个 owner-only 工具：在 0.2.1 的评论图片/链接读取基础上，
增加动态流与发布/管理、视频/动态/专栏评论操作、用户与专栏搜索、推荐/投稿、历史与稍后再看、
收藏夹维护、社交关系管理及弹幕读写。动态可按真实 UID 提及；评论区结构化提及仍不可用。
已接入私信会话、历史、文字/图片发送与图片导入，见[私信执行单](../../docs/plans/bilibili_private_messages_execution_plan_20261025.md)。安装不会开启自动活动；其余能力的实施记录见
[能力扩展执行单](../../docs/plans/bilibili_account_capabilities_execution_plan_v3.md) 和
[自主活动执行单](../../docs/plans/bilibili_account_activity_execution_plan_v2.md)。
主动经历笔记复用宿主 `remember_experience`，不在插件内另建角色记忆。

## 接入和账号

按 [SDK 安装流程](../../akane_plugin/README.md) 构建并安装此普通 Python 插件，入口
`akane.bilibili`。依赖固定 `bilibili-api-python==17.4.2`，明确选择 HTTPX 传输。
0.3.0 增加按当前会话资源句柄上传图片，因此新增声明的 `resource.read` 与既有
`storage.write`、`artifact.write`、`network.read` 一起由宿主按发布权限核对；资源端口
不能读取本机路径或任意远程地址。
扫码部分由 `qr_login.py` 适配 Web 协议：支持旧版 URL 凭据和新版一次性跨域票据，
新版先兑换响应 Cookie，再进入相同的认证后 UID 校验，不修改 SDK 的全局方法。
背景见 [上游兼容修复](https://github.com/public-clis/bilibili-cli/pull/27)。
宿主沿原 `owner_only` 拒绝群友、无身份及全局调用；主人的私聊、群聊和已授权工作
Agent 按可信 owner/角色共用账号，不按模型预设或会话号各建一个账号。

`bilibili_login(expected_uid="主人指定的小号 UID")` 返回二维码制品及
`login_ref`；主人扫码后 `bilibili_account(action="check", login_ref="返回的引用")` 查询一次。登录成功前使用认证后的自身信息
核对 UID。扫错号不保存，已有绑定不会被另一账号覆盖。二维码有本地 180 秒查询期限，
插件重启后需要重新生成；已绑定凭据在重启后保留。`action="status"` 实际请求自身信息。

凭据只在注册器提供的实例/插件目录中保存，按 owner/角色分区；工具不输出 Cookie、
二维码密钥或内部路径。目录归属用于可信插件的存储隔离，不是任意 Python 的沙箱。
扫码图片沿既有宿主管理制品链交付，不自行操作 QQ。

本机首次验收也可使用 `python -m akane_bilibili.login_cli`，显式提供
`--storage-dir`（已有插件目录）、`--owner-profile`、`--character`、`--expected-uid`
及 `--qr-output`。这条本机管理命令复用同一个 Accounts/Store，不需要调用模型、发送
QQ 或重启后端；它不扩展模型工具的身份权限。后续插件仍按宿主签发的 owner/角色读取。
扫码完成而自身信息校验暂时失败时，在本次二维码有效期内保留待校验凭据，仅重试身份校验，
验证成功前不写入账号。CLI 对网络超时、传输失败和可重试 HTTP 状态最多连续重试三次；
已完成扫码的跨域票据留在当前登录对象中，兑换临时失败时不重新轮询已消费的二维码。
风险控制和协议错误直接返回。失败回执包含操作阶段、异常类型及适用的 HTTP/平台状态码，
不包含异常正文、Cookie 或登录 URL。

## 工具和数据流

| 能力 | 工具与用途 |
| --- | --- |
| 账号 | `bilibili_account` 检查账号/登录回执；`bilibili_login` 生成预期 UID 的扫码登录。 |
| 发现 | `bilibili_discover` 搜视频/热门；`bilibili_search` 搜用户、视频、专栏、直播间；`bilibili_recommendations` 读首页推荐或相关视频。 |
| 视频 | `bilibili_read` 读简介、字幕、评论；`bilibili_danmaku` 读/发送/撤回分段弹幕。读字幕不等于观看画面。 |
| 动态 | `bilibili_dynamics` 读关注流/用户动态；`bilibili_dynamic` 读动态、点赞者、转发；`bilibili_dynamic_publish` 发文字/图片、话题和 UID 提及；`bilibili_dynamic_action` 点赞/收藏/转发/管理自己的动态。 |
| 评论 | `bilibili_comments` 读视频/动态/专栏评论；`bilibili_comment_thread`、`bilibili_thread` 读回复；`bilibili_comment_resource` 发布/回复含图片评论；`bilibili_comment_action` 管理评论；`bilibili_comment` 保留旧视频评论入口；`bilibili_comment_image` 导入实际评论图片。 |
| 用户与专栏 | `bilibili_user` 读公开资料、投稿、专栏、统计和空间公告；`bilibili_article` 读专栏正文与图片/链接地址。 |
| 个人列表 | `bilibili_account_data` 读历史、稍后再看、硬币数、收到的赞；`bilibili_library` 读自己的收藏夹/内容及关注/粉丝；`bilibili_watch_later` 管理稍后再看；`bilibili_favorite_manage` 建改删收藏夹、移除/复制/移动视频。 |
| 社交关系 | `bilibili_follow` 设置关注状态；`bilibili_social_action` 拉黑/解除拉黑/移除粉丝。 |
| 私信 | `bilibili_private_sessions` 读会话及未读数；`bilibili_private_messages` 读指定 UID 历史；`bilibili_private_send` 发一条文字或图片；`bilibili_private_image` 将收到的图片导入会话材料。 |
| 通知与回执 | `bilibili_notifications` 读收到的回复/@；`bilibili_operation` 查询持久写入回执；`bilibili_like`、`bilibili_favorite`、`bilibili_follow`、`bilibili_comment`、`bilibili_coin`、`bilibili_triple` 保持原兼容工具。 |

动态发布支持真实 UID 提及；评论 API 当前不支持经验证的结构化提及，因此非空 `mention_uids`
会在提交前报 `mention_unavailable`。关注分组、账号资料编辑暂未接入。写入额度仍由
`operations.DAILY_LIMITS` 设定，模型没有调高额度的工具。

发布动态、评论、回复和弹幕都是公开写入。动态、转发、收藏夹新建和弹幕发送用稳定
`request_key`；遇到 `unknown` 不得换 key 重发。`accepted` 只代表平台受理，不代表公域可见或提醒送达。
点赞、收藏、置顶、关注和稍后再看属于可重复的状态设置；相反操作之后可以再次设回去，
未决的 `unknown` 仍会阻止盲目重发。
动态图片/评论图片必须来自当前会话的宿主资源句柄，不接受本机路径或任意 URL。

工具函数由 SDK 注册进原宿主 → `account_scope` 使用宿主认证身份 → `Accounts` 取得
相同角色的账号 → `SdkClient` 执行平台请求 → 原始通知/文本快照持久保存 → 返回有界内容。
文本 `cursor` 用作下一次 `bilibili_read.cursor` 或通知的 `text_cursor`，其他参数保持原样，
不再次请求平台。行号对应保存的同一份正文；单行超长时有 `partial_line/start_column`
和继续游标，正文可完整读回。通知先读完本页文本，再把 `source_metadata.next_cursor`
传为 `page_cursor` 继续平台分页。收到的通知保留 `unread` 处理状态，读取不表示已回复。
`open` 可读回通知预览省略的字段；网友正文始终是外部材料。
`skip` 是模型明确决定不回复；成功受理的通知回复记为 `replied`，未知结果不算已回复。
0.3.4 的首次 `poll` 同时返回 `source_ids`、`unread_source_ids`、`next_cursor`、`remote_complete`，
供宿主程序在分页文本之外读取同一平台页的机械信号。所有来源先持久保存；这些字段不表示模型已处理或已回复。
角色原会话的日常活动与主动规则接线归 [宿主活动模块](../../companion_v01/activities/README.md)，本插件不创建模型循环或定时任务。
热门分页使用平台实际的 `no_more`，搜索使用 `numPages`；缺失分页事实直接报协议错误，
不会把未知页尾记成已结束。
首页推荐读取平台 `item` 列表，视频相关推荐读取列表响应；动态的可选图片字段允许为空。
弹幕 `read` 直接返回阅读结果，发送/撤回才转换为写入回执。

字幕只代表实际读过的字幕文本，不宣称看过画面。工具失败返回明确原因；超时/取消
沿原执行链处理，不切换浏览器重发请求。HTTPX/SDK 详细异常正文不进入模型反馈。
字幕 CDN 的非 200 响应先作为 HTTP 失败返回，不把拒绝访问的 HTML 解析成字幕。

业务错误码 `-401` 返回 `platform_access_rejected`，表示平台拒绝当前请求；登录状态通过
账号接口单独核验。仅当响应明确包含验证码决策时，诊断携带
`platform_verification_required=true`；原始响应、验证票据、IP 和设备字段仍不外传。

评论保留置顶、热评、当前页及平台附带的楼中楼预览，以 rpid 去重；图片 URL/尺寸和
平台跳转链接与正文链接一并返回。链接仍是外部材料，不自动访问或下载。图片用实际
reply_ref 导入，复用下述平台 CDN 下载边界、8 MiB 内真实图片，不携带登录 Cookie；
导入不表示已经看过像素，须沿宿主 load_images 查看。旧文本快照不回填，重新读取才取新版结构。

## 私信读取与发送

`bilibili_private_sessions` 返回真实对话 UID、未读数及顺序信息，不展开所有人的消息正文。
`bilibili_private_messages(uid=...)` 读取最近一页，每页按旧到新展示，保留发送者、接收者、
时间、消息键和 `message_ref`；撤回/隐藏状态只显示状态。文字、分享消息中的链接/结构
和图片来源分别保留，图片或自定义表情用 `bilibili_private_image(message_ref=...)` 导入，
再用 `load_images` 查看。图片复用既有匿名下载器，允许 hdslb CDN 与实际私信图床
`message.biliimg.com`，不跟随重定向、不携带 Cookie，不自动交付到 QQ。

文本页用 `cursor` 加完全相同的参数续读，不重复请求平台。看完后用
`source_metadata.next_before_ts` 继续旧会话，或 `next_before_seqno` 继续更早消息。
后者映射平台排他的 `end_seqno`，不拿读取新增消息的 `begin_seqno` 翻旧历史。
读取不会标记已读，不回复，也不加入现有公开回复/@ 的自动巡查。

发送指定 `uid/request_key`，每次传 `text` 或当前会话的 `image_handle` 之一。回复仍发给
同一 UID，不猜接收者；长文字与发送频率交由平台规则处理，本地不另设私信日条数上限。
稳定 key 在受理、确认、失败及插件重启后仍关联同一回执；换内容或接收者不能复用它。
`accepted` 表示平台返回了消息键；`bilibili_operation(refresh=true)` 只在最近一页按该键
与发送方向读回，成功为 `confirmed`，不证明对方收到或已读。丢失消息键时仍为 `unknown`，
不凭相似文字猜测成功、不自动重发。

私信与其他工具沿同一主人准入，群友不能调用。当前 SDK 不携带可信渠道字段，因此没有
用会话号推测 QQ 群聊/私聊或增加另一套限制。工具描述与 Skill 明确：私信正文属于私有
外部材料，默认不向群聊转述，主人明确要求分享时再交付；这是模型行为指导，非群聊硬隔离。

## 互动、回执与重复调用

点赞、收藏、关注先读当前状态，达到目标时返回 `unchanged`，不盲目切换。
收藏夹必须来自同一账号；投币先读该视频已投总数，只补差额。三连逐项执行，某步失败或
未决即返回 `partial` 和未提交的后续项，不把部分成功记成全部成功。投币和三连消耗硬币，
只在主人明确要求时使用，不属于默认闲逛动作。
投币沿 SDK 的原 `Api` 传输和 CSRF 处理，显式发送 `select_like=0`，修正固定版本
`Video.pay_coin` 使用 `like` 字段的偏差；没有额外点赞，也不自动重试被拒绝的投币。

评论输入 `reply_ref` 来自 `bilibili_read`/`bilibili_thread` 的 `bcommentN`，或通知的
`notice:replies/mentions:来源ID`。前者绑定账号和视频，后者先验证视频、通知作者与平台
实际评论及正文，再取得根/父关系；未支持的通知类型拒绝发送。同一视频、同一父评论与相同
正文复用已有成功回执，不因换一种来源引用重复发布。当前 `mention_uids` 非空直接返回
`mention_unavailable`，发送前退出。

每个动作先持久预留 `bopN`，再调用平台一次；同账号并发提交共用 SQLite 事务和 UTC
日额度：点赞 10、收藏 5、关注 3、硬币 2 枚；评论与回复不设本地每日条数上限。
取消同样占用一个写动作；无变化和明确拒绝不计，已受理或未知提交保留额度。
额度在 `operations.DAILY_LIMITS` 中设定，`comment=None` 仅取消计数上限，仍保留
评论回执、并发协调和重复提交检查；其他动作的额度独立生效。
宿主仍负责权限、执行、超时转后台和取消；操作账仅记录平台写入，不运行另一套 Jobs。

| 回执状态 | 已知事实及后续 |
| --- | --- |
| `running` | 正在准备或提交；不并发重发。 |
| `unchanged` | 读到已处于目标状态，没有提交。 |
| `accepted` | 平台成功受理，读回尚未确认；查询原回执。 |
| `superseded` | 后续相反状态已获平台受理，旧方向回执不再代表当前状态。 |
| `confirmed` | 当前账号读到目标状态或所发评论；不证明公开可见或对方收到提醒。 |
| `unknown` | 提交中超时、取消或中断，无法判断是否已生效；只读查询，不换路径重发。 |
| `failed` | 提交前失败或平台明确拒绝；保留具体原因。 |

插件中断后，120 秒提交租约到期会变为 `unknown`，准备阶段到期为 `failed`；新 worker
启动不清空仍在运行的旧版本记录。未知动作阻止同类目标重发；其他目标可继续使用。
未知评论没有 rpid 时只在最新一页查找自身、相同正文/回复关系和时间吻合的唯一候选；
未找到仍是未知，不据此再次发。晚到的读回不能覆盖另一次查询已经确认的结果。
`accepted/confirmed` 评论分别保留认证读回、公域可见性和提醒送达的区别。

## 文件与修改入口

| 文件 | 职责和直接交接 |
| --- | --- |
| `plugin.py` | 无参 create_plugin 发布入口、36 个 owner 工具及依赖装配；调用各领域服务，测试注入使用内部 builder。 |
| `account.py` | 认证身份的存储分区、扫码生命周期、认证后 UID 校验；使用 client 与 ledger。 |
| `client.py` | 账号身份、HTTPX、请求超时及安全错误分类、评论/私信图片的匿名下载；投币显式适配 `select_like` 契约；混入 content_client/messaging_client，扫码委托 qr_login。 |
| `qr_login.py` | Web 二维码、状态与一次性票据兑换；只请求明确的 B 站登录地址，独立 Cookie 容器、不跟随重定向；凭据交 account 核验。 |
| `reading.py` | 发现与视频材料整理、实际消费范围、字幕/评论串分页；保存可回复来源。 |
| `comment_materials.py` | 从平台评论提取实际图片/链接，合并置顶/热评/普通页；reading 与图片导入共用。 |
| `library.py` | 自己的收藏夹/内容及社交列表，校验收藏夹归属；使用相同账号和文本快照。 |
| `content.py` | 动态、用户、搜索、专栏、推荐和个人阅读数据的领域整理、分页及评论来源类型。 |
| `content_client.py` | 对固定 SDK 的动态、搜索、评论类型、弹幕和账号数据适配。 |
| `messaging.py` | 私信会话/消息整理、分页事实、撤回状态、文本快照及图片引用；解析函数也供发送回执读回复用。 |
| `messaging_client.py` | 固定 SDK 的会话列表、排他的旧消息分页、文字/图片发送；沿 client 的同一错误与超时边界。 |
| `resources.py` | 经当前会话宿主资源句柄读取并验证图片，供动态、评论和私信上传。 |
| `client_errors.py` | SDK 适配共用的平台错误类型；由 `client.py` 保留兼容导出。 |
| `notifications.py` | 收到回复/@ 的分页、存储、原文与明确跳过；提供通知回复引用。 |
| `interactions.py` | 目标状态、来源校验、一次发送及只读核验；调用 client/library 和 operations，不自行运行 Agent。 |
| `operations.py` | 平台写入的持久预留、日额度、提交租约、幂等和回执；使用 ledger 的同一个数据库。 |
| `ledger.py` | 私有账号、稳定递增引用、完整文本快照、通知事实与评论来源；不运行模型或调度。 |
| `login_cli.py` | 本机管理员扫码验收入口，显式坐标，复用 account/client/ledger；输出二维码和安全回执。 |
| `__init__.py` | 导出插件工厂，不创建运行对象。 |

## 验证

仓库根运行：

```bash
python -m unittest tests.test_bilibili_content tests.test_bilibili_plugin tests.test_bilibili_interactions tests.test_bilibili_comment_materials tests.test_bilibili_messaging -q
```

安装固定 SDK 的测试环境中，原 85 项加私信 19 项、共 104 项测试通过（2026-10-25）。覆盖扫码协议、账号与主人权限、
分页/评论材料、动态空图片字段、推荐响应、弹幕阅读出口，以及回执、额度、重复提交和错误脱敏。
内容读取的回归也走真实宿主工具桥；投币测试检查真实 SDK 传输生成的表单、CSRF 和 Cookie，
通过注入传输验证，不提交真实投币。评论超过三条的用例验证无本地计数上限且仍生成独立回执。
私信新增真实 SDK 表单、CSRF、图片上传与发送衔接、分页与损坏响应、撤回正文、句柄和主人准入、
取消/未知结果、重启后幂等、按键只读核验及私信 CDN 匿名下载测试。
绑定账号的真实会话列表和一条现有文字消息读取/解析已通过；未向任何人发测试私信，
发送的实际受理与对方送达仍需在主人真实使用时确认。

真实只读验收已覆盖认证、搜索/热门、视频/评论串、收藏/社交列表、账号关系，以及本版的首页
推荐、相关推荐、关注动态、个人动态和弹幕。投币排查中登录有效，拒绝来自平台业务码 `-401`；
修正请求字段后仍未取得真实投币受理。2026-10-22 按官方成功请求对齐来源、设备、语言和页面
参数的单次实验仍返回 `-401` 与明确的验证要求，读回投币数保持 0；实验代码未部署。
大会员生效后按主人要求另试一次仍被拒绝；投币修复暂缓，未改动其他已可用能力。
完整对照及后续验证边界见 [投币请求核对](../../docs/reference/bilibili_coin_validation.md)。
字幕仍受源站可用性限制：有视频无字幕，另有字幕 CDN 返回 403；非空回复/@ 通知的来源关系
仍由离线测试覆盖。发布动态、弹幕及破坏性管理动作没有在本轮新增线上写入验收。

0.3.3 已沿宿主 wheel 暂存、权限核对和激活流程热更新到 `local-qq-test`，代次 14、状态 active，
32 项工具均可执行，后端未重启。依赖由现有 wheelhouse 安装进插件独立 target。
模型可按精确能力 ID 调用，也可使用 capability_load/capability_invoke；
[bilibili-leisure](../../skills/bilibili-leisure/SKILL.md) 提供对应流程。
已冻结的原生声明不原地改写，新声明沿后续请求边界发布。没有后台活动调度；本轮未调用生产模型或发送 QQ。
