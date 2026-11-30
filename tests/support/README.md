# 共享测试夹具

这些模块只提供测试替身和显式资源工厂，不包含 `TestCase`、不反向导入测试用例，也不在导入时启动 worker、联网或创建 Store。测试仍使用原 `tests.test_*` 模块与用例 ID；不要把新的共享依赖指向这些用例模块。

| 模块 | 实际职责与消费者 |
|---|---|
| [memcore.py](memcore.py) | 无模型调用的 LLM/embedding 替身、prompt-only engine 与 MemCore 投影替身；供记忆集成、提示、历史和工具曝光等测试共用。并非真实 MemCore 持久化测试的替代。 |
| [plugin_resources.py](plugin_resources.py) | `services(root)`、`add_attachment`；由调用者提供临时根并显式创建真实 Store、附件与生成文件服务，关闭/清理仍归调用测试。 |
| [plugin_engine.py](plugin_engine.py) | `EngineFacade`、记录 adapter、只读插件与 entry point；门面沿原引擎方法和真实工具 resolver 装配，不复制执行器或权限实现。 |
| [plugin_host.py](plugin_host.py) | 分发/entry point、诊断 adapter/plugin/descriptor 和显式 host 工厂；不在模块导入时激活插件。 |

原四个用例模块也直接导入同一实现，不保留第二份夹具。用例的局部专用替身继续留在本模块，不为迁移而创建通用夹具框架。两套插件 entry point 的构造签名与 manifest 身份不同，分别保持，不强行合并。

## 验证与隔离

- 新增或变更共享夹具时，检查所有调用者，并分别运行原用例模块、实际消费者联合及 import 隔离检查 `tests.test_shared_test_support`。
- 隔离子进程使用临时空 `AKANE_ENV_FILE`、`AKANE_DATA_ROOT` 和 `PYTHONDONTWRITEBYTECODE=1`；不读取运行实例的配置来使测试通过。
- 不通过夹具的探测/fallback 掩盖真实内部接口变动；真实资源生命周期仍由每个测试的 `finally`/临时目录管理。
- 仓库验证入口仍为 [verify_akane.ps1](../../scripts/verify_akane.ps1)。迁移不改变默认测试发现、用例 ID 或现有断言。
