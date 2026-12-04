# 工作台会话与资源交接

[workbench](../workbench.py)只负责受信 HTTP 边界；状态、输入、展示和作用域由 [DesktopWorkbench](../../channels/desktop/workbench/service.py)及其组件持有，稳定契约见 [CONTRACT](../../channels/desktop/workbench/CONTRACT.md)。鉴权和解析次序见[入口权限](access_boundaries.md)。

## 会话与准确控制

端点统一调用 authorize、scope、call；阻塞 Store 读取在 worker 执行。会话创建、bootstrap、历史/事件/正文分页、持久输入提交沿真实 service，不以 URL 参数绕过 sessions.require。bootstrap 角色冲突保持 409；前台字段及分页边界由原服务和类型化 Query 校验。

stop/continue 传入准确 run/epoch/revision 和稳定 request_id，保留实际拒绝/受理，不制造第二套恢复状态。202 只证明受理，不代表模型已经消费或任务完成。工作台观察和原 inbox 的 active_turn 共用同一真实执行身份。

## 资源与项目

资源端点把已授权会话交 WorkbenchResources，读取材料、原命令进程和整个工作区只读 Git diff；不能以一个产物句柄或项目路径跨会话读取。上传复用原材料接入与限量暂存，内容响应复用 [desktop_artifact_file_response](../desktop_pet.py) 的 ArtifactBroker 完整性头。HTML 内容加 sandbox CSP，前端页面预览另有隔离；接口只交付字节和安全句柄，不公开内部绝对路径。

项目 GET/POST、空建和选择交 WorkbenchProjects，沿窄桌面鉴权在同一父会话操作；共享目录不等于共享对话身份，项目切换的实际执行坐标规则归项目/工具服务。

## 目标问题与分支

`GET/POST /workbench/custom-prompts` 仅走精确绑定 Bot 的桌面短期凭据或管理员准入；两端均先鉴权。Agent 必须属于选中物理桌面，客户端不能指定底层记忆 namespace。模板、当前启用项的独立修订和并发失败协议见[工作台契约](../../channels/desktop/workbench/CONTRACT.md)。验证 `test_workbench_custom_prompts`、`test_desktop_conversation_auth`。

goal/questions/branches 使用原目标 adapter、问题编排与分支服务。active 目标 mutation 成功后 await adapter.progress 进入既有 idle/queue 调度；CAS、答案幂等和分支边界归各自 owner。questions GET 的 offset/limit 由 Query 校验并传入原待处理分页，已保存回答的交接状态独立返回。回答与分支 202 不等于模型消费或交接成功。

## 桌宠资源与时间线

[desktop_pet](../desktop_pet.py)连接 care、项目、材料上传/读取和 music timeline。router 的 `_private_material_scope` 在主人私有策略启用时先授权，再从 query/JSON/form 获取范围并由宿主 stamp；禁用时跳过此统一依赖，但项目管理、音乐控制结果等端点仍有各自 guard。养成动作的来源引用经 `_care_origin` 生成，不相信调用方自报可信渠道。退役屏幕摘要入口保持 410。

音频附件、生成音频及通用 workspace 内容都先按 profile/session/handle 解析已有材料，再调用 artifact 响应；路径来自已解析材料，不是客户端任意文件名。养成商品与角色身份交原 care/desktop 服务，workspace summary 的内容 URL 由原桌面 URL 组件构造。

时间线准备交 music.feature.prepare_timeline → timeline.service → 原 background_tasks timeline lane → preparation → 已安装插件 handler 与原授权/broker，产物登记进 materials 后更新原状态；接收准备请求不等于歌曲已准备或播放。Petdesk 每轮音频 token 与此材料身份链不同，见[渠道入口](access_boundaries.md#渠道入口)。

验证：tests.test_workbench_sessions、tests.test_workbench_resources、tests.test_workbench_bootstrap（ASGI鉴权、分页、原生完整性头、跨域、角色冲突及历史边界）、tests.test_question_handoff（保存/受理/交接分离）。
