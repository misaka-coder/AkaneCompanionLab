# 最小静态插件市场 V1

本文是静态发行目录的构建、配置和安装入口；当前安装状态与失败恢复以[插件安装与管理](../companion_v01/plugins/docs/installation_and_management.md)为准。市场只负责分发，不参与插件运行。暂存、精确权限批准、制品发布、运行态切换、last-good、停用和卸载均由既有扩展管理服务协调；不是跨配置、磁盘与进程的单一原子事务。

## 首个真实发行目录

仓库维护 `plugins/market.toml` 中的源包及人类可读说明。先在提供当前公开 SDK 和 setuptools 的开发环境构建：

```powershell
python scripts/build_plugin_market.py
```

[构建脚本](../scripts/build_plugin_market.py)复制源码到临时目录，以 `pip wheel --no-deps --no-index --no-build-isolation` 构建真实 wheel，再写入 `.plugin-market/<sha256>/<wheel-name>`。所有条目通过索引解析校验后，使用临时文件、flush/fsync 和 replace 更新 `index.json`。wheel 和生成索引不提交 Git，构建工作目录不在源码中产生 build/egg-info。构建失败保留旧索引，不覆盖已有但摘要不符的发行文件；此前已写入的新摘要文件可以留下，不能将整目录更新描述为事务回滚。构建后端会执行项目代码，需先信任来源。

默认 Bot 从仓库 `.plugin-market/index.json` 读取。这是可浏览、选择、校验后进入安装流程的本地发行目录，不是“输入一个源码路径”的安装入口。未构建时返回 `market_index_unavailable`，UI 显示具体缺失状态，不生成假条目。

也可以把完整输出目录作为静态文件发布到受信 HTTPS 服务器，再设置 `AKANE_PLUGIN_MARKET_INDEX` 为那个真实 `index.json` 地址，重启宿主。部署须单独授权，不提供默认虚构下载地址；UI 区分“本地发行目录”和“HTTPS 目录”。首个切片的未部署范围与后来的[云端部署记录](archive/optional_media_plugins_20260906/cloud_plugin_market_deployment_20260906.md)属于不同阶段，不能将本文当作当前服务器在线状态证明。

管理员也可以设置索引的本地完整路径。这个配置是启动级可信来源，不允许模型临时提交下载 URL 来替换源。HTTPS 目录与相对 wheel 地址同源，不使用 URL 凭据、查询参数或重定向；需要 CDN 时配置实际最终目录地址。市场客户端不读取运行秘密。

## 用户与模型的安装流程

1. 控制中心唯一设置实现 `control-center-lab.html` 的“能力 → 服务与扩展 → 可选插件市场”浏览条目，查看版本、体积、运行依赖、声明权限与 SHA-256。
2. 点击“获取并检查”：请求携带浏览到的 plugin_id 与精确 hash；所选摘要已变则要求刷新。字节大小与 hash 均校验通过后才进入既有 prepare 探测。
3. 待确认候选在共享区域显示实际贡献与权限。市场声明的 id、版本、权限、hash 必须与真实探测一致，否则丢弃候选。
4. “确认权限并安装”复用现有安装操作，批准权限须与 stage 权限集合精确相等；启用、停用、回滚、卸载仍在同一已安装插件卡片中进行。目标可能为 active、waiting_dependency 或沿既有选择 disabled，应读取真实结果，不能一概宣布已运行。失败恢复可能返回 rollback_failed；busy 若返回 stage_consumed，须重新 stage 后再安装，不能盲目重用原 stage_id。

模型使用同一 `manage_extension`：`market` 返回目录；`stage_market` 传 `plugin_id` 和 `digest`（条目 `sha256`）；`install` 传暂存 `stage_id` 与完整 `approved_permissions`。没有新的市场执行工具或转换代理。现有主人/桌宠授权与操作审批仍生效，浏览本身不触发修改审批。

条目存在不代表已安装或运行依赖满足。浏览仅解析索引，不导入插件；暂存／prepare 执行加载与注册代码，但不运行健康检查或启动后台服务，成功不等于 activate 或业务可用。市场代码是管理员选择信任的 Python 代码，哈希只是完整性及选择绑定，不是安全沙箱或作者认证。用户应先信任来源，再获取检查；停用、卸载和清理状态也须分别读取，逻辑撤回不证明所有在途工作或文件已结束／删除。

## 依赖交付

首个 `akane.media-convert` 条目需要 Python 3.11+、宿主公共 SDK、FFmpeg 和 FFprobe；wheel 不捆绑这些系统二进制，市场不代装系统软件。宿主可从管理员配置的 wheelhouse/index 供给适用的 Python 依赖，缺少来源或依赖不满足会报告 dependency_error；不隐式替换宿主 SDK，见[依赖供给与准备探测](../companion_v01/plugins/docs/installation_and_management.md#probe)。该插件 activate 时的健康检查实际执行二进制，缺少时给出 `ffmpeg_not_found` / `ffprobe_not_found`；编码器能力在转换中真实验证，不能据 prepare 成功推断二进制或 GPU/模型已经可用。

## 验证与边界

- 按需运行 `tests.test_plugin_market` 的索引、摘要、manifest、HTTP 替身及取消收束测试；prepare／运行健康分离见 `tests.test_plugin_candidate_activation_gate`，busy 安装 stage 消费见 `tests.test_plugin_busy_switch`。完整构建目录 → 浏览 → 暂存 → 权限确认 → 独立进程转换 → 停用/启用 → 卸载可选 `tests.test_media_convert_plugin`，其构建与 FFmpeg 路径不是纯静态检查。

以下保留首个市场切片的验收范围，不代表本次重新执行或当前实例状态；具体后继见[媒体迁移记录](archive/optional_media_plugins_20260906/optional_media_plugin_migration_v1.md)：

- 篡改、大小不符、路径逃逸、失效选择、权限声明不符、缺失依赖与取消后的候选清理均有测试。HTTPS 请求路径用替身验证，不等同已验收公网托管。
- 前端 smoke 覆盖生产动作路由、目录空态/失败/等待、重复触发、慢目录不阻塞主视图、切换来源后迟到目录不污染新 Bot、停止后不发布结果。
- 浏览器在临时隔离实例上查看真实 API 与生产视图的市场条目、待确认候选和权限区；不是对真实用户实例执行安装。
- 原始输出登记和渠道交付仍走宿主生成文件链；本市场切片不声称实际 QQ 投递已验证。
