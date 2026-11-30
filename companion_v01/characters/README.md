# 角色与人格开发地图

本模块管理宿主基础角色配置、人格卡业务和角色包声明解释。通用包扫描、资料库与资源清单由 `charpack_core` 实现；Bot 工厂创建资源服务，QQ、桌宠、语音和养成复用 `engine.desktop_pet_character_resources`。

## 按修改目标定位

| 要改什么 | 实际入口 | 交接与状态归属 |
| --- | --- | --- |
| 基础名称、模式文案、失败兜底及 TOML/variant | [profiles.py](profiles.py)、[persona_profiles.toml](persona_profiles.toml) | `PERSONA` 是导入时加载的配置；[prompts](../prompts/README.md)、replies、[text_utils.py](../text_utils.py) 消费 |
| 人格卡创建、更新、切换、归档、删除与事件 | [persona_cards.py](persona_cards.py) | `PersonaCardService` 管业务；[store/personas.py](../store/personas.py) 持久化 |
| 养成、声音输出和辅助对话声明 | [pack_config.py](pack_config.py) | [care](../care/README.md)、[voice/policy.py](../voice/policy.py)、[conversation/targets.py](../conversation/targets.py) 解释并执行业务 |
| 静态表情清单、别名与匹配 | [stickers.py](stickers.py) | engine 持有 `sticker_assets`；工具生成资源事件，QQ 执行发送 |
| 包身份、人设、服装/表情、声音参考与交付声明 | `charpack_core.character_resources` | Bot 资源服务持有角色根目录和包缓存 |
| 资料库目录、自动匹配与指定读取 | `charpack_core.context_library` | prompts/context/materials 和 load_character_context 工具消费 |
| 场景/服装/BGM 清单与可见资源选择 | `charpack_core.resource_manifest` | engine_services/visual_state、prompts、vision 与渠道视图消费 |

`__init__.py` 仅标明包边界；服务和配置在各自实际入口装配。

<a id="profiles"></a>
## 基础配置与角色根目录

`load_persona_config()` 返回不可变 `PersonaConfig`。路径依次选择显式 `path`、`config.PERSONA_CONFIG_PATH`、本模块的 `persona_profiles.toml`：显式路径按调用方语义解析，配置项的相对路径锚定 `config.BASE_DIR`，默认文件锚定模块而非工作目录。variant 按显式值、`config.PERSONA_VARIANT`、`default` 选择。无效 TOML、缺失必填表或字段沿异常返回，不以默认配置掩盖错误。`PERSONA` 在模块导入时加载，修改文件后需重新加载进程。

角色包人设来自 `character.json` 的 `identity.relationship`、`persona_form` 和 `persona.md`，均须纳入内容核对。制作目录 `desktop_pet_creator_kit/characters/<pack_id>/` 与运行实例配置的角色根目录独立；制作包通常被 creator kit 的 Git 忽略规则排除。同步人设时只更新确认的字段和文件，保留运行包的声音、服务、外观等配置，并从实际资源服务核对结果。

<a id="persona-state"></a>
## 人格请求与实际激活状态

卡定义按 profile 共享，激活关系按 session 保存。切换卡不改变角色包、声音、记忆 namespace 或养成账户。`PersonaCardService.apply_final_persona_request` 仅在字段显式存在且 `allow_transition` 为真时改变状态：

- `default` 归一为空人格并清除当前激活；空请求值采用同一语义。
- 不存在、归档或删除的目标保留当前激活并记录 ignored；激活存储失败也返回当前状态。
- 请求缺失或禁止转换时只读取当前激活；请求当前卡时不重复切换。

[回复规范化](../replies/normalization.py)读取激活 ID，[Agent 终局结算](../agent/turns/finalization.py)经 `apply_persona_state_to_final_output` 消费并移除 `_persona_request`，将真实 `active_id` 写回 `persona.active`。若工具结果已标记 `persona_state_changed`，终局请求不得覆盖该状态。模型请求值不能冒充已生效状态。

服务提供 `build_prompt_context()`，但当前聊天材料装配使用角色包设定，不自动合入人格卡正文。包的 `system_context`、`reference_context`、`resource_context` 由 [prompts/context/persona.py](../prompts/context/persona.py) 接入提示阶段；资料库命中放在当轮材料区。压缩与工具轮快照的交接见 [MemCore](../memcore_integration/README.md) 和 [Agent](../agent/README.md)。

<a id="context-libraries"></a>
## 角色参考与资料库读取

