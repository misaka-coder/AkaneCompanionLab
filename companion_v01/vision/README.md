# 视觉观察与图片输入开发地图

这里管理后台图片观察。聊天模型直接接收原图由 Agent 和 model_runtime 处理；图片来源、读取和附件台账见 [材料地图](../materials/README.md)，演出状态仍使用当前资源清单和角色包。

视觉共享/独立服务配置的解析、保存和测试目标见 [配置地图](../configuration/README.md)，Bot 视图映射在 configuration/runtime，保留原独立视觉选择；实际看图选路和 Agent 图像状态统一在 model_runtime/targets。显式会话选模同时用于聊天与图片，并走聊天服务；清除会话选择后仍使用原默认/独立视觉配置，视觉主开关不被绕过。本目录管理观察请求与结果，不维护另一份模型服务配置。

## 按问题找入口

| 要改什么 | 实际入口 | 相关检查 |
|---|---|---|
| 场景、服装或附件选了哪张图 | targets | test_vision_service |
| 观察缓存、人工覆盖或结果字段 | observations、context；SQL 在 store/vision | test_vision_service、test_vision_observation_router |
| 后台任务、同步观察、去重或失败重试 | scheduling；生命周期在 service | test_vision_service、test_instance_writer_shutdown |
| 视觉请求协议、客户端或模型提示 | client、instructions | test_model_image_inputs、test_runtime_settings、test_reliability_log_hygiene |
| 原图进入聊天模型、工具或插话 | agent/turns/images；模型目标在 model_runtime/targets | test_multimodal_routing、test_native_web_search_tooling、test_turn_coordination、test_subagent_engine |
| 图片作者、消息 ID 或 GIF 首帧 | materials/references/image_sources；model_runtime/requests/images | test_model_image_inputs、test_qq_forward_source_binding |
| 屏幕采样顺序、时间或布局 | channels/desktop/inbound/screen_frames；相邻标签在 model_runtime/requests/images | test_desktop_screen_vision |
| 观察完成后附件没有 ready/failed | materials/inbox/image_observations；宿主分发在 engine_services/vision | test_vision_inbox_completion、test_vision_observation_router |
| 当前表情、服装或场景进入提示的位置 | prompts/context/visual、materials；状态读取在 engine_services/visual_state | test_visual_context_engine、test_tool_turn_prompt_snapshot |

## 两条图片路径

```text
后台观察：
领域对象或已接收材料 → targets → scheduling → client → observations → 既有 store 缓存
                                                          ↓
                                         宿主完成分发 → 材料台账
既有观察结果 → context → prompts/context/materials → 模型上下文

聊天原图：
QQ / 桌宠附件 / 工具图片 → 材料引用与来源 → agent/turns/images → 当轮模型目标
桌宠屏幕采样 → channels/desktop/inbound/screen_frames ────────┘          ↓
                                              model_runtime/requests/images → 实际提供商请求
```

context 读取 scene/outfit 观察视图；缓存缺失或原状态需要重试时，仍按原开关调度后台观察并返回空视图。生成结束后的观察调度由 engine_services/vision 接入。观察任务不会直接替聊天模型回复，也不承担渠道发送。

聊天模型是否接收原图取决于实际解析出的图片和原模型目标规则。纯文本使用聊天目标，真实用户/工具图片按既有视觉配置或聊天图像能力选择目标；工具图片保持单向升级。摘要、OCR 和句柄本身不视为已提供像素。输入失败保持真实不可用原因。

原发送者与原消息字段随材料和图片输入流转，不从当前提问者推断。每张图的来源标签紧邻其像素；屏幕标签表达采样顺序与时间差。GIF 在提供商边界转为带说明的 PNG 首帧，原资产保持原样。当前、历史、工具和后台观察共用同一转换。

## 状态与职责

| 状态 | 唯一归属 |
|---|---|
| 观察客户端、锁、任务集合和关闭事件 | VisionObservationService 的既有实例字段 |
| 观察记录及缓存键 | MemoryStore；键仍为 observation_type、resource_fingerprint、prompt_version |
| 模型配置与加载后的模型 bundle | 原 BotSettingsView / LLMRuntime；后台观察客户端仍由观察服务持有 |
| 当轮图片和执行目标 | Agent 当前回合/子回合状态 |
| 图片文件、来源与 ready/failed | 材料服务、原记录和作用域 |
| 当前演出状态与资源清单 | 原 eval turn / ResourceManifest |

## 缓存、调度与关闭

