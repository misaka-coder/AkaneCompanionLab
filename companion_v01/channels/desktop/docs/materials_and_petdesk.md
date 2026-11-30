# 桌面材料、屏幕与 Petdesk

本目录适配共享材料与语音服务，文件持久生命周期归 [materials](../../../materials/README.md)，模型图片路由和同轮提示归Agent；原生播放/打开还需[真实执行回执](transport_and_delivery.md)。

## 附件与屏幕

[inbound/attachments](../inbound/attachments.py) 用明确附件ID在profile/session下查Store，并核对角色、拒绝cleared/failed；当轮最多取去重后40项。文件名只是材料标签，不是指令。准备图片交共享native image输入，原图缺失明确报告，不用历史latest替代；音频进入附件只证明材料接入，不代表已转录或播放。历史附件从memory_metadata.current_attachment_ids重建，缺失时保留不可用卡。

本地路径导入调用 [materials/ingest/local_sources](../../../materials/ingest/local_sources.py) 收集和校验，音频复用仅在相同材料/角色域的ready或pending_observation候选中按名称、大小、后缀及SHA-256核对。单个导入/处理失败计入skipped；导入图片不主动observe。上传文件名剥离路径并清理危险字符，暂存目录来自runtime cache；上传/本地材料本体由共享服务登记，模型输入只引用准确ID/handle。

[inbound/context](../inbound/context.py) 规范化文本和活动时间。[screen_frames](../inbound/screen_frames.py) 接最多最近5个有界data:image，有限非负时间/尺寸、最多5采样时间和有界拼图布局；原采样序列/重复时刻交给 [model_runtime images](../../../model_runtime/requests/images.py) 相邻标签。采样时间差不是视频进度，最后样本不保证等于回复送达画面；图像不含音轨，可见网页/聊天文字仍是观察材料。

[screenshots](../inbound/screenshots.py) 消费设备私有base64：编码最多12MiB，解码PNG最多8MiB、像素不超16777216且宽高需匹配，PIL验证后临时写+replace。生成物登记 `send_to_user=False`，失败删除本次目标/临时文件；模型原图构建失败仍可留下可用生成句柄，但不假称已看图。真实发送交材料发送工具，不由截图登记隐式执行。

## 材料访问

[delivery/material_files](../delivery/material_files.py) 在给定profile/session的原台账定位ready附件/生成物及实际文件；音频另核对类型/后缀或MIME。[delivery/urls](../delivery/urls.py) 仅给可打开卡片加编码后的内容URL与身份查询，链接存在不替代服务端鉴权。[views/materials](../views/materials.py) 生成面板、音频去重及上传结果；[material_actions](../material_actions.py) 把收起/清理交原materials.management，不自己管理第二份存储。

