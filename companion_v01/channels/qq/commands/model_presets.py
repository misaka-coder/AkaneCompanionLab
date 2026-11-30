"""QQ selection and replies for the shared Bot model-service presets."""
from __future__ import annotations

from typing import Any

from companion_v01.configuration.models.service import ModelServiceConfiguration


def handle_model_preset_command(*, context: Any, command: dict[str, str], master_qq: str,
                                service: ModelServiceConfiguration | None, gateway: Any) -> dict[str, Any]:
    if not master_qq or str(context.user_id) != master_qq:
        return {"ok": False, "status": "forbidden", "reply": "这个命令只允许已配置的主人使用。"}
    if service is None:
        return {"ok": False, "status": "unavailable", "reply": "当前运行环境没有接入模型预设服务。"}
    catalog = service.snapshot()
    if catalog["presetsLoadStatus"] != "ok":
        return {"ok": False, "status": "invalid_config", "reply": "模型预设读取失败，请到控制中心检查。当前连接没有改变。"}
    presets = catalog["presets"]
    action = command["action"]
    if action == "current":
        current = next((p["name"] for p in presets if p["id"] == catalog["activePresetId"]), "未命名配置")
        return {"ok": True, "status": "current", "reply": (
            f"当前 Bot 默认连接：{current} · {catalog['chatModel'] or '未配置'}。\n"
            "查看：/预设 列表；切换：/预设 名称或序号。\n此处切换会影响这个 Bot 的全部群聊和桌宠。"
        )}
    if action == "list":
        if not presets:
            return {"ok": True, "status": "listed", "reply": "还没有模型预设。先到控制中心 → 模型服务 → 模型组合预设，新增或另存当前组合。"}
        lines = [f"{index}. {p['name']} · {p['chatModel']}" + ("（当前默认）" if p["id"] == catalog["activePresetId"] else "")
                 for index, p in enumerate(presets, 1)]
        return {"ok": True, "status": "listed", "reply": "模型服务预设：\n" + "\n".join(lines)
                + "\n切换：/预设 名称或序号。影响当前 Bot 的全部群聊和桌宠。"}
    requested = command["preset"]
    matches = [p for p in presets if p["id"] == requested or p["name"] == requested]
    if len(matches) > 1:
        return {"ok": False, "status": "ambiguous", "reply": "有多份同名预设，请发送 /预设 列表 后按序号切换。"}
    selected = matches[0] if matches else None
    if selected is None and requested.isascii() and requested.isdigit():
        index = int(requested) - 1
        if 0 <= index < len(presets):
            selected = presets[index]
    if selected is None:
        return {"ok": False, "status": "not_found", "reply": "没有找到这份预设。请发送 /预设 列表，使用完整名称或有效序号。"}
    try:
        settings = service.prepare({"presetId": selected["id"]})
        service.apply(settings)
    except Exception as exc:
        # Reload can fail after persistence. Do not claim the old configuration survived.
        return {"ok": False, "status": "failed", "reply": f"预设切换未完成，请检查控制中心（{type(exc).__name__}）。"}
    persisted = gateway.clear_session_chat_model_override(context.session_id)
    reply = f"已应用模型预设：{selected['name']} · {settings.chat_model}。\n作用于当前 Bot 的全部群聊和桌宠；本 QQ 会话恢复使用默认模型。"
    return {"ok": True, "status": "switched", "preset_id": selected["id"], "chat_model": settings.chat_model,
            "state_persisted": persisted, "reply": gateway._append_state_persistence_warning(reply, persisted)}
