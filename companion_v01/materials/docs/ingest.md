# 材料接入、来源获取与失败重试

返回[材料地图](../README.md)。接入把真实来源转换成已有附件台账，不负责渠道发送、模型阅读或生成物管理。台账/清理见 [inbox](inbox.md)，公网公共约束见 [network](../../network/README.md)。

<a id="service"></a>
## 服务与来源身份

[AttachmentIngestService](../ingest/service.py) 组合来源物化、公共下载、远程媒体、处理、元数据和重试方法，共用 Store、inbox、视觉服务、当前/历史根、workspace resolver、`source_fetcher` 与 public resolver。正常宿主通过 [engine_services/materials](../../engine_services/materials.py) 复用实例及 BackgroundTaskRunner 的 attachment lane；直接构造且未传 runner 时才建立默认池。

[QQAttachmentIngestService](../../channels/qq/inbound/attachment_ingest.py) 继承共享服务，注入绑定 transport 的来源获取方法。QQ 入口先确定消息/作者/引用与私有 locator；共享层不从消息文字构造任意 OneBot endpoint 或读取本机路径。桌宠明确选择本地路径/当轮 ID；工作台 URI 由既有 resolver 授权定位。`private_asset_scope` 在入口使用可信私人映射，后台沿已捕获记录中的 owner/profile/session 工作。群记忆镜像不复制私人文件或给予群访问权限。

<a id="local"></a>
## 本地导入与工作台登记

[requests](../ingest/requests.py) 的 `ingest_local_file` 检查真实普通文件，清理名称并按共用材料 kind 规则建立 pending，然后同步处理可信源；返回再次读取的实际记录，不以收到路径当作 ready。`register_workspace_file` 只接受可解析的 `workspace:` 文件，在当前账户/会话按 URI 找活跃记录，pending 直接返回 already_registered；其他已有记录按现有重新处理路径更新，保存 URI 而非把外部工作区变成可删托管副本。

[local_sources](../ingest/local_sources.py) 只扫描用户显式选择的路径：默认最多 40、硬上限 100 个文件，最多访问 120 个目录；仅接受允许扩展名、非空且不超过 1 GiB 的文件，忽略隐藏路径及依赖/构建目录，按规范化路径去重。递归由调用方决定，预算/不可读/不支持类型均进入 skipped；不要把有界扫描写成全目录成功。该桌宠扫描预算不等于每种内部导入都强制同一网络下载限额。

<a id="storage"></a>
## 物化与托管所有权

[file_storage](../ingest/file_storage.py) 负责文件名、后缀和日期目录；[contracts](../ingest/contracts.py) 定义类型、远程预算、`RemoteMediaDescriptor` 和 `AttachmentMaterializationError`。目标目录及文件解析后必须位于当前托管根。复制/字节写入先写同目录 `.part` 再 replace，失败移除临时文件；来源文件本身不因此删除。普通可信本地导入独立复制，是否检查 QQ 字节预算取决于实际调用参数。

已有文件名通过可用后缀避让，不将这种文件名检查描述成跨进程独占分配或数据库事务；生成物独占路径另归 generated。记录可继续解析历史根中的原副本，不因目录变化就搬迁、删除或重新分配原材料。

<a id="sources"></a>
## 来源获取、私有 locator 与鉴权

[sources](../ingest/sources.py) 按以下路径物化：workspace URI → 显式可信本地源/本记录托管副本 → 注入的 source_fetcher → 公共 URL；没有可用来源返回 None，由处理器记真实失败。`source_fetcher` 不存在时不会假称已读取 QQ 文件。

[QQ attachment_sources](../../channels/qq/inbound/attachment_sources.py) 通过已绑定 OneBot transport 调用 get_image/get_file：base64 先限制编码长度、严格解码再限字节；本地缓存路径必须 strict resolve 为普通文件并位于配置的绝对缓存根中。payload 的 file token 即使形似路径也只是传给来源 transport，不因此取得任意宿主文件读取权。鉴权归 transport，不能把其凭据转发到公网媒体下载。

私有 source 的尝试记录仅对已登记 locator 更新，按原 owner/session/attachment 保存 route/status/reason/time。成功物化后清除 locator；失败保留既有恢复线索。对外只显示安全状态，不把 URL、token 或宿主缓存路径带入材料摘要。locator URL 的语法检查并不替代真正联网时的公网校验。

<a id="public-download"></a>
## 公网下载的逐跳证明

[downloads](../ingest/downloads.py) 委托 network 的 URL/DNS/HTTP 实现完成：拒绝凭据 URL、非 HTTP(S)、私有/本机地址，按既有 Fake-IP 条件做公网解析兼容，固定已核验 IP 连接并保留原 Host/SNI/证书身份。材料层在读取前再次 `validate_response_peer`，无法证明或不匹配都停止；每个 response 无论成功、跳转或异常均关闭。

- 不自动盲跟跳转：逐跳解析 Location、重新验证公网目标，限制次数并禁止 HTTPS→HTTP。请求过滤 Authorization、Proxy-Authorization、Cookie；重定向探测还剔除 Host/Connection 等输入头。
- `_download_to_path` 同时检查 Content-Length、逐 chunk 累计字节和总截止时间，写 `.part` 后原子 replace；超限/超时/网络失败保留稳定错误并清临时文件。
- 公共 JSON 读取有独立字节预算、状态与 JSON 对象校验，不把 malformed/重定向响应当成功 API 数据。
- 域名解析失败、Fake-IP 兼容不可用、peer 未证实是不同错误，不把访问环境故障错写成用户提供内网链接。

