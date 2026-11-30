# TTS 插件首次升级与更换

本文说明当前 TTS 插件安装、执行准入与绑定变更；开发边界见[语音地图](../companion_v01/voice/README.md)和[插件地图](../companion_v01/plugins/README.md)。

TTS 实现由 `tts` v1 / `synthesize` 服务提供。第一方插件 id 是 `akane.tts`；
角色包中的 `provider.tts.edge` / `provider.tts.gpt_sovits.local` / `provider.tts.irodori.local`
是声线引擎标识，不是插件 id。已有声线和连接继续使用原配置；Irodori 配置与字幕选项见[插件说明](../plugins/akane_tts/README.md)。

## 首次安装

本次源码升级不会自动安装或授权插件。没有提供者时，发声入口返回不可用，文字仍保留；
宿主已不再构造备用 Edge/GPT 客户端。

1. 通过当前第一方市场供应发布 `plugins/akane_tts`，或在开发实例使用下面的源码 stage 入口。
   发布供应可用 `python scripts/build_plugin_market.py --output <发布目录>`；
   该工具沿现有 `plugins/market.toml` 构建制品，不修改活动实例。
2. 配置现有依赖供应；当前源码声明 `capcore-adapter-speech[edge]>=0.1,<0.2`、`akane-plugin>=0.14,<0.15` 与 `aiohttp>=3.8,<4`，部署时仍核对所选制品的真实声明。
   运行环境须能找到 FFmpeg；安装/健康检查不访问 Edge 或启动 GPT 模型。
3. 核对 stage 返回的权限，然后安装：`service.provide`、`resource.read`、
   `artifact.write`、`network.read`、`connection.tts.read`。安装许可与用户执行审批分别处理。

以下 PowerShell 示例使用隔离实例地址及占位路径；管理 token 从已有安全环境变量读取，
不要写进脚本或命令日志。地址、实例 id、目录应改成部署者自己核对的值。

```powershell
$ttsAdminBase = 'http://127.0.0.1:41000'
$ttsAdminHeaders = @{ 'X-Akane-Admin-Token' = $env:AKANE_ADMIN_TOKEN }
$ttsStage = Invoke-RestMethod "$ttsAdminBase/admin/plugins/stages/source" -Method Post -Headers $ttsAdminHeaders -ContentType 'application/json' -Body (@{ source_path = (Resolve-Path './plugins/akane_tts').Path } | ConvertTo-Json)
$ttsStage | Select-Object ok, stage_id, plugin_id, permissions, reason
```

核对上述声明后执行安装；不要忽略 `ok=false` 或 stage 的失败原因。

```powershell
$ttsInstalled = Invoke-RestMethod "$ttsAdminBase/admin/plugins/stages/$($ttsStage.stage_id)/install" -Method Post -Headers $ttsAdminHeaders -ContentType 'application/json' -Body (@{ approved_permissions = $ttsStage.permissions } | ConvertTo-Json)
$ttsInstalled | Select-Object ok, status, reason
Invoke-RestMethod "$ttsAdminBase/admin/plugins/status" -Headers $ttsAdminHeaders
```

市场制品用既有只读公开浏览入口 `GET /plugins/market` 获取摘要，再调用需管理鉴权的
`POST /admin/plugins/market/akane.tts/stage`，JSON 为 `{"digest":"已核对的 sha256"}`。
已有 wheel 也可通过 `POST /admin/plugins/stages`，JSON 为 `{"wheel_path":"本地 wheel 路径"}`。市场浏览不导入或安装代码，选择摘要也不构成安装许可；stage/probe会执行加载与注册，不是OS沙箱，prepare成功不等于后台健康或真实模型就绪。具体边界见[安装管理专题](../companion_v01/plugins/docs/installation_and_management.md)。

首次安装失败时没有可用版本，会继续保留文字；已有版本升级失败时查看
`last_candidate_failure` / stage 原因，区分候选未发布、旧活动集合可用与回滚失败；不能保证所有失败都恢复可用旧版本，`rollback_failed`须核实际运行状态。busy也可能已消费stage，按`stage_consumed`／`retry_action`重新暂存，不用旧stage ID或旧宿主执行分支掩盖失败。

## 用户执行准入

第一方能力 id 为 `akane.tts.service.tts.v1.synthesize`。普通 HTTP、桌宠、实时或程序服务调用
仍按当前能力审批与实例策略判断；旧声线配置和旧宿主许可不会自动复制为新插件许可。
待审批的普通调用会产生当前审批系统中的请求。
可从现有审批页面或 `GET /capabilities/approval-requests` 查看对应用户的请求，按原审批流程决定。
后台发声不等待隐藏对话、不循环重试；批准后由新的请求发声，不重放旧语音命令。