[工作台资源](workbench.md#项目与资源) 除材料账户外核对精确句柄和附件角色。内容HTTP由 [routes/workbench](../../../routes/workbench.py) 与 [routes/desktop_pet](../../../routes/desktop_pet.py) 使用 [artifact transfer](../../../materials/references/transfer.py) 构建响应，保留实例/size/MIME/hash完整性证据。前端共享reader见[工作台HTTP契约](../workbench/CONTRACT.md)：取消/切换后迟到读取不能写入新对象，HTTP成功也不独自证明文件被用户打开或播放。

## Petdesk

这是仍接线的外部 `petdesk-runtime` 兼容适配，不是当前 Next 桌宠的聊天主线；Next 的 [chat](../../../../desktop_pet_next/src/pet/chat.js) 仍通过 `/think` 读取 NDJSON。M32—41 的实施与旧窗口验收见[历史专题](../../../../docs/archive/README.md#petdesk-m3241-桥接与验收)，其中三稿因源码导航或测试直接读取而原位留存。历史退役选项不代表已移除 `/pet/*`，旧通过也不等于当前运行实例已验。

[requests](../petdesk/requests.py) 从metadata/query规范化session/profile/角色选择，转为同一engine输入和desktop_pet能力；[contracts](../petdesk/contracts.py) 定义协议、文字、安全handle与route prefix。[resources](../petdesk/resources.py) 从共享角色包构建静态资源清单和handle，解析目标服装/表情；缺失保留不可用/警告，不伪造资产。

`routes/petdesk.py` 的 `/pet/turn` 在调用模型前使用 Bot 装配传入的 `desktop.auth`；无注入时使用本机兼容授权。该对象先验管理授权，Next短期聊天token的method/path白名单不含 `/pet/turn`，不能因共用对象推定支持该token；metadata也是适配输入，不自行授予可信身份。health/snapshot/resource-manifest 及音频内容路由维持各自公开读取边界，不能泛称所有 `/pet/*` 均受同一鉴权保护；多 Bot 的 route prefix 由装配传播到端点、资源和音频 URL。鉴权与 Origin 规则见[路由边界](../../../routes/docs/access_boundaries.md#渠道入口)。

[presentation](../petdesk/presentation.py) 将共享回复转display envelope、有限分段、motion和SSE文本，保留实际status/trace；静态资产缺失记warning，协议层的默认问候是展示fallback，不是新模型输出。HTTP/SSE编排和资源响应在 [routes/petdesk](../../../routes/petdesk.py)。

[audio](../petdesk/audio.py) 调共享TTS provider准入与合成；无文字/不可用/异常返回无音频并记录安全原因，不造成功。成功音频进入带锁的临时registry，按TTL和容量淘汰，句柄和URL只接受当前route前缀、安全路径，无外链、盘符、query/fragment或路径穿越。envelope引用音频只证明已合成/登记；GET实际字节、客户端入队、播放器执行是后续不同事实。持久材料文件和该临时registry的生命周期分属各自owner。

当前路由先发静态 manifest 与文字 display，再在合成可用时追加音频 manifest/display，最终发 done；TTS 失败不撤回已发文字，不保证旧稿所述的 Edge 无条件回退。每个 router 的临时registry默认TTL 600秒、容量80项，注册/读取时淘汰，32位hex token是临时访问能力而非持久材料句柄，不是音频送达证明。

独立源码启动脚本 [start_petdesk_runtime](../../../../scripts/start_petdesk_runtime.ps1) 仍要求显式 RuntimeDir 或 PETDESK_RUNTIME_ROOT；Dev/Release、显式EXE、8项 runtimeEnv 白名单与最长20000字符限制由脚本管理，不推定外runtime源码或安装版本。health失败可只剩backend URL，但普通启动随后仍有startup-only预检，失败会在开窗前退出；`-SkipStartupSmoke`是显式绕过而非默认。CheckOnly先退出；DryRun不启动runtime，但此前仍可能启动后端并请求health，不能泛称全程只读。完整MVP smoke会POST真实回合并可能合成音频；startup-only不POST turn，二者也都不证明人工听到或音画同步。治理不隐式执行这些真实启动/模型命令。

预检验证的是health/manifest/snapshot/图片HTTP链，不证明客户端像素已首绘；smoke冲突flag在可能启动后端/GET health之后才校验，失败不保证零副作用。Release starter只检查所解析EXE存在，不核它是否包含最新源码，也不自动构建。[build helper](../../../../scripts/build_petdesk_runtime_release.ps1)在显式配置检验后，默认serial Cargo `--release -j 1`再`pnpm tauri:build`，各命令非零即中止，最终检查EXE存在并报告大小/日期；这些并不等于fresh源码或真实窗口已验。[Release wrapper](../../../../start_akane_petdesk_release.ps1)强制Release，只有`BuildFirst`才先调helper，未改变普通Dev/Next入口。helper的CheckOnly/DryRun不构建，但wrapper继续进入starter后仍须按前述DryRun边界判断。历史门禁、旧EXE拒验、链接器失败后修和人工确认见[M46—53专题](../../../../docs/archive/README.md#petdesk-启动门禁与release-阶段记录)，旧记录不是本轮构建或启动授权。

兼容发布工具链由独立脚本负责，历史范围见[M54—60专题](../../../../docs/archive/README.md#petdesk-操作与发布工具链)。[stop](../../../../scripts/stop_petdesk_runtime.ps1)默认筛`petdesk_runtime`进程名及解析后的EXE路径，路径不可读可能漏配；All扩大到同名，Force允许强停，不是签名身份认证或后端管理。CloseMainWindow返回只表示关闭请求，非Force留下仍运行的WARN可正常结束；Force分支调用后未再汇总确认全部退出，不能仅凭日志声称全部停止。

[doctor](../../../../scripts/check_petdesk_release.ps1)读文件/进程并可GET health、manifest和snapshot；SkipBackendHttp才跳HTTP，manifest非空与snapshot有handle不代替startup图片GET、像素首绘或fresh源码证明。[acceptance](../../../../scripts/accept_petdesk_release.ps1)先doctor再startup-only，Full可POST真实回合并进入engine/TTS及会话写入；StartBackend只传播到后续smoke，前置doctor可能先失败，不保证后端未运行时自动拉起。CheckOnly不运行子脚本，单跳doctor或smoke改变覆盖，二者同时跳过先拒绝；成功标记只对应实际选用步骤。

[export](../../../../scripts/export_petdesk_release_bundle.ps1)按明确清单复制EXE、脚本与五篇历史文档，拒绝既有输出和若干危险根路径；CheckOnly/DryRun在复制前退出，正式导出会写文件，不代表已安装、交付或可在另一机运行，也无全程失败回滚承诺。[audit](../../../../scripts/audit_petdesk_release_bundle.ps1)只读核schema、所列安全相对路径及大小/哈希、实际文件和有限禁项，忽略命名缓存段；不是作者签名、通用秘密扫描或可执行代码沙箱。[pipeline](../../../../scripts/release_petdesk_bundle.ps1)的CheckOnly不调子脚本，DryRun调build DryRun/acceptance CheckOnly/export DryRun；正式模式可构建、验收并导出，写summary和manifest后两次审计，任一步失败不撤销先前副作用。SkipAcceptance可产成功制品但无验收；summary的`ok`在最终audit前写入，backendUrl仅规范化而非通用秘密清洗，不能凭summary代替最终回执或发布安全审查。治理不执行这些命令或打开旧bundle。

## 验证

- [desktop_current_attachments](../../../../tests/test_desktop_current_attachments.py)、[desktop_workspace_panel](../../../../tests/test_desktop_workspace_panel.py)：当前明确附件、重复音频、面板动作与材料作用域。
- [desktop_screen_vision](../../../../tests/test_desktop_screen_vision.py)、[desktop_satellite_local_capabilities](../../../../tests/test_desktop_satellite_local_capabilities.py)：屏幕时序、截图校验和生成物边界。
- [workbench_resources](../../../../tests/test_workbench_resources.py)、[desktop_completion_file_scope](../../../../tests/test_desktop_completion_file_scope.py)：精确PNG/完整性头、跨材料域拒绝、真实文件交付坐标。
- [petdesk_bridge](../../../../tests/test_petdesk_bridge.py)、[tts_provider_selection](../../../../tests/test_tts_provider_selection.py)、[plugin_tts_service](../../../../tests/test_plugin_tts_service.py)、[irodori_integration](../../../../tests/test_irodori_integration.py)：协议资源与共享TTS；生产设备音频播放需单独验收。
- [petdesk_runtime_starter](../../../../tests/test_petdesk_runtime_starter.py) 是脚本/文档静态契约断言，不运行真实启动器；[petdesk_mvp_smoke](../../../../tests/test_petdesk_mvp_smoke.py) 使用临时本机HTTP fixture和假媒体字节，不是生产模型、原生窗口或真实听音验收。M36/M41原位路径及关键边界仍被真实测试读取，不能迁址后改测试绕过。
