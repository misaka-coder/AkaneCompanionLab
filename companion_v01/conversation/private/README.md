# 主人私人共享与群镜像开发地图

本模块将宿主核验后的主人 QQ 私聊/桌宠映射到同一角色私人记忆，并把已完成私人对话单向复制到明确开启接收的可信群。作用域不改变客户端实际投递身份，镜像不代替发送群消息。

`OWNER_PRIVATE_SESSION_SHARED` 与 `OWNER_PRIVATE_GROUP_MEMORY_MIRROR` 是两个默认关闭、重启生效的宿主配置，保存入口与生效范围见[配置地图](../../configuration/README.md)。前者不等于 QQ 养成 v3 的会话拆分开关；后者还要求 MemCore 后端、主人配置、前者启用及各群明确接收。群内 `/私人记忆` 查询或开关沿用当前 Bot 寻址，写入只允许核验后的主人，群管理员身份不能代替私人经历授权。配置默认值、代码支持与某运行实例实际启用是三件事。

| 问题 | 实现入口 | 权威交接 |
| --- | --- | --- |
| 私人身份、记忆/材料/养成映射、主动输入取消 | [scope.py](scope.py) | [会话引用](../README.md#identity)、当前 manager/store、Agent cancellation |
| 完成预留、每群 worker、安全边界与重试 | [mirror.py](mirror.py) | QQ preferences、TurnCoordinator、MemCore 完整回合 |
| 来源/接收版本与重启恢复 | [receipts.py](receipts.py) | 宿主 SQLite 回执；正文只在 MemCore |
| 开关、状态与装配 | [Bot 接线](../../bots/bindings/conversation.py)、[memory_settings](../../routes/memory_settings.py) | 总开关、每群偏好及渠道权限 |

<a id="scope"></a>
## 核验与作用域映射

`OwnerPrivateSessionPolicy.resolve` 先核对宿主引用中的 profile/session/character 与请求，再认定主人私人来源：桌宠须已签名 owner_private、profile=master 且 client_mode=desktop_pet；QQ 私聊须 profile/session=master 且 recipient 是配置主人。启用总开关、有主人账号及角色、非 service domain 才共享。普通群聊、他人私聊、服务目标和未验证桌宠保留物理范围。

`stamp_desktop` 仅由认证入口使用，清理输入中自带的 QQ/桌宠引用和 memory_channel 后重新签发。policy 在 Bot 内共享，`private_turn_scope` 通过 ContextVar 设置当前上下文，退出恢复；不改写客户端 user/session。

- `memory_scope` 只映射同一个 manager、当前角色及当前 physical profile/session 到 `master/master`，在建立 ID、投影或游标前完成。显式其他会话读取和回合外调用保留原目标，跨会话查询仍由 [MemoryReadPolicy](../../memcore_integration/retrieval/access.py) 授权。
- `private_asset_scope` 只映射绑定 store 的当前账户，准入时捕获规范化身份，使后台工作不依赖前台 ContextVar 存活。项目选择通过[项目 scopes](../../project_workspaces/README.md#identity)消费核验范围；材料句柄归材料/Store，投递目标归渠道。
- 养成只消费当前已核验身体作用域；`desktop_care_scope` 通过可信桌宠引用进入同一 policy，权威状态归 [care](../../care/README.md)。后台工具和[正式语音](../../voice/runtime/private_session.py)恢复可信 scope，继续使用各自播放/结算租约。
- `note_input` 只记录已核验、非系统/临时输入，按角色/渠道/source ID 去重并更新活动修订。桌宠主动搭话 `_ProactiveGuard` 在首个 speech_chunk/speech_segment/final 前检测新输入；新输入可取消尚未交付的主动候选，已开始输出不再据此撤销。

<a id="mirror"></a>
## 完整私人回合的单向镜像

mirror 需要已启用 policy、主人、gateway 和可用 MemCore 后端。`prepare_completion` 在最终写入前，从当前私人 scope、master namespace 和 open turn 核验角色/来源，并要求存在可见、有正文的主人输入（含语音）。系统事件、主动候选、仅工具和静默内容不作为主人完整对话预留。

1. 读取 QQ preferences 当前接收列表/版本，仅为该角色已有可信群预留；来源键由 Bot/角色/turn 确定。SQLite 一次写入来源与目标，重复来源不追加后来开启的群，因此新开关没有历史回填。
2. MemCore 提交私人完整回合后唤醒 worker；私人响应不等待群导入。每群 worker 持有群 coordinator 边界，正常群回合前也调用 drain，避免导入插入活跃模型前缀。
3. drain 核对当前主人、接收 generation、可信群及角色，持有 preferences 导入 guard。源回合仍 open 则延后；必须有唯一有效已提交最终回复和合法主人输入才可读取完整对话，预留时 final ID 后续重试改变时仍以真实提交事实为准。
4. [private_exchange.py](../../memcore_integration/writes/private_exchange.py) 按来源 ID 幂等导入主人输入与助手最终回复，保留插话配对、时间、actor、来源渠道和标注。工具调用/结果、文件正文、中间通知和临时语音候选不复制；正式语音按已结算完整回合处理。
5. 副本在群安全边界追加，不按旧时间回插现有前缀，不反向复制群对话，也不同步摘要/长期记忆。导入完成才写 applied，群随后独立检索和压缩。

来源/目标预留是一次宿主 SQLite 事务，源 final、各群 MemCore 完整轮次及宿主 applied 回执分别提交，不是跨库原子事务。源提交成功但尚未唤醒由持久 pending 恢复；群导入后回执未确认则用稳定来源 ID 重试，不扫描旧私人历史补发。私人文件与工具轨迹仍归原会话，镜像中的短 handle 只是历史提及，不赋予本群文件权限或将本群同号材料认作原对象；当前冻结助手历史与原始归档的区别见[权威投影](../../memcore_integration/docs/projection.md)。

## 失败、配置切换与关闭

receipts 保存来源/目标/generation/状态/重试，不保存第二份正文。重启从 pending/retry_pending 恢复；已导入但尚未确认时依靠来源 ID 幂等。关闭再开启群接收会改变 generation，旧待处理副本不会复活；暂停总开关保留待处理记录。

主人改变、版本失效、目标不可信或没有有效 final 分别以 skipped 原因结算。导入错误只保留异常类型并指数退避（最多 60 秒），当前群顺序暂停，其他群独立推进；源仍 open 使用短延迟等待。

`_drain_async` shield 实际导入线程，取消等待时仍等线程结束再释放群边界。`close` 停止准入/pump，等待 workers 与实际 imports，超时返回未完成。Bot 在 MemCore/Store 关闭前消费这个结果；取消 asyncio 不证明 SQLite/导入线程停止。

## 验证与生效

| 修改范围 | 检查入口（`tests.` 模块） |
| --- | --- |
| 可信来源、跨客户端/角色隔离、材料/项目/养成 | test_owner_private_session、test_care_owner_binding、test_desktop_conversation_auth |
| 完整配对、忙群、幂等、失败恢复、版本和关闭 | test_owner_private_group_memory |
| 正式语音与记忆权限/游标 | test_voice_runtime_production、test_memory_conversation_selection、test_memory_navigation_mode、test_response_context、test_memcore_integration |
| 开关/QQ 输入恢复及装配 | test_memory_settings、test_qq_commands、test_qq_passive_memory_recovery、test_bot_runtime、test_bot_runtime_boundaries、test_backend_route_modules |

重点覆盖伪造引用、跨 Bot/角色、关闭后重开、源 final 重试、群忙碌、导入线程取消和崩溃后重试。[后端 smoke](../../../scripts/smoke_core_backend.py) 使用临时数据与 loopback 模型；真实 QQ/桌宠/音频与外部服务需相应环境验收。Python 源码由后端重启后生效，交接改动同步[共享会话地图](../README.md)及实际消费者。