- engine 在 `vision_enabled` 时创建并持有 `VisionObservationService`；各 mixin 共用这个实例的客户端、锁、线程集合和关闭事件。
- [scheduling.py](scheduling.py) 以观察类型、资源指纹和提示版本组成缓存键及后台 `job_key`。ready 可复用，pending/running 依陈旧规则复用；人工覆盖可直接保存 ready 并通知消费者。远端客户端不可用时返回已有记录。
- 后台调度先写 pending，再在锁内检查关闭或同键在途。因此 pending 只表示记录状态，不能证明线程已启动或观察完成。任务退出时从在途集合和线程集合移除自身。
- 实际观察保存 running，再保存 ready 或 error，随后通知宿主；[engine_services/vision.py](../engine_services/vision.py) 将完成事实交给材料服务，观察服务本身不执行聊天回复或渠道发送。
- [service.py](service.py) 的 `close` 设置关闭事件，在总超时预算内等待已登记线程，并按线程是否仍存活返回排空结果；调用方据此决定后续存储关闭。同步 `ensure` 和后台调度有不同入口，不把后台 `job_key` 去重保证套到同步调用。

缓存、去重、失败与关闭选择 `test_vision_service`、`test_instance_writer_shutdown`；完成回到材料台账选择 `test_vision_inbox_completion`。

## 实现入口

| 文件 | 职责 |
|---|---|
| [service.py](service.py) | 组合实际实现，初始化唯一状态，负责 close 和客户端重载。 |
| [contracts.py](contracts.py) | VisionTarget：观察类型、资源定位、缓存身份和原业务 owner。 |
| [targets.py](targets.py) | 将场景、服装或附件转换为观察目标；资源路径、代表立绘及原文件指纹。 |
| [scheduling.py](scheduling.py) | schedule/ensure/单次观察、缓存复用、原重试规则、任务生命周期和完成通知。 |
| [client.py](client.py) | 按原配置构建客户端，读取目标图片，发起 chat/responses 观察请求并提取响应文本。 |
| [instructions.py](instructions.py) | 各观察类型的提示正文与提示版本。 |
| [observations.py](observations.py) | JSON 解析、观察卡归一化、人工覆盖、现有 store 写入和状态读取。 |
| [context.py](context.py) | 缓存结果的模型视图；按原开关补齐缺失观察。 |
| `__init__.py` | 标识职责包，服务由 engine 装配。 |

观察指令与对象数据分开：system 指定 JSON 字段、视角和证据边界；user 只提供标题与辅助提示。氛围与外观须有可见依据，信息不足不为满足条数补猜。提示版本包含 `atmo6` 风格修订并参与缓存身份。

| 协作文件 | 职责 |
|---|---|
| [engine_services/vision.py](../engine_services/vision.py) | 触发观察及分发完成事实；附件接实际材料处理；场景/服装观察不修改业务对象。 |
| [engine_services/visual_state.py](../engine_services/visual_state.py) | 读取当前演出状态，连接当前角色包/静态资源清单。 |
| [agent/turns/images.py](../agent/turns/images.py) | 用户、工具和插话原图整理/合并，连接既有当轮目标与可用性判断；主循环及子代理复用。 |
| [model_runtime/targets.py](../model_runtime/targets.py) | 原模型 bundle、图像能力与当轮目标选择。 |
| [model_runtime/requests/images.py](../model_runtime/requests/images.py) | 提供商图片 block、GIF 首帧、原来源标签和屏幕时序标签。 |
| [materials/references/image_sources.py](../materials/references/image_sources.py) | 读取并限定已有图片来源字段，保留原作者及消息身份。 |
| [materials/inbox/image_observations.py](../materials/inbox/image_observations.py) | 合并观察与原附件详情，记录 ready/failed 和既有材料证据。 |
| [channels/desktop/inbound/screen_frames.py](../channels/desktop/inbound/screen_frames.py) | 解析桌宠采样帧、原时间/布局信息，构建当前屏幕输入说明。 |
| [prompts/context/visual.py](../prompts/context/visual.py) | 原当前场景/服装/表情视图，按当前提示模式呈现选中状态。 |
| [prompts/context/materials.py](../prompts/context/materials.py) | 将观察视图和其它业务材料放入既有提示阶段。 |
| [store/vision.py](../store/vision.py) | 观察数据库的真实读取、写入和序列化。 |

## 验证与生效

按上表选择检查。后台完成用临时 store 和真实附件服务配合模拟分析，核验成功/失败、来源保留、单次材料状态记录及缓存复用；多模态测试覆盖并发目标、不可用状态和工具升级。隔离后端 smoke 验证真实启动、聊天与记忆连续性。

真实 QQ、原生桌宠、屏幕设备及外部模型的效果需在对应运行环境核验，视觉质量不能由隔离单测替代。实施与验收记录见 [执行单](../../docs/archive/responsibility_reorganization_20261014/vision_responsibility_execution_plan_v1.md)。
