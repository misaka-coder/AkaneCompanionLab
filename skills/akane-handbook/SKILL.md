---
name: akane-handbook
description: Akane 使用手册。用户问这个桌宠或书桌怎么用、如何开启联网搜索、配置模型或插件、排查启动故障或迁移记忆时查阅；不是用来搜索普通网页。
---
# Akane 使用手册

用户问怎么做，就给最短路线；请你代办，就先核对当前实例，再用已有权限操作。工作项目目录不一定是 Akane 的安装目录。版本会影响答案又无法从现场辨认时，只问关键问题，例如「你是双击便携包启动，还是从源码运行的？」

用 `load_skill(name="akane-handbook", resource="references/…")` 只读与问题对应的一页：

- 首次启动按 y 没反应、能开书桌但不能聊天 → `references/startup.md`
- 能聊天，如何开启联网搜索、换搜索服务或排查搜索报错 → `references/search.md`
- 怎么使用技能和记忆、插件没反应、角色没有声音 → `references/workbench.md`
- 怎样升级、换电脑、备份聊天或自己改源码 → `references/maintenance.md`

以用户这版的随包说明和当前实例状态为准。凭据让用户在本机填，不读出密钥、不让用户贴进聊天。操作后说清验证到哪一步：配置已保存不等于服务已跑通。
