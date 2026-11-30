# 共享图片制作开发地图

这里负责图片排版、绘制、原子缓存和图片粘贴。QQ 的业务图卡内容在 [QQ cards](../channels/qq/README.md)，消息封装、发送和交付回执在 QQ delivery；本目录返回图片或路径，不代表已经发送。

## 修改入口

| 文件 | 职责 |
| --- | --- |
| [__init__.py](__init__.py) | 包说明。 |
| [card_artwork.py](card_artwork.py) | `cached_card` 管命名空间与内容指纹缓存；`draw_card_heading`、`wrap_card_text`、`paste_artwork` 提供共享绘制步骤。Pillow 在实际绘图函数中导入。 |
| [text_cards.py](text_cards.py) | `validate_card_call` 校验输入，`layout_text_card` 排版，`paint_text_card` 复用 card_artwork 绘制标题与文字；本地制作不请求模型，材料解析和产物登记由调用方负责。 |

## 调用与资源归属

```text
QQ commands 或工具 handler
  → 准备真实业务文档 / 解析图片材料
  → QQ cards 或 rendering/text_cards：布局、绘制
  → card_artwork.cached_card：原子写图、复用命名空间缓存
  → 原调用方拿到图片路径
  → QQ delivery / 桌宠或插件结果的实际交付
```

QQ 商店图从 [care/artwork.py](../care/artwork.py) 选择商品原图/默认图，再调用 image_signature 和 paste_artwork；商品上传、元数据和库存规则留在养成。缺失或损坏的配图沿原逻辑跳过，不能把商品文字一起藏掉。

字体来自原操作系统候选路径；缺少可用中文字体时返回原错误。底图常量仍指向 companion_v01/assets/qq_help 原文件；默认商品图仍在 web/assets/shop。目录整理不复制或重新生成角色图。文字图卡的附件解析、来源权限、材料缓存和交付仍由 [materials](../materials/README.md)、[工具](../tools/README.md) 及渠道负责。

cached_card 使用原全局锁、内容指纹、临时文件替换和每 renderer 命名空间淘汰；缓存目录由调用方提供。图片内容变化应进入指纹，不能只靠旧文件名判断更新。表情资源的清单/别名匹配归 [characters/stickers.py](../characters/stickers.py)，不经过图卡绘制。

## 验证

按变更选择 [test_text_cards](../../tests/test_text_cards.py)、[test_shop_artwork](../../tests/test_shop_artwork.py)、[test_qq_commands](../../tests/test_qq_commands.py)、[test_qq_commerce_cards](../../tests/test_qq_commerce_cards.py)、[test_qq_care_cards](../../tests/test_qq_care_cards.py)、[test_qq_cache_cards](../../tests/test_qq_cache_cards.py)。覆盖缺图/坏图、长文本、缓存复用/失效、配图修改和真实工具/QQ 交接；实际字体和渠道显示效果需对应环境验收。
