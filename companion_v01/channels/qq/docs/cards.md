# QQ 图卡制作与业务快照

[模块地图](../README.md)区分协议卡片、图片绘制与真实发送。这里的 cards 是本地 PNG 文档/排版，收到的小程序、音乐分享和 Ark 属于 OneBot 协议；不能用“生成了图卡”代表已交付。

## 制作与交付

- [commands/card_results.QQCommandCards](../commands/card_results.py)准备业务 document，在线程中调用 renderer，再交 [delivery/QQCardResultDelivery](../delivery/card_results.py)。handler 构造此工作流；cards 不发 OneBot、delivery 不调用 renderer。
- 帮助 text_only 直接发 document.as_text；养成/商品先解析当前角色显示身份与真实用户标签，构建请求快照。user_scope 带角色、会话、qq:user_id，防止不同人的缓存混用，不能用于授权。
- 构建或渲染异常经 card_failure_reason 暴露有限原因或异常类型，再用已经准备的文字回退。成功绘图才尝试 send_image；当前交付实现对图片非 ok 或异常走文字回退并保留 image failure reason，没有专门把 unknown 排除在回退外。最终 send_result 属于文字/图片的实际回执，不能把绘图成功、业务成功与送达等同。
- 回退不重新购买/扣款/投喂，不重跑模型；交易已完成时即使图不可用，仍说明真实交易结果。格式为 image/text/text_fallback 与 command_ok 分列，发送拒绝提示成功也不是交易成功。

## 帮助与缓存统计

- [cards/help](../cards/help.py)接收 [parser](../commands/parser.py)生成的 QQHelpDocument。帮助按正式语法、当前类别/页、插件与定向入口生成，owner_only 过滤只影响菜单，执行门禁见[命令权限](commands.md#执行权限)。无效页本地报错。
- renderer 使用共享 [card_artwork](../../../rendering/card_artwork.py)字体、底图、换行和 cached_card；先测量再扩展纸面，较长插件用法可缩小字体，超过高度或缺字体/主题底图明确失败。签名含渲染版本、完整 document、字体和适用底图 mtime，使文案/资源变动失效，不创建新的发送缓存。
- [cards/cache](../cards/cache.py)的 cache_report_text/render_qq_cache_card 只消费共享 [cache_usage](../../../cache_usage.py)报告。handler 在权限检查后按当前 runtime log_dir、instance_id、会话 scope_hash 和请求日期读取，未有日志或读取失败明确不可用。
- 日界线用共同 LOCAL_TZ，比例按输入 token 加权，未报告样本另计不算 0 命中，无有效样本显示 unavailable/横线，不猜实际请求或补齐不同路线历史。图中文字与文字回退来自同一报告，统计不是发送证明。

## 养成状态快照

- [cards/care](../cards/care.py)的 build_qq_care_card 只读取共享 snapshot，不查询/修改长期状态。affection、coins、redeem_quota、hunger、energy、checkin_streak 必须能转整数且在范围内，缺失/非法报 care_snapshot_unavailable，不能用零掩盖未知。
- QQCareCardDocument 保存个人显示标签、user_scope、shared_vitals 及实际数值。真实资产/好感可因同一人跨会话保持一致，角色公共生理值与个人资产不是同一作用域；数据 owner 仍是 [Care](../../../care/README.md)。
- 主题由角色包决定，指定主题底图缺失明确失败，其他角色用中性布局。签名包括整个 document 与字体/底图版本，个人余额或关系变化不能命中他人的旧图。

## 商品与购买回执

- [cards/commerce](../cards/commerce.py)组织商店/背包分页、购买回执及商品变更确认，接收业务 payload、资源服务和角色/用户 scope；商品配图沿角色资源解析，绘图不更新库存。
- [commands/commerce](../commands/commerce.py)调用共享 runtime 完成购买/投喂，再由 [commands/care_results](../commands/care_results.py)组织当前页与结果。QQ 可用标志、删除商品的库存展示回退、重名用准确 ID 消歧在业务/展示边界核验；不足额度或失败动作保持文字结果，不虚构成功图。
- [CharacterShopToolHandler](../../../tools/handlers/character_shop.py)在有 confirmation 时调用 build_qq_shop_change_card，消费实际商品修改结果；这个入口也仅制作展示，不把图片当额外修改授权。
- 商品长名、空库存、分页越界、余额及不同买家均影响正确文档/缓存。文字回退保留当前页，不把其他页重发；图片发送失败后不二次购买。文本分页与绘图分页都以同一真实数据为准。

## 验证入口

- [养成卡测试](../../../../tests/test_qq_care_cards.py)：共享权威、不同用户资产/好感、跨会话同人、缺失不是零、长名与缓存隔离。
- [商品卡测试](../../../../tests/test_qq_commerce_cards.py)：真实库存/购买/投喂、配图失败保持一次扣款、图片发送失败只回退、当前页文字、商品修改和缓存失效。
- [缓存卡测试](../../../../tests/test_qq_cache_cards.py)、[命令测试](../../../../tests/test_qq_commands.py)：日期/加权比例/未报告、权限先于日志读取、帮助与文本模式。测试与真实字体/图片、OneBot 环境验收分别记录，源码断言阅读不代表本次已运行测试或实际送达。
