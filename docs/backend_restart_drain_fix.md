# 后端重启排空失败修复

核对日期：2026-10-18。修复基线：`14b5d7cc`。范围为后台 worker、引擎/Bot 关闭和受信重启准备，不修改主动搭话规则。

## 现场与原因

启动器报告 `backend_restart_drain_failed`，具体写入者为 `background_tasks_timeout`。旧后端 PID 14928 仍监听 12001，但已关闭记忆和会话准入。

- 10:11:31 日志出现 `memcore record_material_reference unavailable: memcore_manager_closed`。
- 10:11:32 引擎记录 `engine shutdown incomplete failures=background_tasks_timeout`。
- 随后的群被动消息仍到达旧进程，记忆写入失败，恢复排队返回 stopping。
- 排查时只读线程快照显示后台 worker 已全部退出，剩余为事件循环和闲置线程池；没有发现仍在执行的后台写入者。初次超时的具体 lane/任务当时没有记录，不能根据超时后的快照推定其名称。

实际有三个结果缓存叠在一起：引擎 `_closed` 后固定返回首次结果；Bot 固定返回 `_stop_status`；重启接口固定返回 failed。即使后台任务后来结束，再运行启动器也无法重新确认排空。

另一个顺序错误是引擎在等待后台任务前就向 MemCore 发出关闭信号，后台等待超时后仍继续关闭记忆。尚未结束的附件等任务可能因此写入失败。上述重启实现相对 `0b5c3b11` 未被本次主动搭话修复提交改变，不是规则求值引起的启动异常。

## 修改

1. `BackgroundTaskRunner` 将提交与关闭放在同一把锁下，关闭先通知所有 lane，再共享期限 join；重复 close 继续等待已受理工作，不再只读取旧结果。快照补充存活 worker 数。
2. 引擎先排空后台与视觉写入者，再关闭依赖和 MemCore。执行/子代理先收到停止信号，MemCore 的关闭准入由其后续 close 负责。后台、视觉或 MemCore 的等待超时明确标记可重试；未知关闭错误仍保留真实失败。
3. Bot 重试只继续引擎排空，不重复已完成的插件/语音清理，也不清除其他服务的失败。
4. 重启接口在原有 45 秒 Host 预算内继续等待可重试写入者；只有真实 stopped 才返回 ready。总预算耗尽或其他关闭失败仍返回 failed，后续请求可重新确认，关闭准入保持。
5. 同步更新后台、引擎、Bot、记忆和路由地图/关系卡，补齐重启调用方的反向引用。启动器没有新增自动强制结束进程的路径。

## 验证

相关 148 项测试通过：

```powershell
.\.venv\Scripts\python.exe -B -m unittest tests.test_background_tasks tests.test_instance_writer_shutdown tests.test_bot_runtime tests.test_bot_runtime_boundaries tests.test_memory_settings tests.test_memcore_shutdown tests.test_launcher_restart_preparation tests.test_initiative_rules tests.test_initiative_rule_tool tests.test_initiative_scheduler
```

覆盖超时后重试、关闭后的新提交、统一 lane 期限、记忆仍可写、并发关闭、其他失败保留、请求失败后重试和准入保持。另有真实 worker → engine → BotLifecycle → BotRegistry → ASGI 重启接口的联调，第一次等待超时后继续完成写入，同一个准备请求最终返回 ready；未向真实 QQ 发送测试消息。

全库文档检查仅有两项既有错误：未跟踪的 `companion_v01/_render_svg.py` 和 `companion_v01/_libs/resvg_py/__init__.py` 缺卡。未删除无关实验文件，也未把该检查记为全通过。

## 运行恢复

确认旧进程无后台写入线程后，用既有 `-ForceRestart` 替换其失效实例。之后已载入修复，并再次通过不带 ForceRestart 的正常准备、停止和启动，健康状态为 `ok`、实例 `local-qq-test`、根绑定 `valid`。只重启后端，桌宠前端未构建或替换；未手动编辑环境文件、凭据或用户数据，应用仍按正常启动执行自身初始化。

临时安装的只读诊断工具位于已忽略的 `work/restart_diagnostics/py_spy/`；递归清理被自动审批以 `blocked by policy` 拦截，未重试删除，未将它加入运行环境或提交。

首次任务为何超过 5 秒仍缺少当时的任务级证据；本次补了 lane 计数，未声称解决了所有外部下载或模型请求变慢的原因。