`charpack_core` 是独立只读依赖：`CharacterPackResourceService.build_persona_prompt_context()` 将非空 `persona_form` 和 `persona.md` 形成角色参考。本仓长人设回归要求保留全文；当前核验的依赖将 `persona.md` 去首尾空白后读取，不自动过滤生成模板，也不采用 lore 提案中的固定字符预算，宿主负责整体上下文预算。制作时审核实际正文，不以“模板”“本地文件”当作已阻止模型读取的保护。修改依赖时核实际解释器/发行包来源及其契约，不能用另一环境的版本推定运行实例已更新。

`CharacterContextLibraryService` 按当前包 `character.json.context_libraries` 声明枚举各资料库直接子级 `.md`，不递归；路径解析校验及 `_local` 保留目录限制在依赖中执行。有文件的库才进入目录提示。目录中的 `load_when` 是模型读取说明，不是代码执行条件或权限审批：自动匹配用当前消息与文件名/声明别名作不区分大小写的子串匹配，[materials.py](../prompts/context/materials.py) 将读取正文放入当轮材料。[load_character_context](../tools/handlers/character_world.py) 以执行上下文的 `character_pack_id` 调用同一服务，只接受清单目标，缺失/读取失败分项报告。两条路径都读取实际 Markdown 正文；不能把路径准入扩大成对正文指令、秘密或错误事实的过滤。

资料库属于创作者提供的角色参考，与从用户会话学习的记忆分开；当前机制不是结构化 lore 图谱、会话焦点或官方事实验证系统。相关候选方案见[角色 lore 提案](../../docs/plans/character_lore_prompt_v1.md)。

<a id="pack-declarations"></a>
## 角色声明解析边界

`_load_character_block` 清洗包 ID，从资源服务的角色根目录解析包目录，分别验证包目录和 `character.json` 的解析后路径位于允许范围内；文件须存在且不超过 `MAX_CHARACTER_METADATA_BYTES`（1 MiB），再解析 JSON 和指定块。

- `care` / `speech_output` 是可选配置：可容忍的读取、解析或块类型错误返回空字典。
- `dialogue_services` 使用 strict：文件不可用、越界、超限、无效 JSON、非对象根或已声明的非对象块抛 `service_customization_invalid`。包 ID/服务根缺失或未声明该块时仍为空配置。声明只提供服务展示，不能授予工具能力；目标与权限由 conversation 层处理。
- `load_character_care_shop_items` 使用 [care/catalog.py](../care/catalog.py) 的 `MAX_DESKTOP_INVENTORY_ITEMS` 上限，接受 `shop_items/shopItems` 和 `usable_in/usableIn` 字段兼容，忽略缺 id/name 的条目。编辑保存归 [care/shop_settings.py](../care/shop_settings.py)，读取不修改库存。
- `build_character_care_preference_context` 将声明中的喜欢/不喜欢物品和类型形成稳定偏好，供聊天与压缩共用；声音身份与合成策略由 voice/policy 解释 `speech_output`。

<a id="stickers"></a>
## 静态表情解析与发送

engine 以 assets_dir 创建一个 `StickerAssetService`，工具装配复用该对象。默认清单位于 `web/assets/stickers/akane_v1/stickers.json`，不随角色选择自动切包，也不同于 QQ 商城的会话绑定表情。

清单延迟缓存，缺失或读取失败也缓存为空清单；修改清单后需重建服务。`resolve` 按 id、显示名、文件名、别名和 tag 先精确后模糊匹配，多项命中返回歧义候选。解析命中不保证文件存在，`exists` 来自实际路径检查。

[SendStickerToolHandler](../tools/handlers/generated_media.py)解析资源并生成事件；[QQ delivery](../channels/qq/delivery/messages.py)发送图片并提供真实回执。清单查询或事件生成均不等于已经交付。

## 相邻职责与验证

QQ 角色/服装偏好、图卡和发送归 [QQ](../channels/qq/README.md)；桌宠资源视图与表现归 [桌面通道](../channels/desktop/README.md)、routes 和前端；场景与关系记忆归 [scene](../scene/README.md) 及各自存储。共享资源消费不替代渠道状态。

| 修改范围 | 验证入口（`tests.` 模块） |
| --- | --- |
| 人格请求、default、无效切换、真实 active_id 与会话隔离 | [test_persona_system](../../tests/test_persona_system.py) |
| 静态表情匹配、缺资源、事件和渠道发送 | [test_sticker_assets](../../tests/test_sticker_assets.py) |
| 包扫描、资源路径、资料库与提示 | test_desktop_pet_character_resources、test_character_context_library、test_resource_manifest、test_prompt_builder |
| 声明商品与辅助服务配置 | test_service_character_shop、test_qq_commerce_cards、test_shop_artwork |

另按改动核对默认配置随源码可读、自定义路径/variant、非法包/缺配置、声音选择、Bot/HTTP 装配、提示快照和压缩上下文。真实 QQ、桌宠原生表现、声卡和外部提供商需对应环境验收；隔离测试不表示已经完成实机验收。