这里只证明经过 pinned HTTP 的请求；不能把这些保证延伸到 yt-dlp 的全部内部网络请求。

<a id="remote"></a>
## 远程媒体与部分成功

[remote_sources](../ingest/remote_sources.py) 选择直链、受支持平台解析或 B 站单视频信息；[remote_downloads](../ingest/remote_downloads.py) 按 descriptor 模式下载。direct/B 站 API 流走上述公共下载。B 站多段需要 ffmpeg，逐段累计大小再 concat 为 building 文件，成功后 replace；清理 segments/concat/building，缺少工具或合并失败明确返回错误。

[remote_media](../ingest/remote_media.py) 对每个 URL 分别验证、创建 pending、下载、记录规格、处理为可用材料，返回成功 items 与失败 failed；`ok=bool(items)` 允许部分成功，不能据此宣称所有链接成功。yt-dlp 下载的材料化错误只在可提取 B 站 fallback descriptor 时再走 API，否则保留失败。

对外 URL 只给安全 origin，source_event_id 使用指纹。同来源新材料真正成功后，才在同一 owner/session 有界查找并清理旧 remote_url failed 记录；匹配兼容历史原 URL 和当前指纹，不删除旧字节、不跨会话消除失败证据。

<a id="ytdlp"></a>
## 可选平台下载器边界

[ytdlp](../ingest/ytdlp.py) 验证入口公网 URL 与平台白名单，限制 allowed_extractors、关闭代理和 playlist；缺失模块或解析/下载失败有独立原因。结果挑选排除 part、元数据、字幕和封面等辅助文件，并按既有字节检查确认媒体。

配置 cookiefile 必须是真实文件、≤2 MiB，逐行 Netscape 域（含 HttpOnly）都属于允许平台才接受；不主动读取浏览器 Cookie 数据库。B 站匿名 playurl 适配在调用前临时替换提供商方法并于 finally 恢复，登录态保留原方法。该替换是进程级可变状态，不能把 finally 恢复宣称为线程隔离或“其他并发调用绝不观察到”。

<a id="links"></a>
## 显式链接与提示安全

[links](../ingest/links.py) 是宿主接入函数而非另一个服务实例：识别显式远程媒体请求、选择近期可预取链接、调用现有 ingest。QQ runner 仅在存在远程预取结果时把已处理 URL 转为安全提示说明；未实际下载的内容不能编造读取结论。近期链接选择不扩展来源访问权限。

<a id="processing"></a>
## 处理、元数据与观察

[processing](../ingest/processing.py) 先物化并保存路径/字节规格，再做内容处理；document/file 经真实图片验证可改判 image。图片需要视觉服务时提交原 owner 的观察，缓存 ready 使用相同 ready 入口；未配置/无法调度记失败，排队不等于观察完成。非观察路径使用 [file_metadata](../ingest/file_metadata.py)、[media_metadata](../ingest/media_metadata.py) 及文档预览生成材料信息。媒体帧率/时长复用 [media_inspection](../media_inspection.py)，不创建第二套转录或深度视频理解。

文件图片分类由 [references/images](../references/images.py) 核 JPEG／PNG／GIF／WebP 签名及可解码像素，不凭扩展名或来源 MIME 升级；像素上限为 `40 * 1024 * 1024`，损坏／超限保留稳定失败。分类更新原附件的 kind、MIME 和物化规格，不另分配 handle 或转码原文件；`observe_images=False` 经 `_observe_image` 继续约束改判后的图片，不调度自动观察。文件就绪、真实像素输入和模型理解分别判断，验证见 `test_qq_rich_materials`。

ready 通过 inbox/Store 的原子条件写入；失败也只记录 Store 返回的实际更新，返回 None 不补造事件。后台可能仍继续解析，但同一 ID 已 cleared 后不能恢复 ready/failed、焦点或新的材料证据，见 [观察与清理](inbox.md#observation)。

<a id="retry"></a>
## 重试只复用该记录自己的副本

[retry](../ingest/retry.py) 按当前作用域解析唯一材料；ready 返回 already_ready，pending 返回 already_pending，均不重复调度。失败记录转 pending 并保存有限 previous_error/retried_at 后提交 attachment lane；retry_started 只是受理，最终结果仍由实际处理产生。

优先恢复有效 workspace URI、原私有 locator 或已有来源名；若该记录的 storage_relpath 在当前/历史托管根 strict resolve 到普通文件，则使用托管副本。**只有可信源路径等于该记录自己的校验副本，sources 才在分配新文件名前直接复用。** 其他材料从相同文件导入仍独立复制；越界路径不作为 owned copy。重复解析失败不遗留一串孤儿副本，也不删除原字节；退出关注默认保留，显式清理才尝试删除。

<a id="failures"></a>
## 错误与验证入口

[failures](../ingest/failures.py) 将获取、超限、私有来源不可用、提供商依赖、风控、鉴权/地区限制等归为稳定 code 和有界说明。`_mark_failed` 合并原 detail，超限可附 observed/limit bytes，保留失败记录供后续核验；不把未下载、未解析或处理提交当成功。

重点测试：`test_attachment_retry_ownership`（连续失败/恢复同副本、历史根、越界、新导入独立）、`test_attachment_ingest_runtime`、`test_public_network_compat`/`test_public_url_policy`（固定 IP/Host/SNI、peer、跳转和预算）、`test_vision_inbox_completion`、`test_instance_channel_security`。本专题是实现与断言核对；真实网络、OneBot、yt-dlp/ffmpeg 与视觉提供商仍需各自运行验收。