**宿主已选 QQ 回复配音是固定用途的内部消费入口**，不要求给发言者另授普通工具执行批准；
普通审批的 disabled 也不作为该回复消费的开关。这不是模型工具、插件 IPC 或业务参数可选的通用免审权限。
服务停用／撤销、owner-only 的可信 actor 检查、schema、预算、取消和音频校验仍有效。
QQ 可沿用指定所有者的声线配置，但原 profile／会话／角色及可信 actor 不因此改签为主人。
临时回复音频不等于普通工作台文件，合成成功也不证明 QQ 上传、发送或实际播放成功。
具体边界与定向测试见[合成与播放](../companion_v01/voice/docs/synthesis_playback.md#service)。

第三方插件不会自动继承第一方的安装权限、连接权限或用户许可。

## 保存绑定并激活

先安装并批准目标制品，核对准确 id、`tts` 服务版本和方法。实例选择文件位置为
该实例运行布局的 `config_dir/plugin-selections.json`；不要误改另一个实例。
下面例子中的 `demo-instance` 和路径只是占位值。安装管理链创建此文件后，先只读核对：

```powershell
python scripts/set_tts_service_binding.py --path './demo-instance/config/plugin-selections.json' --instance-id demo-instance
```

工具核对 schema 与实例 id，输出当前 TTS 绑定及文件 SHA-256，不输出其他配置。
保留这次核对的摘要，再保存目标绑定：

```powershell
python scripts/set_tts_service_binding.py --path './demo-instance/config/plugin-selections.json' --instance-id demo-instance --plugin-id akane.tts --expected-sha256 '上一步返回的64位摘要'
```

工具只改 `tts` v1，保留其他字段，使用临时文件替换，并在替换前再次核对原始字节。
`plugin_selection_conflict` 表示观察到了他人改动，应重新核对；不要盲目用新摘要覆盖。
它不是跨任意编辑器的事务锁，操作期间不要并发手工保存同一文件。
`saved` / `activated:false` 只表示配置保存成功，此时当前服务仍使用旧代次。

随后调用真实管理重载入口，不需要重启整个后端：

```powershell
$ttsReload = Invoke-RestMethod "$ttsAdminBase/admin/plugins/restart" -Method Post -Headers $ttsAdminHeaders
$ttsStatus = Invoke-RestMethod "$ttsAdminBase/admin/plugins/status" -Headers $ttsAdminHeaders
$ttsReload | Select-Object status, reason, generation, last_candidate_failure
$ttsStatus | Select-Object status, reason, generation, service_bindings, plugins
```

只有新 generation 发布成功后，尚未开始合成的请求才使用新绑定。正在合法执行的分段保持原代次；
排队中的分段在出队时取新绑定。取消或角色切换使旧命令失效，不会把它重新签给新角色。
停用、撤权则优先拒绝旧链的受保护操作。

选择文件的非敏感示例：

```json
{
  "schema_version": 1,
  "instance_id": "demo-instance",
  "overrides": {"akane.tts": true, "example.tts-tone": true},
  "service_bindings": [
    {"service_id": "tts", "version": 1, "plugin_id": "akane.tts"}
  ]
}
```

`example.tts-tone` 是第二个 SDK 示例，只输出可解码的测试音，不是可听懂的语音模型。
隔离验收已用它验证从实际 stage/install、绑定文件、管理重载和 HTTP 取音频的替换链。
生产中使用自己的 TTS 服务实现替换这个示例。

## 诊断与恢复

- 绑定非法：保存器拒绝；直接手改了非法 schema 时，重载失败，检查候选失败原因。
- 目标未安装、被停用或多个提供者没有明确绑定：服务不可用，不改用 Edge。
- 普通调用新插件待审批：查看新能力的审批请求，旧插件批准不能代替它；固定 QQ 回复消费按上节用途判断。
- 配置或参考音频错误：修正原声线配置；新请求才重新读取。
- 合成终态未知：保留未知，不自动再次合成。同一 VoiceCore 命令只恢复可核验的原音频。
- 丢失播放完成回执：不凭空补“已播放”，不自动重播没有当前客户端归属的旧音频。

HTTP 成功响应分别提供声线引擎 `X-Akane-TTS-Provider` 和宿主签发的实际来源
`X-Akane-TTS-Service-Provider` / `X-Akane-TTS-Service-Generation`。错误响应的活动声线为空，
`X-Akane-TTS-Reason` 保留原因码。产物登记成功不表示客户端已经播放。

受控链测试、性能对照与真实桌面未验项分别见
[实施记录](archive/plugin_system_v2_20260908/plugin_tts_service_implementation_20260911.md)。
